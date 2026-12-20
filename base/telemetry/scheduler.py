import hashlib
import logging
import os
import stat
import sys
import tempfile
from datetime import datetime, timedelta

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from django.conf import settings

from base.telemetry.client import fetch_advisories, send_reports

logger = logging.getLogger(__name__)

_SKIP = {
    "makemigrations",
    "migrate",
    "compilemessages",
    "flush",
    "shell",
    "test",
    "collectstatic",
}

# Held for process lifetime so gunicorn siblings cannot start a second scheduler.
_lock_file = None

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

try:  # pragma: no cover - Windows only
    import msvcrt
except ImportError:
    msvcrt = None


def _heartbeat_job():
    # send_heartbeat handles network failure itself; an escaping exception is a
    # payload-contract breach, which must be logged at error, not lost in the
    # APScheduler thread.
    try:
        send_reports()
    except Exception:
        logger.error("telemetry report aborted: payload contract", exc_info=True)


def _registration_retry_job():
    try:
        from base.registration.client import retry_due

        retry_due()
    except Exception:
        logger.error("registration retry aborted", exc_info=True)


def _advisory_job():
    fetch_advisories()


def _first_advisory_job():
    """The first version check of a new installation (see start())."""
    from base.telemetry.models import HorillaTelemetrySettings

    row = HorillaTelemetrySettings.load(create=False)
    if row is not None and row.last_advisory_at is not None:
        return
    fetch_advisories()


def _private_dir(path):
    """Create `path` (mode 0700) if needed and return it only if it is a real directory owned by
    this user that nobody else can write to. A directory someone else pre-created in a shared
    location fails this test, so a local user cannot plant or redirect the lock."""
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        info = os.lstat(path)  # lstat: a symlink is not a directory here
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        return None
    if os.name != "nt":
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
    return path


def _lock_path():
    """Where this installation's scheduler lock lives, or None if no safe place exists.

    First choice is a directory inside the installation itself (one lock per installation, and
    only the service's user can write there). Otherwise a private per-user directory in the
    temp area, keyed by the installation's location.
    """
    tag = hashlib.sha256(str(settings.BASE_DIR).encode()).hexdigest()[:12]
    uid = os.getuid() if hasattr(os, "getuid") else 0
    candidates = [
        os.path.join(str(settings.BASE_DIR), ".horilla-telemetry"),
        os.path.join(tempfile.gettempdir(), f"horilla-telemetry-{uid}", tag),
    ]
    for candidate in candidates:
        parent = os.path.dirname(candidate)
        if candidate == candidates[1] and _private_dir(parent) is None:
            continue
        directory = _private_dir(candidate)
        if directory:
            return os.path.join(directory, "scheduler.lock")
    return None


def try_scheduler_lock(path=None):
    """Exclusive lock. Returns an open file if this process won, else None.

    ponytail: lock is per-machine (per mount namespace); extra hosts/pods still
    POST weekly, ingest UPSERTs on installation_id so install counts stay right.
    """
    if path is None:
        path = _lock_path()
        if path is None:
            logger.warning(
                "horilla_telemetry scheduler skipped: no private directory for its lock "
                "(version notices and usage reports will not be sent from this process)"
            )
            return None
    try:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        handle = os.fdopen(os.open(path, flags, 0o600), "a+")
    except OSError:
        logger.warning(
            "horilla_telemetry scheduler skipped (lock file unusable: %s)", path
        )
        return None
    if fcntl is not None:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            handle.close()
            return None
    if msvcrt is not None:  # pragma: no cover - Windows only
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return handle
        except OSError:
            handle.close()
            return None
    # No locking primitive available: refuse rather than let every worker
    # start a scheduler and multiply this installation's heartbeats.
    handle.close()
    logger.info("horilla_telemetry scheduler skipped (no file-locking support)")
    return None


def _should_start() -> bool:
    if os.environ.get("HORILLA_TELEMETRY_SCHEDULER") == "0":
        return False
    if any(cmd in sys.argv for cmd in _SKIP):
        return False
    if "runserver" in sys.argv and os.environ.get("RUN_MAIN") != "true":
        return False
    return True


def _is_preloading_master() -> bool:
    """True when we are the gunicorn master importing the app before forking.

    Threads do not survive fork(), so a scheduler started here runs in a
    process that never serves a request and never fires a job -- while the
    master's inherited lock makes every forked worker skip, so the failure is
    silent. Defer instead: the first worker to serve a request starts it.
    Detected via gunicorn's own env marker plus "we have no parent gunicorn".
    """
    if "gunicorn" not in " ".join(sys.argv):
        return False
    # gunicorn sets GUNICORN_FD/GUNICORN_PID in the master before forking.
    return bool(os.environ.get("GUNICORN_FD") or os.environ.get("GUNICORN_PID"))


_started = False


def start(force=False) -> bool:
    """Start the scheduler once per process. Idempotent and safe to re-call."""
    global _lock_file, _started
    if _started:
        return True
    if not force and not _should_start():
        return False
    _lock_file = try_scheduler_lock()
    if _lock_file is None:
        logger.info(
            "horilla_telemetry scheduler skipped (another process holds the lock)"
        )
        return False
    try:
        scheduler = BackgroundScheduler(timezone=pytz.timezone(settings.TIME_ZONE))
        scheduler.add_job(
            _heartbeat_job,
            "cron",
            day_of_week="mon",
            hour=3,
            minute=17,
            jitter=7200,
            id="horilla_telemetry_heartbeat",
            replace_existing=True,
            misfire_grace_time=86400,
        )
        scheduler.add_job(
            _advisory_job,
            "cron",
            day_of_week="mon",
            hour=3,
            minute=27,
            jitter=7200,
            id="horilla_telemetry_advisories",
            replace_existing=True,
            misfire_grace_time=86400,
        )
        # The version check is on by default, so a new installation must not wait
        # up to a week (until Monday) for its first one: run it two minutes
        # after the first start. Skipped once any check has succeeded.
        scheduler.add_job(
            _first_advisory_job,
            "date",
            run_date=datetime.now(pytz.utc) + timedelta(minutes=2),
            id="horilla_telemetry_first_advisory",
            replace_existing=True,
            misfire_grace_time=3600,
        )
        # Registration retry: a registration that could not be sent (offline, server down)
        # is tried again with a back-off; the job does nothing when there is nothing pending.
        scheduler.add_job(
            _registration_retry_job,
            "interval",
            minutes=15,
            id="horilla_registration_retry",
            replace_existing=True,
            misfire_grace_time=3600,
        )
        scheduler.start()
        _started = True
        return True
    except Exception:
        logger.exception("Could not start horilla_telemetry scheduler")
        return False


if _should_start() and not _is_preloading_master():
    start()
elif _should_start():
    logger.info(
        "horilla_telemetry scheduler deferred (gunicorn preload; starts post-fork)"
    )
