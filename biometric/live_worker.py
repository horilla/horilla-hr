"""
Live capture as a worker process of its own.

Switching live capture on starts ``manage.py live_capture`` detached from the web server, so a restart of the
server does not stop it. That one process listens to every live device, a thread for each, so the cost of loading
the application is paid once however many devices are live. It beats a heartbeat into each device row, which is what
the card's health popover shows, and ends by itself once no device is live. A worker that died is started again by
the next request the server gets, or by switching live capture off and on.
"""

import hashlib
import json
import logging
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
from datetime import timedelta

from django.conf import settings
from django.db import close_old_connections, connection
from django.db.models import F, Q
from django.utils import timezone
from django.utils.timesince import timesince
from django.utils.translation import gettext as _

from biometric.memory import label as memory_label
from biometric.memory import rss_kb

logger = logging.getLogger(__name__)

HEARTBEAT = 5  # seconds between beats
STALE = 20  # a worker silent for this long is taken as gone
MAX_BACKOFF = 60
IDLE_EXIT = 60  # the process ends when no device has been live for this long

_key = hashlib.md5(str(settings.BASE_DIR).encode()).hexdigest()[:10]
BEAT = os.path.join(tempfile.gettempdir(), f"horilla-biometric-live-{_key}.beat")


def _devices():
    from biometric.models import BiometricDevices

    return BiometricDevices.objects


# ---- starting -----------------------------------------------------------------------------------------------------


def _python():
    """The interpreter of this installation, also when the server itself runs under uwsgi or mod_wsgi."""
    exe = sys.executable or ""
    if "python" in os.path.basename(exe).lower():
        return exe
    folder = "Scripts" if os.name == "nt" else "bin"
    for name in ("python.exe", "python") if os.name == "nt" else ("python3", "python"):
        candidate = os.path.join(sys.prefix, folder, name)
        if os.path.exists(candidate):
            return candidate
    return exe


def host_alive():
    """Whether the live capture process of this installation is beating."""
    try:
        return time.time() - os.path.getmtime(BEAT) < STALE
    except OSError:
        return False


def _host_pid():
    try:
        with open(BEAT) as handle:
            return json.loads(handle.read()).get("pid")
    except (OSError, ValueError, AttributeError):
        return None


