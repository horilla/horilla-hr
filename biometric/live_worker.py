"""
Live capture as a worker process of its own.

Switching live capture on starts ``manage.py live_capture <device>`` detached from the web server, so a restart of
the server does not stop it. The worker beats a heartbeat into the device row, which is what the card's health
popover shows, and ends by itself once the device is no longer live. A worker that died is started again by the
next request the server gets, or by switching live capture off and on.
"""

import logging
import os
import random
import subprocess
import sys
import threading
from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.db.models import F, Q
from django.utils import timezone
from django.utils.timesince import timesince
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

HEARTBEAT = 5  # seconds between beats
STALE = 20  # a worker silent for this long is taken as gone
MAX_BACKOFF = 60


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


def _spawn(device_id):
    command = [
        _python(),
        os.path.join(str(settings.BASE_DIR), "manage.py"),
        "live_capture",
        str(device_id),
    ]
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


def ensure_worker(device_id):
    """
    Starts the worker of a live device unless one is already beating. The device row is marked first, in one
    statement, so two requests asking at once start one worker.

    :return: whether a worker was started.
    """
    limit = timezone.now() - timedelta(seconds=STALE)
    marked = (
        _devices()
        .filter(pk=device_id, is_live=True)
        .filter(Q(live_heartbeat__isnull=True) | Q(live_heartbeat__lt=limit))
        .update(live_heartbeat=timezone.now(), live_pid=None, live_state="starting")
    )
    if not marked:
        return False
    try:
        _spawn(device_id)
    except Exception:
        logger.exception(
            "Could not start the live capture worker of device %s", device_id
        )
        _devices().filter(pk=device_id).update(
            live_state="", live_error=_("The Worker Could Not Be Started")
        )
        return False
    return True


def ensure_workers():
    """Starts the worker of every live device that has none, for example after the server or machine restarted."""
    for device_id in list(_devices().filter(is_live=True).values_list("pk", flat=True)):
        try:
            ensure_worker(device_id)
        except Exception:
            logger.exception(
                "Could not check the live capture worker of device %s", device_id
            )


def revive_on_first_request(sender, **kwargs):
    """Once per server process: the first request starts the workers that are missing."""
    from django.core.signals import request_started

    request_started.disconnect(revive_on_first_request)
    threading.Thread(target=ensure_workers, daemon=True).start()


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
        )
    )


def _beat(device_id, stop):
    """Beats the heartbeat, and ends the worker once the device is not live any more or another worker owns it."""
    try:
        while not stop.wait(HEARTBEAT):
            row = _devices().filter(pk=device_id).values("is_live", "live_pid").first()
            if not row or not row["is_live"] or row["live_pid"] != os.getpid():
                stop.set()
                break
            _devices().filter(pk=device_id).update(live_heartbeat=timezone.now())
    except Exception:
        logger.exception("Live capture heartbeat failed")
        stop.set()
    finally:
        connection.close()


def _note(device_id, **fields):
    _devices().filter(pk=device_id).update(**fields)


def _run_zk(device_id, stop):
    from biometric import views as bio

    backoff = 2
    while not stop.is_set():
        device = _devices().filter(pk=device_id).first()
        if not device or not device.is_live:
            break
        conn = None
        try:
            conn = bio.ZK(
                device.machine_ip,
                port=device.port,
                timeout=60,
                password=int(device.zk_password or 0),
                force_udp=False,
                ommit_ping=False,
            ).connect()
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
    from biometric.views import COSECBioAttendanceThread

    thread = COSECBioAttendanceThread(device_id)
    threading.Thread(
        target=lambda: (stop.wait(), thread._stop_event.set()), daemon=True
    ).start()
    _note(device_id, live_state="listening", live_error="")
    thread.run()  # polls from the position it stored, until it is stopped or the device stops answering


def run_worker(device_id):
    """The worker: listens to one device until live capture is switched off for it."""
    device = _devices().filter(pk=device_id).first()
    if not device or not _claim(device.pk):
        return
    stop = threading.Event()
    threading.Thread(target=_beat, args=(device.pk, stop), daemon=True).start()
    try:
        if device.machine_type == "cosec":
            _run_cosec(device.pk, stop)
        else:
            _run_zk(device.pk, stop)
    except Exception as error:
        logger.exception("Live capture worker of %s failed", device.name)
        _note(device.pk, live_error=str(error)[:250])
    finally:
        stop.set()
        _devices().filter(pk=device.pk, live_pid=os.getpid()).update(
            live_pid=None, live_heartbeat=None, live_state=""
        )
        connection.close()
