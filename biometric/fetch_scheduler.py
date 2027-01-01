"""
Scheduled fetches of biometric devices.

One small process of its own, ``manage.py biometric_scheduler``, is started by itself when a device is scheduled; it
ends after a while with nothing scheduled and is started again when a device is. Each device is claimed in the
database before it is fetched, so however many schedulers run (this one, ``run_scheduler``, several servers) a device
is fetched once per interval, and an interval survives a restart.
"""

import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from datetime import timezone as tz

from django.conf import settings
from django.db import close_old_connections
from django.db.models import Q
from django.utils import timezone
from django.utils.timesince import timesince
from django.utils.translation import gettext as _

from biometric.live_worker import _python
from biometric.memory import label as memory_label
from biometric.memory import rss_kb

logger = logging.getLogger(__name__)

TICK = 10  # seconds between looks at what is due
STALE = 30  # a scheduler silent for this long is taken as gone
IDLE_EXIT = 120  # it ends when nothing has been scheduled for this long
THREADS = 4  # devices fetched at once, so a slow one does not hold up the rest

_key = hashlib.md5(str(settings.BASE_DIR).encode()).hexdigest()[:10]
BEAT = os.path.join(tempfile.gettempdir(), f"horilla-biometric-scheduler-{_key}.beat")


def _devices():
    from biometric.models import BiometricDevices

    return BiometricDevices.objects


def _interval(device):
    from biometric.views import str_time_seconds

    try:
        return str_time_seconds(device.scheduler_duration)
    except Exception:
        logger.exception(
            "Biometric device %s has an unreadable scheduler_duration", device.pk
        )
        return 0


def claim_due():
    """The scheduled devices whose interval has passed, each claimed for this run in one statement."""
    now = timezone.now()
    due = []
    for device in _devices().filter(
        is_scheduler=True, is_live=False
    ):  # live capture and a schedule never run together
        seconds = _interval(device)
        if seconds <= 0:
            continue
        claimed = (
            _devices()
            .filter(pk=device.pk, is_scheduler=True, is_live=False)
            .filter(
                Q(schedule_claimed_at__isnull=True)
                | Q(schedule_claimed_at__lte=now - timedelta(seconds=seconds))
            )
            .update(schedule_claimed_at=now)
        )
        if claimed:
            due.append(device)
    return due


def _fetch(device):
    from biometric.views import _BIOMETRIC_SCHEDULERS

    close_old_connections()
    handler = _BIOMETRIC_SCHEDULERS.get(device.machine_type)
    try:
        if handler:
            handler(device.pk)
        return True
    except Exception:
        logger.exception(
            "Scheduled fetch failed for device %s (%s)", device.pk, device.machine_type
        )
        return False
    finally:
        close_old_connections()


def run_due():
    """Fetches what is due now; returns how many devices were fetched and how many of those failed."""
    due = claim_due()
    if len(due) == 1:
        results = [_fetch(due[0])]
    elif due:
        with ThreadPoolExecutor(max_workers=min(THREADS, len(due))) as pool:
            results = list(pool.map(_fetch, due))
    else:
        results = []
    return len(results), results.count(False)


# ---- the process ----------------------------------------------------------------------------------------------------


def _state():
    """What the scheduler process wrote last: pid, memory_kb, started, fetched, failed; {} when it is not running."""
    try:
        with open(BEAT) as handle:
            data = json.loads(handle.read())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(started, fetched, failed):
    with open(BEAT, "w") as handle:
        json.dump(
            {
                "pid": os.getpid(),
                "memory_kb": rss_kb(),
                "started": started,
                "fetched": fetched,
                "failed": failed,
            },
            handle,
        )


def schedule_info(device):
    """The health of the scheduler for a scheduled device, for the card: {"state", "label", "rows"}."""
    if not device.is_scheduler or device.is_live:
        return {"state": "off", "kind": "schedule", "label": _("Off"), "rows": []}
    state = _state() if scheduler_alive() else {}
    if state.get("pid"):
        key, label = "running", _("Running")
    elif scheduler_alive():
        key, label = "starting", _("Starting")
    else:
        key, label = "stalled", _("Not Running")
    seconds = _interval(device)
    rows = [(_("Scheduler"), label)]
    if key == "running":
        rows.append((_("Memory"), memory_label(state.get("memory_kb", 0))))
        rows.append(
            (
                _("Running For"),
                timesince(datetime.fromtimestamp(state["started"], tz.utc)),
            )
        )
    rows.append((_("Interval"), device.scheduler_duration or "-"))
    rows.append((_("Last Fetch"), device.last_fetch_label))
    if device.schedule_claimed_at and seconds:
        due = device.schedule_claimed_at + timedelta(seconds=seconds)
        rows.append(
            (
                _("Next Fetch"),
                (
                    _("Due Now")
                    if due <= timezone.now()
                    else _("In ") + timesince(timezone.now(), due)
                ),
            )
        )
    else:
        rows.append((_("Next Fetch"), _("Due Now")))
    if key == "running":
        rows.append((_("Fetches Run"), str(state.get("fetched", 0))))
        rows.append((_("Failed Fetches"), str(state.get("failed", 0))))
    return {"state": key, "kind": "schedule", "label": label, "rows": rows}


def scheduler_alive():
    try:
        return time.time() - os.path.getmtime(BEAT) < STALE
    except OSError:
        return False


def ensure_scheduler():
    """Starts the scheduler process when devices are scheduled and none is running; False when nothing was started."""
    if (
        scheduler_alive()
        or not _devices().filter(is_scheduler=True, is_live=False).exists()
    ):
        return False
    mutex = BEAT + ".start"
    try:
        if os.path.exists(mutex) and time.time() - os.path.getmtime(mutex) > STALE:
            os.remove(mutex)
        fd = os.open(
            mutex, os.O_CREAT | os.O_EXCL
        )  # two requests asking at once start one process
    except OSError:
        return False
    try:
        os.close(fd)
        command = [
            _python(),
            "-m",
            "biometric.lean",
            "biometric_scheduler",
        ]  # the lean start: no views, no PDF library
        options = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "cwd": str(settings.BASE_DIR),
        }
        if os.name == "nt":
            options["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            )
        else:
            options["start_new_session"] = True
            options["close_fds"] = True
        subprocess.Popen(command, **options)
        with open(BEAT, "w") as handle:  # counts as alive while it starts
            handle.write("starting")
        return True
    except Exception:
        logger.exception("Could not start the biometric scheduler")
        return False
    finally:
        try:
            os.remove(mutex)
        except OSError:
            pass


def run_scheduler():
    """The scheduler process: fetches what is due every few seconds, until nothing has been scheduled for a while."""
    if scheduler_alive():
        other = _state().get("pid")
        if other and other != os.getpid():
            return  # another one is running; "starting" is the mark the process that started this one left
    idle_since = time.monotonic()
    started, fetched, failed = time.time(), 0, 0
    while True:
        _write(started, fetched, failed)
        try:
            if _devices().filter(is_scheduler=True, is_live=False).exists():
                idle_since = time.monotonic()
                ran, bad = run_due()
                fetched, failed = fetched + ran, failed + bad
                _write(started, fetched, failed)
            elif time.monotonic() - idle_since > IDLE_EXIT:
                break
        except Exception:
            logger.exception("The biometric scheduler could not check what is due")
        close_old_connections()
        time.sleep(TICK)
    try:
        os.remove(BEAT)
    except OSError:
        pass