def _spawn():
    """Starts the one live capture process; two requests asking at once start one."""
    mutex = BEAT + ".start"
    try:
        if os.path.exists(mutex) and time.time() - os.path.getmtime(mutex) > STALE:
            os.remove(mutex)
        os.close(os.open(mutex, os.O_CREAT | os.O_EXCL))
    except OSError:
        return
    try:
        command = [
            _python(),
            "-m",
            "biometric.lean",
            "live_capture",
        ]  # the lean start: no views, no PDF library
        options = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "cwd": str(settings.BASE_DIR),
        }
        if os.name == "nt":
            # a hidden console, not DETACHED_PROCESS: with no console at all, the child the venv launcher starts would open a visible one
            options["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            )
        else:
            options["start_new_session"] = True
            options["close_fds"] = True
        subprocess.Popen(command, **options)
        with open(BEAT, "w") as handle:  # counts as alive while it starts
            handle.write("starting")
    finally:
        try:
            os.remove(mutex)
        except OSError:
            pass


def ensure_worker(device_id):
    """
    Makes sure a process is listening to a live device: a running one takes the device up within a few seconds,
    and one is started when none is. The device row is marked first, in one statement, so two requests asking at
    once start one process.

    :return: whether a process was started.
    """
    limit = timezone.now() - timedelta(seconds=STALE)
    marked = (
        _devices()
        .filter(pk=device_id, is_live=True)
        .filter(Q(live_heartbeat__isnull=True) | Q(live_heartbeat__lt=limit))
        .update(live_heartbeat=timezone.now(), live_pid=None, live_state="starting")
    )
    if not marked or host_alive():
        return False
    try:
        _spawn()
    except Exception:
        logger.exception(
            "Could not start the live capture process for device %s", device_id
        )
        _devices().filter(pk=device_id).update(
            live_state="", live_error=_("The Worker Could Not Be Started")
        )
        return False
    return True


def ensure_workers():
    """Starts the live capture process when devices are live and none is running, for example after a restart."""
    for device_id in list(_devices().filter(is_live=True).values_list("pk", flat=True)):
        try:
            ensure_worker(device_id)
        except Exception:
            logger.exception("Could not check the live capture of device %s", device_id)


def revive_on_first_request(sender, **kwargs):
    """Once per server process: the first request starts the workers that are missing."""
    from django.core.signals import request_started

    request_started.disconnect(revive_on_first_request)
    from biometric.fetch_scheduler import ensure_scheduler

    threading.Thread(
        target=lambda: (ensure_workers(), ensure_scheduler()), daemon=True
    ).start()


# ---- health -------------------------------------------------------------------------------------------------------


def _ago(moment):
    if not moment:
        return _("Never")
    seconds = (timezone.now() - moment).total_seconds()
    return (
        _("%(s)s s ago") % {"s": max(0, int(seconds))}
        if seconds < 60
        else _("%(t)s ago") % {"t": timesince(moment)}
    )


def worker_info(device):
    """
    The health of a device's worker, for the card: {"state", "label", "rows"}. ``state`` is running, starting,
    reconnecting, stalled or off.
    """
    now = timezone.now()
    if not device.is_live:
        return {"state": "off", "label": _("Off"), "rows": []}
    beat = device.live_heartbeat
    alive = bool(beat) and (now - beat).total_seconds() < STALE
    if not alive:
        state = "stalled" if device.live_pid else "starting"
    elif device.live_state == "reconnecting":
        state = "reconnecting"
    elif device.live_state == "listening":
        state = "running"
    else:
        state = "starting"
    label = {
        "running": _("Running"),
        "starting": _("Starting"),
        "reconnecting": _("Reconnecting"),
        "stalled": _("Not Responding"),
    }[state]
    rows = [(_("Worker"), label)]
    if device.live_pid and alive:
        rows.append((_("Process"), str(device.live_pid)))
    if device.live_started_at and alive:
        rows.append((_("Running For"), timesince(device.live_started_at)))
    if alive:
        rows.append(
            (
                _("Memory (Shared)"),
                memory_label(device.live_memory_kb or rss_kb(device.live_pid)),
            )
        )
    rows.append((_("Last Heartbeat"), _ago(beat)))
    if device.machine_type == "zk":
        rows.append(
            (
                _("Last Punch"),
                (
                    _ago(device.live_last_punch_at)
                    if device.live_last_punch_at
                    else _("None Yet")
                ),
            )
        )
        rows.append((_("Punches Kept"), str(device.live_punches)))
    rows.append((_("Reconnects"), str(device.live_restarts)))
    if device.live_error and state != "running":
        rows.append((_("Last Error"), device.live_error))
    return {"state": state, "label": label, "rows": rows}


# ---- the worker ---------------------------------------------------------------------------------------------------


def _claim(device_id):
    """Takes the device for this process; False when another worker is alive on it."""
    limit = timezone.now() - timedelta(seconds=STALE)
    return bool(
        _devices()
        .filter(pk=device_id, is_live=True)
        .filter(
            Q(live_pid__isnull=True)
            | Q(live_pid=os.getpid())
            | Q(live_heartbeat__lt=limit)
        )
        .update(
            live_pid=os.getpid(),
            live_heartbeat=timezone.now(),
            live_started_at=timezone.now(),
            live_state="starting",
            live_punches=0,
            live_restarts=0,
            live_error="",
            live_memory_kb=rss_kb(),
        )
    )


def _note(device_id, **fields):
    _devices().filter(pk=device_id).update(**fields)


def _run_zk(device_id, stop):
    from biometric import views as bio
    from biometric.connections import zk_client

    backoff = 2
    while not stop.is_set():
        device = _devices().filter(pk=device_id).first()
        if not device or not device.is_live:
            break
        conn = None
        try:
            conn = zk_client(device).connect()
            bio.ZKBioAttendance.catch_up(
                device
            )  # what the device holds since the last fetch, before listening
            employees, loaded = bio.ZKBioAttendance.employee_map(device), timezone.now()
            _note(device_id, live_state="listening", live_error="")
            backoff = 2
            for attendance in conn.live_capture():
                if stop.is_set():
                    conn.end_live_capture = True
                    break
                if not attendance:
                    continue
                if (
                    attendance.user_id not in employees
                    and (timezone.now() - loaded).total_seconds() > 60
                ):
                    employees, loaded = (
                        bio.ZKBioAttendance.employee_map(device),
                        timezone.now(),
                    )  # someone enrolled since
                if bio.ZKBioAttendance.keep(
                    device, employees.get(attendance.user_id), attendance
                ):
                    _devices().filter(pk=device_id).update(
                        live_punches=F("live_punches") + 1,
                        live_last_punch_at=timezone.now(),
                    )
        except Exception as error:
            logger.warning(
                "Live capture of %s lost its connection: %s", device.name, error
            )
            _devices().filter(pk=device_id).update(
                live_state="reconnecting",
                live_restarts=F("live_restarts") + 1,
                live_error=str(error)[:250] or error.__class__.__name__,
            )
        finally:
            if conn:
                try:
                    conn.disconnect()
                except Exception:
                    pass
        if stop.wait(backoff + random.random()):
            break
        backoff = min(backoff * 2, MAX_BACKOFF)


def _run_cosec(device_id, stop):
    from biometric.views import listen_cosec

    device = _devices().filter(pk=device_id, is_live=True).first()
    if device:
        _note(device_id, live_state="listening", live_error="")
        listen_cosec(
            device, stop
        )  # polls from the position it stored, until it is stopped or the device stops answering


def _listen(device_id, stop):
    """One device's thread: listens until live capture is switched off for it or the process ends."""
    device = _devices().filter(pk=device_id).first()
    try:
        if device.machine_type == "cosec":
            _run_cosec(device_id, stop)
        else:
            _run_zk(device_id, stop)
    except Exception as error:
        logger.exception("Live capture of %s failed", device.name)
        _note(device_id, live_error=str(error)[:250])
    finally:
        _devices().filter(pk=device_id, live_pid=os.getpid()).update(
            live_pid=None, live_heartbeat=None, live_state=""
        )
        connection.close()


def _write_beat(started):
    with open(BEAT, "w") as handle:
        json.dump({"pid": os.getpid(), "started": started}, handle)


def run_host():
    """
    The live capture process: one thread for each live device, one heartbeat for them all, ended once no device
    has been live for a while.
    """
    if host_alive():
        other = _host_pid()
        if other and other != os.getpid():
            return  # another one is running; "starting" is the mark the process that started this one left
    started, idle_since, running = time.time(), time.monotonic(), {}
    try:
        while True:
            _write_beat(started)
            # a device that became another type or got another address is listened to again from the start
            live = {
                pk: where
                for pk, *where in _devices()
                .filter(is_live=True, is_active=True, machine_type__in=("zk", "cosec"))
                .values_list("pk", "machine_type", "machine_ip", "port")
            }
            for device_id, (thread, stop, where) in list(running.items()):
                if live.get(device_id) != where:
                    stop.set()
                if not thread.is_alive():
                    del running[device_id]
            for device_id in set(live) - set(running):
                if _claim(device_id):
                    stop = threading.Event()
                    thread = threading.Thread(
                        target=_listen,
                        args=(device_id, stop),
                        name=f"live-{device_id}",
                        daemon=True,
                    )
                    running[device_id] = (thread, stop, live[device_id])
                    thread.start()
            if running:
                idle_since = time.monotonic()
                _devices().filter(pk__in=list(running), live_pid=os.getpid()).update(
                    live_heartbeat=timezone.now(), live_memory_kb=rss_kb()
                )
            elif time.monotonic() - idle_since > IDLE_EXIT:
                break
            close_old_connections()
            time.sleep(HEARTBEAT)
    finally:
        for _thread, stop, _where in running.values():
            stop.set()
        try:
            os.remove(BEAT)
        except OSError:
            pass
