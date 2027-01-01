"""
Module for managing biometric devices and employee attendance.

Includes classes and functions for adding, editing, and deleting biometric devices,
as well as scheduling attendance capture. Also provides views for managing employees,
registered on biometric devices.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote

from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone as django_timezone
from django.utils.html import format_html
from django.utils.translation import gettext as __
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods
from zk import exception as zk_exception

from attendance.methods.punch_pairing import drop_orphan_attendance, dry_run, pair_batch
from attendance.methods.punch_report import render_summary
from attendance.models import PunchLog
from base.methods import get_key_instances, get_pagination
from employee.filters import EmployeeFilter
from employee.models import Employee
from horilla.company_scope import holds_permission_on
from horilla.decorators import (
    hx_request_required,
    install_required,
    login_required,
    permission_required,
)
from horilla.export_safety import safe_cell
from horilla.filters import HorillaPaginator
from horilla.http.response import HorillaRedirect
from horilla.scheduling import register_job
from horilla.upload_limits import UploadRefused, open_workbook, worksheet_rows

from .connections import (
    DeviceConnectionError,
    anviz_client,
    cosec_client,
    dahua_client,
    device_errors,
    etimeoffice_client,
    zk_client,
)
from .fetch_scheduler import ensure_scheduler, run_due, schedule_info
from .filters import BiometricDeviceFilter
from .forms import (
    BiometricDeviceForm,
    CosecUserAddForm,
    COSECUserForm,
    DahuaUserForm,
    EmployeeBiometricAddForm,
    MapBioUsers,
)
from .live_worker import ensure_worker, ensure_workers, worker_info
from .models import (
    BiometricDevices,
    BiometricEmployees,
    BiometricUnlinkedUser,
    COSECAttendanceArguments,
)
from .punches import (
    is_checked_in,
    is_possible,
    keeps_device_punches,
    place_of,
    read_until,
    report_unknown_code,
    report_unknown_user,
    save_punch,
    set_read_until,
)

logger = logging.getLogger(__name__)

ZK_USERS_CACHE_SECONDS = 300
DEVICES_PER_PAGE = 10  # the devices list
USERS_PER_GROUP = 50  # the users a group or the flat list shows at a time


def str_time_seconds(time):
    """
    this method is used reconvert time in H:M formate string back to seconds and return it
    args:
        time : time in H:M format
    """

    ftr = [3600, 60, 1]
    return sum(a * b for a, b in zip(ftr, map(int, time.split(":"))))


def paginator_qry(qryset, page_number):
    """
    This method is used to paginate query set
    """
    paginator = HorillaPaginator(qryset, get_pagination())
    qryset = paginator.get_page(page_number)
    return qryset


def biometric_paginator_qry(data_list, page_number, per_page=25):
    """
    This function is used to paginate a list of dictionaries.
    """
    start_index = (page_number - 1) * per_page
    end_index = page_number * per_page
    paginated_data = {}
    paginated_data["users"] = data_list[start_index:end_index]

    total_items = len(data_list)
    total_pages = (total_items + per_page - 1) // per_page
    has_previous = page_number > 1
    has_next = page_number < total_pages

    paginated_data["paginator"] = {
        "number": page_number,
        "previous_page_number": page_number - 1 if has_previous else None,
        "next_page_number": page_number + 1 if has_next else None,
        "num_pages": total_pages,
        "has_previous": has_previous,
        "has_next": has_next,
    }
    return paginated_data


def biometric_set_time(conn):
    """
    Sets the time on the biometric device using the provided connection.

    Parameters:
    - conn: The connection to the biometric device.

    Returns:
    None
    """
    new_time = datetime.today()
    conn.set_time(new_time)


class ZKBioAttendance:
    """The pieces of live capture for a ZKTeco device; the listening itself runs in the worker of ``biometric.live_worker``."""

    @staticmethod
    def employee_map(device):
        """The employee each device user id belongs to, read once and kept in memory."""
        return dict(
            BiometricEmployees.objects.filter(device_id=device).values_list(
                "user_id", "employee_id_id"
            )
        )

    @staticmethod
    def catch_up(device):
        """Reads what the device holds since the last fetch, as a fetch does, so a gap before this start is filled."""
        try:
            zk_biometric_attendance_logs(device)
        except Exception:
            logger.error(
                "Live capture could not catch up on %s", device.name, exc_info=True
            )

    @staticmethod
    def keep(device, employee_id, attendance):
        """
        Keeps one live punch the way a fetch keeps it: its time must be possible, and a punch already held, or a
        second tap of the same finger within a minute, is not written again. The last-fetched marker only ever moves
        forward.
        """
        try:
            when = django_timezone.make_aware(attendance.timestamp)
            since = read_until(device)
            if not is_possible(device, attendance.user_id, when, since):
                return False
            if since is None or when > since:
                set_read_until(device, when)
            if employee_id is None:
                report_unknown_user(device, attendance.user_id, when)
                return False
            # the direction is read again for each punch, so changing a device's direction takes effect without a restart
            direction = (
                BiometricDevices.objects.filter(pk=device.pk)
                .values_list("device_direction", flat=True)
                .first()
                or device.device_direction
            )
            code = zk_punch_code(direction, attendance.punch)
            if code is None:
                report_unknown_code(device, attendance.user_id, when, attendance.punch)
                return False
            written = PunchLog.record_batch(
                [(employee_id, when, code, device, place_of(device))]
            )
            if written:
                pair_batch({employee_id: written[0].punch_time})
            return bool(written)
        except Exception:
            logger.error("Live capture could not keep a punch", exc_info=True)
            return False


def listen_cosec(device, stop):
    """Live capture of a COSEC device: asks for new events every two seconds until ``stop`` is set."""
    cosec = cosec_client(device, timeout=10)
    while not stop.is_set():
        events = fetch_cosec_events(device, cosec)
        # Sleep to prevent overwhelming the device with requests
        stop.wait(5 if events is None else 2)


@login_required
@install_required
@permission_required("biometric.view_biometricdevices")
def biometric_devices_view(request):
    """
    Renders and filters the list of biometric devices based on query parameters.

    Handles both initial page load and HTMX-based filter/search requests.

    Template:
    - "biometric/view_biometric_devices.html"

    Context:
    - biometric_form (BiometricDeviceForm): Form for adding new biometric devices.
    - devices (QuerySet): Filtered and paginated queryset of biometric devices.
    - f (BiometricDeviceFilter): Filter form.
    - pd (str): URL-encoded query params for HTMX push.
    - filter_dict (dict): Parsed filter query params.
    """
    previous_data = request.GET.urlencode()
    is_active = request.GET.get("is_active")

    # Apply filters
    filter_form = BiometricDeviceFilter(request.GET)
    biometric_devices = filter_form.qs.order_by("-created_at")

    # Default to is_active=True if not specified or "unknown"
    if not is_active or is_active == "unknown":
        biometric_devices = biometric_devices.filter(is_active=True)

    # Paginate
    biometric_devices = HorillaPaginator(biometric_devices, DEVICES_PER_PAGE).get_page(
        request.GET.get("page")
    )

    # Parse filters for reuse
    data_dict = parse_qs(previous_data)
    get_key_instances(BiometricDevices, data_dict)

    # Render
    return render(
        request,
        "biometric/view_biometric_devices.html",
        {
            "biometric_form": BiometricDeviceForm(),
            "devices": biometric_devices,
            "f": filter_form,
            "pd": previous_data,
            "filter_dict": data_dict,
        },
    )


@login_required
@install_required
@hx_request_required
@permission_required("biometric.change_biometricdevices")
@device_errors
def biometric_device_fetch_range(request, device_id=None):
    """Import every punch of one device, or of the selected devices, from a start date on, optionally for chosen employees only."""
    from biometric.forms import BiometricFetchRangeForm

    if device_id:
        devices = list(BiometricDevices.objects.filter(id=device_id))
    else:
        ids = request.POST.getlist("selected_device_ids") or request.GET.getlist(
            "selected_device_ids"
        )
        devices = list(BiometricDevices.objects.filter(id__in=ids))
    if not devices:
        return HttpResponse(
            render_connection_response(
                _("No Devices Selected"),
                _("Select At Least One Device To Fetch From."),
                "warning",
            )
        )
    # the other types are read from where the last fetch ended, so there is nothing to choose
    ranged = not device_id or devices[0].machine_type == "zk"
    form = BiometricFetchRangeForm(
        request.POST or None, initial={"start_date": datetime.now().date()}
    )
    if request.method == "POST" and form.is_valid():
        zk_devices = [d for d in devices if d.machine_type == "zk"]
        if not zk_devices:
            return HttpResponse(
                render_connection_response(
                    _("Biometric Device Not Supported"),
                    _(
                        "Importing From A Start Date Is Available Only For ZKTeco / eSSL Devices."
                    ),
                    "warning",
                )
            )
        return _review_fetch(
            request,
            read_zk_punches(
                zk_devices,
                start_date=form.cleaned_data["start_date"],
                employee_ids=form.cleaned_data["employee_ids"],
            ),
        )
    response = render(
        request,
        "biometric/fetch_range_form.html",
        {
            "form": form,
            "devices": devices,
            "ranged": ranged,
            "post_url": (
                reverse("biometric-device-fetch-range-bulk")
                if not device_id
                else reverse(
                    (
                        "biometric-device-fetch-range"
                        if ranged
                        else "biometric-device-fetch-logs"
                    ),
                    args=[device_id],
                )
            ),
        },
    )
    if request.method == "POST":  # the form came back with errors: show it again
        return HttpResponse(
            response.content.decode("utf-8")
            + "<script>$('#BiometricDeviceTestModal').removeClass('oh-modal--show');"
            "$('#BiometricDeviceModal').addClass('oh-modal--show');</script>"
        )
    return response


@login_required
@install_required
@permission_required("biometric.view_biometricdevices")
def biometric_devices_health(request):
    """Online health of the active devices, checked once and remembered for a minute."""
    from biometric.health import devices_health

    devices = BiometricDevices.objects.filter(is_active=True)
    return JsonResponse(
        {"devices": devices_health(devices, refresh=request.GET.get("refresh") == "1")}
    )


def schedule_device(device, duration):
    """
    Read the device every ``duration`` from now on, the first time at once. The
    scheduler process does it (``biometric.fetch_scheduler``); a ZKTeco device
    must answer first.
    """
    if device.machine_type == "zk":
        conn = zk_client(device, timeout=10).connect()
        try:
            conn.test_voice(index=0)
        finally:
            conn.disconnect()
    device.scheduler_duration = duration
    device.is_scheduler = True
    device.is_live = False  # live capture and a schedule never run together
    device.schedule_claimed_at = None
    device.save()
    ensure_scheduler()


@login_required
@require_http_methods(["POST"])
@install_required
@hx_request_required
@permission_required("biometric.change_biometricdevices")
def biometric_device_unschedule(request, device_id):
    """
    Handles unschedule of attendance capture for a biometric device.

    Parameters:
    - request (HttpRequest): The HTTP request object.
    - device_id (uuid): The ID of the biometric device for which unscheduling is being done.

    Returns:
    - HttpResponse: The message shown on the page after unscheduling.
    """
    device = BiometricDevices.objects.get(id=device_id)
    device.is_scheduler = False
    device.save()
    return HttpResponse(
        render_connection_response(
            _("Device Unscheduled"),
            _("Attendance Fetching Has Been Stopped."),
            "success",
        )
    )


@login_required
@install_required
@hx_request_required
@permission_required("biometric.add_biometricdevices")
def biometric_device_add(request):
    """
    Handles the addition of a new biometric device.

    Parameters:
    - request (HttpRequest): The HTTP request object containing data about the request.

    Returns:
    - HttpResponse: Renders the 'add_biometric_device.html' template with the biometric device form.
    """
    previous_data = unquote(request.GET.urlencode())
    previous_data = (
        previous_data[3:] if previous_data.startswith("pd=") else previous_data
    )
    biometric_form = BiometricDeviceForm()
    if request.method == "POST":
        biometric_form = BiometricDeviceForm(request.POST)
        if biometric_form.is_valid():
            biometric_form.save()
            messages.success(request, _("Biometric device added successfully."))
            biometric_form = BiometricDeviceForm()
    context = {"biometric_form": biometric_form, "pd": previous_data}
    return render(request, "biometric/biometric_device_form.html", context)


@login_required
@install_required
@hx_request_required
@permission_required("biometric.change_biometricdevices")
def biometric_device_edit(request, device_id):
    """
    Handles the editing of an existing biometric device.

    Parameters:
    - request (HttpRequest): The HTTP request object containing data about the request.
    - device_id (uuid): The ID of the biometric device to be edited.

    Returns:
    - HttpResponse: Renders the 'edit_biometric_device.html' template with the biometric
                    device form pre-filled with existing data.
    """
    device = BiometricDevices.find(device_id)
    if not device:
        messages.error(request, _("Biometric device not found."))
        return render(request, "biometric/biometric_device_form.html")
    biometric_form = BiometricDeviceForm(instance=device)
    if request.method == "POST":
        biometric_form = BiometricDeviceForm(request.POST, instance=device)
        if biometric_form.is_valid():
            biometric_form.save()
            messages.success(request, _("Biometric device updated successfully."))
    context = {
        "biometric_form": biometric_form,
        "device_id": device_id,
    }
    return render(request, "biometric/biometric_device_form.html", context)


@login_required
@require_http_methods(["POST"])
@install_required
@hx_request_required
@permission_required("biometric.change_biometricdevices")
def biometric_device_archive(request, device_id):
    """
    This method is used to archive or un-archive devices
    """
    previous_data = request.GET.urlencode()
    device_obj = BiometricDevices.find(device_id)
    if not device_obj:
        messages.error(request, _("Biometric device not found."))
        return redirect(f"/biometric/view-biometric-devices/?{previous_data}")
    device_obj.is_active = not device_obj.is_active
    device_obj.save()
    message = _("archived") if not device_obj.is_active else _("un-archived")
    messages.success(request, _("Device is %(message)s") % {"message": message})
    return redirect(f"/biometric/view-biometric-devices/?{previous_data}")


@login_required
@require_http_methods(["POST"])
@install_required
@hx_request_required
@permission_required("biometric.delete_biometricdevices")
def biometric_device_delete(request, device_id):
    """
    Handles the deletion of a biometric device.

    Parameters:
    - request (HttpRequest): The HTTP request object containing data about the request.
    - device_id (uuid): The ID of the biometric device to be deleted.

    Returns:
    - HttpResponseRedirect: Redirects to the 'view-biometric-devices' page after deleting the
                            biometric device.

    """
    previous_data = request.GET.urlencode()
    device_obj = BiometricDevices.find(device_id)
    if not device_obj:
        messages.error(request, _("Biometric device not found."))
        return redirect(f"/biometric/view-biometric-devices/?{previous_data}")
    device_obj.delete()
    messages.success(request, _("Biometric device deleted successfully."))
    return redirect(f"/biometric/view-biometric-devices/?{previous_data}")


def render_connection_response(title, text, icon):
    """
    Helper function to render the connection
    response from device test connection.
    """
    context = {
        "title": title,
        "text": text,
        "icon": icon,
    }
    return render_to_string("biometric/test_connection_script.html", context)


def test_zkteco_connection(device):
    """Test connection for ZKTeco device."""
    conn = None
    port_no = device.port
    machine_ip = device.machine_ip
    password = device.zk_password
    zk_device = zk_client(device)
    try:
        conn = zk_device.connect()
        conn.test_voice(index=0)
        find_employees_in_zk(device.id)
        return render_connection_response(
            _("Connection Successful"),
            _("ZKTeco test connection successful."),
            "success",
        )
    except zk_exception.ZKErrorResponse:
        return render_connection_response(
            _("Authentication Error"),
            _("Double-check the provided IP, Port, and Password."),
            "warning",
        )
    except Exception:
        logger.error("ZKTeco connection error", exc_info=True)
        return render_connection_response(
            _("Connection unsuccessful"),
            _("Please check the IP, Port, and Password."),
            "warning",
        )
    finally:
        if conn is not None:
            conn.disconnect()


def test_anviz_connection(device):
    """Test connection for Anviz device."""

    try:
        anviz = anviz_client(device)
        test_response = anviz.test_connection()

        if test_response.get("token"):
            device.api_token = test_response.get("token")
            device.api_expires = test_response.get("expires")
            device.save()
            records = anviz.get_attendance_records()

            return render_connection_response(
                _("Connection Successful"),
                _("Anviz test connection successful."),
                "success",
            )
        else:
            return render_connection_response(
                _("Connection unsuccessful"),
                _("API credentials might be incorrect."),
                "warning",
            )
    except Exception as error:
        logger.error("Anviz connection error", exc_info=True)
        return render_connection_response(
            _("Connection unsuccessful"), _("API request failed."), "warning"
        )


def test_cosec_connection(device):
    """Test connection for COSEC device."""
    cosec = cosec_client(device, timeout=10)
    response = cosec.basic_config()
    if response.get("app"):
        find_employees_in_cosec(device.id)
        return render_connection_response(
            _("Connection Successful"),
            _("Matrix test connection successful."),
            "success",
        )
    else:
        return render_connection_response(
            _("Connection unsuccessful"),
            _("Double-check the provided Machine IP, Username, and Password."),
            "warning",
        )


def test_dahua_connection(device):
    """Test connection for Dahua device."""
    dahua = dahua_client(device)
    response = dahua.get_system_info()
    if response.get("status_code") == 200:
        return render_connection_response(
            _("Connection Successful"),
            _("Dahua test connection successful."),
            "success",
        )
    else:
        return render_connection_response(
            _("Connection unsuccessful"),
            _("Double-check the provided Machine IP, Username, and Password."),
            "warning",
        )


def test_etimeoffice_connection(device):
    """Test connection for e-TimeOffice device."""
    now = datetime.now()
    etimeoffice = etimeoffice_client(device)

    from_date = f"{now.day:02d}/{now.month:02d}/{now.year}_00:00"
    to_date = (
        f"{now.day:02d}/{now.month:02d}/{now.year}_{now.hour:02d}:{now.minute:02d}"
    )

    try:
        response = etimeoffice.download_punch_data(from_date=from_date, to_date=to_date)
        if response.get("Msg") == "Success":
            return render_connection_response(
                _("Connection Successful"),
                _("e-Time Office test connection successful."),
                "success",
            )

        error_msg = response.get("Message")
        return render_connection_response(
            _("Connection unsuccessful"),
            _("Double-check the provided API Url, Username, and Password: {}").format(
                error_msg
            ),
            "warning",
        )

    except Exception as e:
        return render_connection_response(
            _("Connection error"),
            _(f"API request failed with exception: {str(e)}"),
            "danger",
        )


@login_required
@install_required
@hx_request_required
@permission_required("biometric.view_biometricdevices")
def biometric_device_test(request, device_id):
    """
    Test the connection with the specified biometric device.
    """

    # Retrieve device and validate
    device = BiometricDevices.objects.filter(id=device_id).first()
    if not device:
        return HttpResponse("Device not found.", status=404)

    script = ""
    try:
        if device.machine_type == "zk":
            script = test_zkteco_connection(device)
        elif device.machine_type == "anviz":
            script = test_anviz_connection(device)
        elif device.machine_type == "cosec":
            script = test_cosec_connection(device)
        elif device.machine_type == "dahua":
            script = test_dahua_connection(device)
        elif device.machine_type == "etimeoffice":
            script = test_etimeoffice_connection(device)
        else:
            script = render_connection_response(
                "Connection unsuccessful",
                "Please select a valid biometric device.",
                "warning",
            )
    except DeviceConnectionError as error:
        script = render_connection_response(
            _("Connection unsuccessful"), str(error), "warning"
        )
    except Exception:
        logger.error("Error in biometric_device_test", exc_info=True)
        script = render_connection_response(
            "Connection unsuccessful", "An unexpected error occurred.", "warning"
        )

    return HttpResponse(script)


PREVIEW_KEY = "biometric_fetch_preview"


def _pack_read(read):
    """The read punches in a form the session keeps, so Confirm keeps exactly what the summary showed."""
    return {
        "entries": [
            [emp, moment.isoformat(), code, str(device.pk), place["location"]]
            for emp, moment, code, device, place in read["entries"]
        ],
        "markers": {
            str(pk): [day.isoformat(), moment.isoformat()]
            for pk, (day, moment) in read["markers"].items()
        },
        "read_ids": [str(pk) for pk in read["read_ids"]],
        "count": read["count"],
        "employees": sorted(read["employees"]),
        "errors": read["errors"],
    }


def _unpack_read(data):
    from datetime import date, time

    devices = BiometricDevices.objects.in_bulk(
        {item[3] for item in data["entries"]}
        | set(data["read_ids"])
        | set(data["markers"])
    )
    devices = {str(pk): device for pk, device in devices.items()}
    return {
        "entries": [
            (
                emp,
                datetime.fromisoformat(moment),
                code,
                devices[device_id],
                {"location": location},
            )
            for emp, moment, code, device_id, location in data["entries"]
            if device_id in devices
        ],
        "markers": {
            pk: (date.fromisoformat(day), time.fromisoformat(moment))
            for pk, (day, moment) in data["markers"].items()
            if pk in devices
        },
        "read_ids": [pk for pk in data["read_ids"] if pk in devices],
        "count": data["count"],
        "employees": set(data["employees"]),
        "errors": data["errors"],
    }


def _fetch_failure(read):
    """The warning to show when no device answered, else None."""
    if not read["errors"] or read["read_ids"]:
        return None
    error = "; ".join(read["errors"])
    if "Authentication" in error:
        return render_connection_response(
            _("Authentication Error"),
            _("Double-check the provided IP, Port, and Password."),
            "warning",
        )
    return render_connection_response(
        _("Connection Unsuccessful"),
        _(f"Please check the IP, Port, and Password. Error: {error}"),
        "warning",
    )


def _kept_response(count, new):
    return render_connection_response(
        _("Logs Fetched Successfully"),
        _("%(new)s New Punches Kept, %(read)s Read From The Device.")
        % {"new": new, "read": count},
        "success",
    )


def _review_fetch(request, read):
    """
    Show what keeping the punches just read would do, and keep them only on Confirm. Nothing is written for the
    summary. When keeping them would change nothing, they are kept at once: only the last fetch time moves.
    """
    import uuid

    failure = _fetch_failure(read)
    if failure:
        return HttpResponse(failure)
    (count, _error, new, totals), report = dry_run(lambda: apply_zk_punches(read))
    html, changed = render_summary(report, totals, {"read": count, "new": new})
    if not changed:
        count, error, new, _totals = apply_zk_punches(read)
        return HttpResponse(_kept_response(count, new))
    token = uuid.uuid4().hex
    request.session[PREVIEW_KEY] = {"token": token, "read": _pack_read(read)}
    return HttpResponse(
        render_to_string(
            "biometric/fetch_review_script.html",
            {
                "title": _("Review Before Keeping The Logs"),
                "html": html,
                "token": token,
                "confirm_url": reverse("biometric-device-fetch-confirm"),
                "confirm": _("Confirm And Keep"),
                "cancel": _("Cancel"),
                "waiting": _("Keeping The Logs"),
                "failed": _("The Logs Could Not Be Kept, Try Again."),
            },
            request=request,
        )
    )


@login_required
@require_http_methods(["POST"])
@install_required
@hx_request_required
@permission_required("biometric.change_biometricdevices")
def biometric_device_fetch_confirm(request):
    """Keep the punches whose summary was just confirmed."""
    held = request.session.pop(PREVIEW_KEY, None)
    if not held or held["token"] != request.POST.get("token"):
        return HttpResponse(
            render_connection_response(
                _("Summary Expired"),
                _("Fetch The Logs Again To Review Them."),
                "warning",
            )
        )
    count, error, new, _totals = apply_zk_punches(_unpack_read(held["read"]))
    if error:
        return HttpResponse(
            render_connection_response(_("Logs Kept With Errors"), error, "warning")
        )
    return HttpResponse(_kept_response(count, new))


@login_required
@require_http_methods(["POST"])
@install_required
@hx_request_required
@permission_required("biometric.change_biometricdevices")
@device_errors
def biometric_device_bulk_fetch_logs(request):
    script = ""
    zk_ids = request.POST.getlist("selected_device_ids")
    zk_devices = BiometricDevices.objects.filter(id__in=zk_ids, machine_type="zk")

    if not zk_devices:
        messages.error(request, "")
        script = render_connection_response(
            _("Biometric device not supported."),
            _(
                "Bulk log fetching is currently available only for ZKTeco / eSSL devices. Support for other biometric systems will be added soon."
            ),
            "warning",
        )
        return HttpResponse(script)

    return _review_fetch(request, read_zk_punches(zk_devices))


@login_required
@require_http_methods(["POST"])
@install_required
@hx_request_required
@permission_required("biometric.change_biometricdevices")
@device_errors
def biometric_device_fetch_logs(request, device_id=None):
    """
    Fetches biometric attendance logs from a specified device.

    This view function connects to a biometric device based on the device type (zk, anviz, cosec, dahua, or etimeoffice)
    and retrieves the attendance logs.
    """
    device = BiometricDevices.find(device_id)
    if not device:
        return HttpResponse("Device not found.", status=404)
    script = ""
    attendance_count = None
    if device.machine_type == "zk":
        return _review_fetch(request, read_zk_punches(device))
    elif device.machine_type == "anviz":
        attendance_count = anviz_biometric_attendance_logs(device)
        if isinstance(attendance_count, int):
            script = render_connection_response(
                _("Logs Fetched Successfully"),
                _(
                    f"Biometric attendance logs fetched successfully. Total records: {attendance_count}"
                ),
                "success",
            )
        else:
            script = render_connection_response(
                _("Connection unsuccessful"),
                _("API credentials might be incorrect."),
                "warning",
            )

    elif device.machine_type == "cosec":
        attendance_count = cosec_biometric_attendance_logs(device)
        if isinstance(attendance_count, int):
            script = render_connection_response(
                _("Logs Fetched Successfully"),
                _(
                    f"Biometric attendance logs fetched successfully. Total records: {attendance_count}"
                ),
                "success",
            )
        else:
            script = render_connection_response(
                _("Connection unsuccessful"),
                _("Double-check the provided Machine IP, Username, and Password."),
                "warning",
            )
    elif device.machine_type == "dahua":
        attendance_count = dahua_biometric_attendance_logs(device)
        if isinstance(attendance_count, int):
            script = render_connection_response(
                _("Logs Fetched Successfully"),
                _(
                    f"Biometric attendance logs fetched successfully. Total records: {attendance_count}"
                ),
                "success",
            )
        else:
            script = render_connection_response(
                _("Connection unsuccessful"),
                _("Double-check the provided Machine IP, Username, and Password."),
                "warning",
            )
    elif device.machine_type == "etimeoffice":
        attendance_count = etimeoffice_biometric_attendance_logs(device)
        if isinstance(attendance_count, int):
            script = render_connection_response(
                _("Logs Fetched Successfully"),
                _(
                    f"Biometric attendance logs fetched successfully. Total records: {attendance_count}"
                ),
                "success",
            )
        else:
            script = render_connection_response(
                _("Connection unsuccessful"),
                _("Double-check the provided API Url, Username, and Password"),
                "warning",
            )
    else:
        script = render_connection_response(
            "Connection unsuccessful",
            "Please select a valid biometric device.",
            "warning",
        )
    if device.machine_type != "zk" and isinstance(attendance_count, int):
        BiometricDevices.mark_fetched([device])

    return HttpResponse(script)


def zk_device_users(device, refresh=False):
    """The device's users and enrolled fingers, cached so search and paging skip the device."""
    key = f"biometric:zk-users:{device.pk}"
    users = None if refresh else cache.get(key)
    if users is None:
        conn = zk_client(device, timeout=1).connect()
        try:
            conn.enable_device()
            device_users = conn.get_users()
            try:  # 1002
                templates = conn.get_templates()
            except Exception:
                logger.warning("Could not read fingerprints", exc_info=True)
                templates = []
        finally:
            conn.disconnect()
        fingers = {}
        for template in templates:
            fingers.setdefault(template.uid, []).append(template.fid)
        users = [
            (user.uid, user.user_id, user.name, fingers.get(user.uid, []))
            for user in device_users
        ]
        cache.set(key, users, ZK_USERS_CACHE_SECONDS)
    return users


def link_matching_badges(device, users):
    """
    Connect device users whose user ID is an active employee's badge ID.

    A user someone unlinked on purpose stays unlinked until it is linked again by hand.
    """
    mapped = BiometricEmployees.objects.filter(device_id=device)
    taken_ids = set(mapped.values_list("user_id", flat=True))
    marks = BiometricUnlinkedUser.objects.filter(device_id=device)
    marks.filter(user_id__in=taken_ids).delete()  # linked since, by hand
    held_back = set(marks.values_list("user_id", flat=True))
    free = {
        user[1]: user[0]
        for user in users
        if user[1] not in taken_ids and user[1] not in held_back
    }
    employees = (
        Employee.objects.filter(is_active=True, badge_id__in=list(free))
        .exclude(pk__in=mapped.values("employee_id"))
        .values_list("pk", "badge_id")
    )
    BiometricEmployees.objects.bulk_create(
        BiometricEmployees(
            uid=free[badge_id],
            user_id=badge_id,
            employee_id_id=employee_id,
            device_id=device,
        )
        for employee_id, badge_id in employees
    )


NOT_EMPLOYEE_FILTERS = {
    "search",
    "search_field",
    "selected_search_field",
}  # the list has a search of its own


def employee_filter_ids(filters):
    """
    The employees the Employee filter matches, for the filter fields set in ``filters``.

    Returns:
        (ids, how many fields are set); ids is None when none is set.
    """
    if not filters:
        return None, 0
    data = filters.copy()
    for name in NOT_EMPLOYEE_FILTERS:
        data.pop(name, None)
    employee_filter = EmployeeFilter(
        data, queryset=Employee.objects.filter(is_active=True)
    )
    applied = sum(
        1
        for name in employee_filter.form.fields
        if any(value not in ("", "unknown") for value in data.getlist(name))
    )
    applied += sum(
        1 for value in data.getlist("custom_field") if value
    )  # "+ Add Filter" rows
    if not applied:
        return None, 0
    return set(employee_filter.qs.values_list("pk", flat=True)), applied


GROUP_FIELDS = (
    ("status", _("Mapping Status")),
    ("department", _("Department")),
    ("job_position", _("Job Position")),
    ("company", _("Company")),
    ("fingerprint", _("Fingerprint")),
)
NOT_SPECIFIED = _("Not Specified")


def group_levels(values):
    """
    The group by levels asked for, in order.

    No value gives the default (mapping status); "none" alone gives a flat list.
    """
    valid = dict(GROUP_FIELDS)
    if not values:
        return ["status"]
    levels = []
    for value in values:
        if value in valid and value not in levels:
            levels.append(value)
    return levels


def group_value(field, user, employee):
    """(sort key, label) of the group a device user falls in for a group by field."""
    if field == "status":
        return (0, str(_("Mapped"))) if employee else (1, str(_("Not Mapped")))
    if field == "fingerprint":
        return (0, str(_("Enrolled"))) if user[3] else (1, str(_("Not Enrolled")))
    work_info = getattr(employee, "employee_work_info", None)
    related = {
        "department": "department_id",
        "job_position": "job_position_id",
        "company": "company_id",
    }[field]
    value = getattr(work_info, related, None)
    if not value:
        return (0, str(NOT_SPECIFIED))
    return (1, str(value))


class GroupedUsers:
    """The device users as a tree of nested groups, each group's leaf paged on its own."""

    def __init__(self, tree, total):
        self.tree = tree
        self.total = total
        self.grouped = True

    def __len__(self):
        return self.total

    def __iter__(self):
        def leaves(nodes):
            for node in nodes:
                if node.children is not None:
                    yield from leaves(node.children)
                else:
                    yield from node.list.object_list

        return leaves(self.tree)


def group_request(get):
    """(group by levels, the page of each group) asked for by a request's query."""
    levels = group_levels(get.getlist("group"))
    pages = {
        key[len("page_") :]: value
        for key, value in get.items()
        if key.startswith("page_")
    }
    return levels, pages


def zk_employees_page(
    device,
    page_number,
    search=None,
    refresh=False,
    link=False,
    status=None,
    filters=None,
    group=None,
    group_pages=None,
):
    """
    The device's users with the employee of each, flat (one page) or in nested groups.

    The Employee filter keeps the users whose employee it matches (a user with no employee never matches it).
    ``group`` is the list of group by fields; each group shows ``USERS_PER_GROUP`` users at a time, its page
    being ``group_pages[path]``. With no group the unmapped users come first.
    """
    users = zk_device_users(device, refresh)
    if link:
        link_matching_badges(device, users)
    mapped = BiometricEmployees.objects.filter(device_id=device).select_related(
        "employee_id__employee_work_info__job_position_id__department_id",
        "employee_id__employee_work_info__department_id",
        "employee_id__employee_work_info__company_id",
    )
    lookup, added = {}, set()
    for bio in mapped:
        lookup[bio.user_id] = bio.employee_id
        if bio.added_from_horilla:
            added.add(bio.user_id)
    if search:
        text = search.strip().lower()
        users = [
            user
            for user in users
            if text in f"{user[1]} {user[2]}".lower()
            or (user[1] in lookup and text in lookup[user[1]].get_full_name().lower())
        ]
    matching, filter_count = employee_filter_ids(filters)
    if matching is not None:
        users = [
            user
            for user in users
            if user[1] in lookup and lookup[user[1]].pk in matching
        ]
    mapped_count = sum(user[1] in lookup for user in users)
    counts = {
        "all": len(users),
        "mapped": mapped_count,
        "unmapped": len(users) - mapped_count,
    }
    if status in ("mapped", "unmapped"):
        users = [u for u in users if (u[1] in lookup) == (status == "mapped")]
    levels = group or []

    def rows_of(shown):
        """Details are built for the shown users only."""
        rows = []
        for uid, user_id, name, finger in shown:
            employee = lookup.get(user_id)
            work_info = getattr(employee, "employee_work_info", None)
            rows.append(
                SimpleNamespace(
                    uid=uid,
                    user_id=user_id,
                    name=name,
                    finger=finger,
                    employee=employee,
                    can_delete=user_id in added,
                    group="mapped" if employee else "unmapped",
                    badge_id=getattr(employee, "badge_id", None),
                    work_email=getattr(work_info, "email", None) or None,
                    job_position=getattr(work_info, "job_position_id", None),
                )
            )
        return rows

    def paged(members, number):
        page = HorillaPaginator(members, USERS_PER_GROUP).get_page(number)
        page.object_list = rows_of(page.object_list)
        return page

    def nodes_of(members, depth, path):
        field = levels[depth]
        buckets = {}
        for user in members:
            buckets.setdefault(
                group_value(field, user, lookup.get(user[1])), []
            ).append(user)
        nodes = []
        for index, key in enumerate(sorted(buckets)):
            members_here = buckets[key]
            node_path = f"{path}-{index}" if path else str(index)
            node = SimpleNamespace(
                path=node_path,
                label=key[1],
                field=dict(GROUP_FIELDS)[field],
                level=depth,
                count=len(members_here),
                dot=(
                    ("yellowgreen" if key[0] == 0 else "orange")
                    if field == "status"
                    else ""
                ),
                children=None,
                list=None,
            )
            if depth + 1 < len(levels):
                node.children = nodes_of(members_here, depth + 1, node_path)
            else:
                node.list = paged(members_here, (group_pages or {}).get(node_path))
            nodes.append(node)
        return nodes

    if levels:
        page = GroupedUsers(nodes_of(users, 0, ""), len(users))
    else:
        users = sorted(users, key=lambda user: user[1] in lookup)  # the unmapped first
        page = paged(users, page_number)
        page.grouped = False
    page.status_counts = counts
    page.status = status if status in ("mapped", "unmapped") else ""
    page.filter_count = filter_count
    page.levels = [(key, dict(GROUP_FIELDS)[key]) for key in levels]
    page.group_fields = GROUP_FIELDS
    page.group_keys = [key for key, _label in GROUP_FIELDS]
    return page


def cosec_employee_fetch(device_id):
    """
    Fetch employee data from the COSEC biometric device associated with the specified device ID.

    Parameters:
    - device_id: ID of the biometric device.

    Returns:
    - list: A list of dictionaries, where each dictionary represents an employee with associated
            data including user ID, employee ID, finger count, and card count.
    """
    users = []
    device = BiometricDevices.objects.get(id=device_id)
    employees = BiometricEmployees.objects.filter(device_id=device)
    cosec = cosec_client(device)
    for employee in employees:
        user = cosec.get_cosec_user(user_id=employee.user_id)
        if user.get("user-id"):
            user["employee_id"] = employee.employee_id
            user_credential = cosec.get_user_credential_count(user_id=employee.user_id)
            user["finger-count"] = user_credential.get("finger-count")
            user["face-count"] = user_credential.get("face-count")
            user["card-count"] = user_credential.get("card-count")
            new_dict = {}
            for key, value in user.items():
                new_key = key.replace("-", "_")
                new_dict[new_key] = value
            users.append(new_dict)
        else:
            BiometricEmployees.objects.get(id=employee.id).delete()
    return users


def find_employees_in_cosec(device_id):
    """
    Synchronize active employees with a COSEC biometric device.

    This function retrieves a list of active employees from the database,
    checks their presence on a specified COSEC biometric device, and updates
    the database with employees who are registered on the COSEC device.

    Args:
        device_id (uuid): The ID of the biometric device to synchronize with.
    """
    device = BiometricDevices.objects.get(id=device_id)
    employees = Employee.objects.filter(is_active=True).values_list("id", "badge_id")
    cosec = cosec_client(device)
    existing_user_ids = BiometricEmployees.objects.filter(device_id=device).values_list(
        "user_id", flat=True
    )
    biometric_employees_to_create = []
    for employee_id, badge_id in employees:
        if badge_id and badge_id.isalnum() and len(badge_id) <= 15:
            user = cosec.get_cosec_user(user_id=badge_id)
            if user.get("user-id") and user.get("user-id") not in existing_user_ids:
                biometric_employees_to_create.append(
                    BiometricEmployees(
                        ref_user_id=user.get("ref-user-id"),
                        user_id=user.get("user-id"),
                        employee_id_id=employee_id,
                        device_id_id=device_id,
                    )
                )
    BiometricEmployees.objects.bulk_create(biometric_employees_to_create)


def find_employees_in_zk(device_id):
    """Connect the employees of a ZK device whose badge ID is their user ID."""
    device = BiometricDevices.objects.get(id=device_id)
    link_matching_badges(device, zk_device_users(device, refresh=True))


@login_required
@install_required
@permission_required("biometric.view_biometricemployees")
def biometric_device_employees(request, device_id, **kwargs):
    """
    View function to display employees associated with a biometric device.

    Depending on the machine type of the biometric device (either "zk" or "cosec"),
    this function fetches the relevant employees and renders the appropriate template.

    Args:
        request (HttpRequest): The HTTP request object.
        device_id (uuid): The ID of the biometric device.
        **kwargs: Additional keyword arguments.

    Returns:
        HttpResponse: The rendered template response or a redirect to `biometric_devices_view`
                      in case of an error.
    """
    previous_data = request.GET.urlencode()
    device = BiometricDevices.find(device_id)
    if device:
        try:
            if device.machine_type == "zk":
                employee_add_form = EmployeeBiometricAddForm()
                levels, pages = group_request(request.GET)
                employees = zk_employees_page(
                    device,
                    request.GET.get("page"),
                    refresh=True,
                    link=request.user.has_perm("biometric.add_biometricemployees"),
                    filters=request.GET,
                    group=levels,
                    group_pages=pages,
                )
                employee_filter = EmployeeFilter()
                context = {
                    "employees": employees,
                    "device_id": device_id,
                    "form": employee_add_form,
                    "filter_form": employee_filter.form,
                    "custom_filter_fields": employee_filter.custom_filter_fields,
                    "custom_filter_rows": employee_filter.custom_filter_rows,
                    "pd": previous_data,
                }
                return render(
                    request, "biometric/view_employees_biometric.html", context
                )
            if device.machine_type == "cosec":
                employee_add_form = CosecUserAddForm()
                employees = cosec_employee_fetch(device_id)
                employees = biometric_paginator_qry(
                    employees, int(request.GET.get("page", 1))
                )
                context = {
                    "employees": employees,
                    "device_id": device.id,
                    "form": employee_add_form,
                    "pd": previous_data,
                }
                return render(request, "biometric/view_cosec_employees.html", context)
            if device.machine_type == "dahua":
                employees = BiometricEmployees.objects.filter(device_id=device_id)
                context = {
                    "device_id": device.id,
                    "employees": employees,
                }
                return render(
                    request, "biometric_users/dahua/view_dahua_employees.html", context
                )
            if device.machine_type == "etimeoffice":
                employees = BiometricEmployees.objects.filter(device_id=device_id)
                context = {
                    "device_id": device.id,
                    "employees": employees,
                }
                return render(
                    request,
                    "biometric_users/etimeoffice/view_etimeoffice_employees.html",
                    context,
                )
        except Exception:
            logger.exception("Could not open the device employees")
            messages.info(
                request,
                _(
                    "Failed to establish a connection. Please verify the accuracy of the IP\
                    Address , Port No. and Password of the device."
                ),
            )
    else:
        messages.error(request, _("Biometric device not found"))
    return redirect(biometric_devices_view)


@login_required
@install_required
@hx_request_required
@permission_required("biometric.view_biometricemployees")
@device_errors
def search_employee_device(request):
    """
    View function to search for employees associated with a specific biometric device.

    This function handles searching employees based on their first name and the type of
    biometric device (either "zk" or "cosec"). It then renders the appropriate template
    with the filtered employee list.

    Args:
        request (HttpRequest): The HTTP request object.

    Returns:
        HttpResponse: The rendered template response with the context.
    """
    previous_data = request.GET.urlencode()
    device_id = request.GET.get("device")
    device = BiometricDevices.objects.get(id=device_id)
    search = request.GET.get("search")
    if device.machine_type == "zk":
        levels, pages = group_request(request.GET)
        employees = zk_employees_page(
            device,
            request.GET.get("page"),
            search,
            status=request.GET.get("status"),
            filters=request.GET,
            group=levels,
            group_pages=pages,
        )
        template = "biometric/list_employees_biometric.html"
        context = {
            "employees": employees,
            "device_id": device_id,
            "pd": previous_data,
        }
    elif device.machine_type == "dahua" or device.machine_type == "etimeoffice":
        search_employees = BiometricEmployees.objects.filter(device_id=device)
        if search:
            search_employees = search_employees.filter(
                Q(employee_id__employee_first_name__icontains=search)
                | Q(employee_id__employee_last_name__icontains=search)
            )
        template = (
            "biometric_users/dahua/list_dahua_employees.html"
            if device.machine_type == "dahua"
            else "biometric_users/etimeoffice/list_etimeoffice_employees.html"
        )
        context = {
            "device_id": device.id,
            "employees": search_employees,
        }

    else:
        employees = cosec_employee_fetch(device_id)
        if search:
            search_employees = BiometricEmployees.objects.filter(
                device_id=device
            ).filter(
                Q(employee_id__employee_first_name__icontains=search)
                | Q(employee_id__employee_last_name__icontains=search)
            )
        else:
            search_employees = BiometricEmployees.objects.filter(device_id=device)
        queryset_user_ids = [employee.user_id for employee in search_employees]
        filtered_employees = [
            employee
            for employee in employees
            if employee["user_id"] in queryset_user_ids
        ]
        filtered_employees = biometric_paginator_qry(
            filtered_employees, int(request.GET.get("page", 1))
        )
        template = "biometric/list_employees_cosec_biometric.html"
        context = {
            "employees": filtered_employees,
            "device_id": device_id,
            "pd": previous_data,
        }
    return render(request, template, context)


@login_required
@require_http_methods(["POST"])
@install_required
@permission_required("biometric.delete_biometricemployees")
@device_errors
def delete_biometric_user(request, uid, device_id):
    """
    This function connects to the specified biometric device, deletes the user
    identified by the given UID, and removes the corresponding entry from the
    BiometricEmployees table in the local database

    Args:
        request (HttpRequest): The HTTP request object.
        uid (str): The UID of the user to be deleted from the biometric device.
        device_id (uuid): The ID of the biometric device.

    Returns:
        HttpResponse: A redirect response to the list of employees for the specified
                      biometric device.
    """
    mappings = _device_mappings(request, device_id)
    employee_bio = mappings.filter(uid=uid).first() if mappings is not None else None
    if employee_bio is None:
        messages.error(request, _("Biometric user not found."))
        return redirect("/biometric/view-biometric-devices/")
    if not employee_bio.added_from_horilla:
        messages.error(request, _("Only users added from Horilla can be deleted"))
        return redirect(f"/biometric/biometric-device-employees/{device_id}/")
    device = employee_bio.device_id
    zk_device = zk_client(device)
    conn = zk_device.connect()
    conn.delete_user(uid=uid)
    employee_bio.delete()
    messages.success(
        request,
        _("{} successfully removed from the biometric device.").format(
            employee_bio.employee_id
        ),
    )
    redirect_url = f"/biometric/biometric-device-employees/{device_id}/"
    return redirect(redirect_url)


@login_required
@require_http_methods(["POST"])
@install_required
@permission_required("biometric.change_biometricemployees")
@device_errors
def enable_cosec_face_recognition(request, user_id, device_id):
    """
    View function to enable face recognition for a user on a COSEC biometric device

    Args:
        request (HttpRequest): The HTTP request object.
        user_id (str): The ID of the user for whom face recognition is to be enabled.
        device_id (uuid): The ID of the COSEC biometric device.

    Returns:
        HttpResponse: A redirect response to the list of employees for the specified
                      biometric device.
    """
    device = BiometricDevices.find(device_id)
    if device:
        cosec = cosec_client(device)
        enable_fr = cosec.enable_user_face_recognition(user_id=user_id, enable_fr=True)
        response_code = enable_fr.get("Response-Code")
        if response_code == "0":
            messages.success(request, _("Face recognition enabled successfully"))
        else:
            messages.error(request, _("Something went wrong when enabling face"))
    else:
        messages.error(request, _("Device not found"))
    return redirect(f"/biometric/biometric-device-employees/{device_id}/")


@login_required
@install_required
@hx_request_required
@permission_required("biometric.change_biometricemployees")
@device_errors
def edit_cosec_user(request, user_id, device_id):
    """
    View function to edit the details of a COSEC biometric user.

    Args:
        request (HttpRequest): The HTTP request object.
        user_id (str): The ID of the user to be edited.
        device_id (uuid): The ID of the COSEC biometric device.

    Returns:
        HttpResponse: The rendered form template for GET requests, and a response with
                      a success message for valid POST requests. Reloads the page after
                      successful update.

    """
    device = BiometricDevices.objects.get(id=device_id)
    cosec = cosec_client(device)
    user = cosec.get_cosec_user(user_id)
    if user.get("name"):
        year = int(user["validity-date-yyyy"])
        month = int(user["validity-date-mm"])
        day = int(user["validity-date-dd"])
        date_object = datetime(year, month, day)
        formatted_date = date_object.strftime("%Y-%m-%d")
        initial_data = {
            "name": user["name"],
            "user_active": bool(int(user["user-active"])),
            "vip": bool(int(user["vip"])),
            "validity_enable": bool(int(user["validity-enable"])),
            "validity_end_date": formatted_date,
        }

        if "by-pass-finger" in user:
            initial_data["by_pass_finger"] = bool(int(user["by-pass-finger"]))

        form = COSECUserForm(initial=initial_data)

        if request.method == "POST":
            form = COSECUserForm(request.POST)
            if form.is_valid():
                name = form.cleaned_data["name"]
                user_active = form.cleaned_data["user_active"]
                vip = form.cleaned_data["vip"]
                validity_enable = form.cleaned_data["validity_enable"]
                validity_end_date_str = str(form.cleaned_data["validity_end_date"])
                validity_end_date = datetime.strptime(
                    validity_end_date_str, "%Y-%m-%d"
                ).date()
                validity_year = validity_end_date.year
                validity_month = validity_end_date.month
                validity_day = validity_end_date.day
                by_pass_finger = form.cleaned_data["by_pass_finger"]
                update_user = cosec.set_cosec_user(
                    user_id=user["user-id"],
                    ref_user_id=user["ref-user-id"],
                    name=name,
                    user_active=int(user_active),
                    vip=int(vip),
                    by_pass_finger=int(by_pass_finger),
                    validity_enable=int(validity_enable),
                    validity_date_dd=validity_day,
                    validity_date_mm=validity_month,
                    validity_date_yyyy=validity_year,
                )
                if (
                    update_user.get("Response-Code")
                    and update_user.get("Response-Code") == "0"
                ):
                    messages.success(
                        request, _("Biometric user data updated successfully")
                    )
                    return HorillaRedirect(request)
                if update_user.get("error"):
                    error = update_user.get("error")
                    if "validity-date-yyyy" in error:
                        form.add_error(
                            None,
                            _(
                                "This date cannot be used as the Validity End Date for\
                                the COSEC Biometric."
                            ),
                        )
        return render(
            request,
            "biometric/edit_cosec_user.html",
            context={"form": form, "user_id": user_id, "device_id": device_id},
        )


@login_required
@require_http_methods(["POST"])
@install_required
@permission_required("biometric.delete_biometricemployees")
@device_errors
def delete_horilla_cosec_user(request, user_id, device_id):
    """
    View function to delete a user from a COSEC biometric device and database.

    Args:
        request (HttpRequest): The HTTP request object.
        user_id (str): The ID of the user to be deleted from the COSEC biometric device.
        device_id (uuid): The ID of the COSEC biometric device.

    Returns:
        HttpResponse: A redirect response to the list of employees for the specified
                      biometric device.
    """
    device = BiometricDevices.find(device_id)
    if device:
        employee_bio = BiometricEmployees.objects.filter(
            user_id=user_id, device_id=device
        ).first()
        cosec = cosec_client(device)
        response = cosec.delete_cosec_user(user_id)
        if response.get("Response-Code") and response.get("Response-Code") == "0":
            employee_bio.delete()
            messages.success(
                request,
                _("{} successfully removed from the biometric device.").format(
                    employee_bio.employee_id
                ),
            )
        else:
            messages.error(request, _("Biometric user not found"))
    else:
        messages.error(request, _("Biometric device not found"))
    redirect_url = (
        f"/biometric/biometric-device-employees/{device_id}/"
        if device
        else "/biometric/view-biometric-devices/"
    )
    return redirect(redirect_url)


@login_required
@require_http_methods(["POST"])
@install_required
@permission_required("biometric.delete_biometricemployees")
def bio_users_bulk_delete(request):
    """
    View function to delete multiple users from a ZK biometric device and the local database.

    Args:
        request (HttpRequest): The HTTP request object.

    Returns:
        JsonResponse: A JSON response indicating the success of the bulk delete operation.

    """
    conn = None
    json_ids = request.POST["ids"]
    device_id = request.POST["deviceId"]
    ids = json.loads(json_ids)
    device = BiometricDevices.objects.get(id=device_id)
    try:
        zk_device = zk_client(device)
        conn = zk_device.connect()
        for user_id in ids:
            user_id = int(user_id)
            employee_bio = BiometricEmployees.objects.filter(
                user_id=user_id, device_id=device, added_from_horilla=True
            ).first()
            if employee_bio is None:
                messages.warning(
                    request,
                    _("User ID {} was not added from Horilla, so it was kept").format(
                        user_id
                    ),
                )
                continue
            conn.delete_user(user_id=user_id)
            employee_bio.delete()
            conn.refresh_data()
            messages.success(
                request,
                _("{} successfully removed from the biometric device.").format(
                    employee_bio.employee_id
                ),
            )
    except Exception as error:
        logger.error("An error occurred: %s", error)
    return JsonResponse({"messages": "Success"})


@login_required
@require_http_methods(["POST"])
@install_required
@permission_required("biometric.delete_biometricemployees")
def cosec_users_bulk_delete(request):
    """
    View function to delete multiple users from a COSEC biometric device and database.

    Args:
        request (HttpRequest): The HTTP request object.

    Returns:
        JsonResponse: A JSON response indicating the success of the bulk delete operation.
    """
    json_ids = request.POST["ids"]
    device_id = request.POST["deviceId"]
    ids = json.loads(json_ids)
    device = BiometricDevices.objects.get(id=device_id)
    try:
        cosec = cosec_client(device)
        for user_id in ids:
            cosec.delete_cosec_user(user_id=user_id)
            employee_bio = BiometricEmployees.objects.filter(
                user_id=user_id, device_id=device
            ).first()
            if employee_bio:
                employee_bio.delete()
            messages.success(
                request,
                f"{employee_bio.employee_id} "
                + _("successfully removed from the biometric device."),
            )

    except Exception as error:
        logger.error("An error occurred: %s", error)
    return JsonResponse({"messages": "Success"})


def _device_name(name):
    """A name as compared with a device's, which keeps only 24 characters."""
    return " ".join(str(name).split())[:24].strip().casefold()


def add_zk_users(request, device, form):
    """Create the chosen employees on a ZK device, or none if one is a duplicate."""
    employees = form.cleaned_data["employee_ids"]
    conn = None
    try:
        conn = zk_client(device).connect()
        conn.enable_device()
        # Fetch once: get_users() is a round trip to the device.
        device_users = conn.get_users()
        mapped = {
            bio.user_id: bio.employee_id_id
            for bio in BiometricEmployees.objects.filter(device_id=device)
        }
        mapped_employees = {employee: user for user, employee in mapped.items()}
        unmapped = [user for user in device_users if str(user.user_id) not in mapped]
        for employee in employees:
            if employee.pk in mapped_employees:
                form.add_error(
                    None,
                    _("{} is already mapped to device user ID {}").format(
                        employee.get_full_name(), mapped_employees[employee.pk]
                    ),
                )
                continue
            same = next(
                (
                    user
                    for user in unmapped
                    if str(user.user_id) == employee.badge_id
                    or _device_name(user.name) == _device_name(employee.get_full_name())
                ),
                None,
            )
            if same:
                form.add_error(
                    None,
                    _(
                        "{} is already on the device as user ID {}. Use Map instead"
                    ).format(employee.get_full_name(), same.user_id),
                )
        if form.errors:
            return False

        uids = {user.uid for user in device_users}
        # The device reports user_id as a string, so compare like with like
        user_ids = {str(user.user_id) for user in device_users} | set(mapped)
        uid, user_id = 1, 1000
        for employee in employees:
            while uid in uids or str(user_id) in user_ids:
                uid += 1
                user_id += 1
            uids.add(uid)
            user_ids.add(str(user_id))
            conn.set_user(
                uid=uid,
                name=employee.get_full_name(),
                password="",
                group_id="",
                user_id=str(user_id),
                card=0,
            )
            BiometricEmployees.objects.create(
                uid=uid,
                user_id=str(user_id),
                employee_id=employee,
                device_id=device,
                added_from_horilla=True,
            )
            messages.success(
                request,
                _("{} added to biometric device successfully").format(employee),
            )
        return True
    except Exception:
        logger.error("Could not add users to %s", device.name, exc_info=True)
        form.add_error(None, _("Could not add the employees to the device"))
        return False
    finally:
        if conn is not None:
            conn.disconnect()


@login_required
@install_required
@hx_request_required
@permission_required("biometric.add_biometricemployees")
def add_biometric_user(request, device_id):
    """
    View function to add a new user to a biometric device.

    This function adds a new user to the specified biometric device and stores their
    information in the database.

    Args:
        request (HttpRequest): The HTTP request object.
        device_id (uuid): The ID of the biometric device.

    Returns:
        HttpResponse: A JavaScript script to reload the current page after adding the user.

    """
    device = BiometricDevices.objects.get(id=device_id)
    employee_add_form = (
        EmployeeBiometricAddForm()
        if device.machine_type == "zk"
        else CosecUserAddForm()
    )
    if request.method == "POST":
        device = BiometricDevices.objects.get(id=device_id)
        if device.machine_type == "zk":
            employee_add_form = EmployeeBiometricAddForm(request.POST)
            if employee_add_form.is_valid() and add_zk_users(
                request, device, employee_add_form
            ):
                return HorillaRedirect(request)
            return render(
                request,
                "biometric/add_biometric_user.html",
                context={"form": employee_add_form, "device_id": device_id},
            )
        try:
            if device.machine_type != "zk":
                cosec = cosec_client(device)
                basic = cosec.basic_config()
                if basic.get("app"):
                    employee_ids = request.POST.getlist("employee_ids")
                    cosec_users = BiometricEmployees.objects.filter(device_id=device_id)
                    existing_ref_user_ids = list(
                        cosec_users.values_list("ref_user_id", flat=True)
                    )
                    for obj_id in employee_ids:
                        employee = Employee.objects.get(id=obj_id)
                        employee_name = employee.get_full_name()
                        user_id = employee.badge_id
                        ref_user_id = 100
                        while ref_user_id in existing_ref_user_ids:
                            ref_user_id += 1
                        existing_ref_user_ids.append(ref_user_id)
                        user = cosec.set_cosec_user(
                            user_id=user_id,
                            ref_user_id=ref_user_id,
                            name=employee_name,
                            user_active=True,
                            validity_enable=True,
                            validity_date_dd=1,
                            validity_date_mm=1,
                            validity_date_yyyy=2035,
                        )
                        response = user.get("Response-Code")
                        if response and response == "0":
                            BiometricEmployees.objects.create(
                                ref_user_id=ref_user_id,
                                user_id=user_id,
                                employee_id=employee,
                                device_id=device,
                            )
        except Exception:
            logger.error("Could not add users to %s", device.name, exc_info=True)
        return HorillaRedirect(request)
    return render(
        request,
        "biometric/add_biometric_user.html",
        context={"form": employee_add_form, "device_id": device_id},
    )


def map_zk_user(request, device):
    """Map one user of a ZK device to the employee picked in the form."""
    user_id = request.POST.get("user_id") or request.GET.get("user_id")
    user = next((u for u in zk_device_users(device) if u[1] == user_id), None)
    if user is None:
        messages.error(request, _("User not found in the biometric device"))
        return HttpResponse("<script>window.location.reload();</script>")

    form = MapBioUsers(request.POST or None, initial={"user_id": user_id})
    form.fields["employee_id"].widget.attrs["class"] = "oh-select oh-select-2 w-100"
    if request.method == "POST" and form.is_valid():
        BiometricEmployees.objects.create(
            uid=user[0],
            user_id=user_id,
            employee_id=form.cleaned_data["employee_id"],
            device_id=device,
        )
        messages.success(
            request, _("Selected employee successfully mapped to the biometric user")
        )
        return HttpResponse("<script>window.location.reload();</script>")

    return render(
        request,
        "biometric/map_zk_user.html",
        {"form": form, "device_id": device.pk, "user_id": user_id, "name": user[2]},
    )


MAP_SHEET_HEADERS = ("User ID", "Name", "Badge ID")
MAP_SHEET_MAX_ROWS = 20000


def unlinked_zk_users(device):
    """The device's users that no employee is linked to yet, as (uid, user ID, name)."""
    taken = set(
        BiometricEmployees.objects.filter(device_id=device).values_list(
            "user_id", flat=True
        )
    )
    return [
        (uid, user_id, name)
        for uid, user_id, name, _fingers in zk_device_users(device)
        if user_id not in taken
    ]


def sheet_text(value):
    """A spreadsheet cell as plain text: a number typed into Excel (1001.0) reads as 1001."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


@login_required
@install_required
@permission_required("biometric.add_biometricemployees")
def map_users_template(request, device_id):
    """The Excel template for mapping: every user of the ZK device with no employee yet, Badge ID left empty."""
    from openpyxl import Workbook

    device = BiometricDevices.find(device_id)
    if device is None or device.machine_type != "zk":
        messages.error(request, _("Biometric device not found"))
        return redirect(biometric_devices_view)
    try:
        users = unlinked_zk_users(device)
    except Exception:
        logger.error("Could not read the users of %s", device.name, exc_info=True)
        messages.error(request, _("Could Not Read The Users From The Device"))
        return redirect(reverse("biometric-device-employees", args=[device.pk]))
    book = Workbook()
    sheet = book.active
    sheet.title = "Users"
    sheet.append(list(MAP_SHEET_HEADERS))
    for _uid, user_id, name in users:
        sheet.append([safe_cell(str(user_id)), safe_cell(name or ""), None])
    for row in sheet.iter_rows(min_row=1, min_col=1, max_col=3):
        for cell in (
            row[0],
            row[2],
        ):  # text, so an ID with a leading zero stays as typed
            cell.number_format = "@"
    for column, width in (("A", 16), ("B", 30), ("C", 16)):
        sheet.column_dimensions[column].width = width
    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = (
        'attachment; filename="unlinked_biometric_users.xlsx"'
    )
    book.save(response)
    return response


def read_map_sheet(upload):
    """
    The rows of an uploaded mapping sheet as (row number, user ID, badge ID). Raises UploadRefused for a file that
    is too large or cannot be read, and ValueError for a sheet of something else.
    """
    rows = worksheet_rows(open_workbook(upload).worksheets[0])
    header = [sheet_text(cell).lower() for cell in next(rows, ())]
    try:
        user_col, badge_col = header.index("user id"), header.index("badge id")
    except ValueError as error:
        raise ValueError(
            _("The Sheet Needs The Columns User ID And Badge ID")
        ) from error
    found = []
    for number, row in enumerate(rows, start=2):
        if number > MAP_SHEET_MAX_ROWS + 1:
            raise ValueError(_("The Sheet Has Too Many Rows"))
        cells = list(row) + [None] * (max(user_col, badge_col) + 1 - len(row))
        user_id, badge_id = sheet_text(cells[user_col]), sheet_text(cells[badge_col])
        if user_id:
            found.append((number, user_id, badge_id))
    return found


@transaction.atomic
def map_sheet_rows(device, found):
    """
    Link the users of a mapping sheet to the employees their Badge ID names.

    Returns:
        (how many were linked, [(row number, reason)] for the rows that were not, how many had no Badge ID).
    """
    from biometric.resolve import hold

    users = {user_id: uid for uid, user_id, _name, _fingers in zk_device_users(device)}
    written = {
        safe_cell(user_id): user_id for user_id in users
    }  # as the template has it
    hold([device])
    linked = BiometricEmployees.objects.filter(device_id=device)
    taken_users = set(linked.values_list("user_id", flat=True))
    busy = set(
        linked.values_list("employee_id_id", flat=True)
    )  # an employee has one user on a device
    badges = {}
    for employee in Employee.objects.filter(
        is_active=True, badge_id__in={badge for _n, _u, badge in found if badge}
    ):
        badges.setdefault(employee.badge_id, []).append(employee)
    fresh, refused, empty = [], [], 0
    for number, user_id, badge_id in found:
        user_id = written.get(user_id, user_id)
        if not badge_id:
            empty += 1
        elif user_id not in users:
            refused.append((number, _("User ID Not Found On This Device")))
        elif user_id in taken_users:
            refused.append((number, _("User ID Already Linked")))
        elif badge_id not in badges:
            refused.append((number, _("No Active Employee Has This Badge ID")))
        elif len(badges[badge_id]) > 1:
            refused.append((number, _("More Than One Employee Has This Badge ID")))
        elif badges[badge_id][0].pk in busy:
            refused.append((number, _("Employee Already Has A User On This Device")))
        else:
            employee = badges[badge_id][0]
            taken_users.add(user_id)
            busy.add(employee.pk)
            fresh.append(
                BiometricEmployees(
                    uid=users[user_id],
                    user_id=user_id,
                    employee_id=employee,
                    device_id=device,
                )
            )
    BiometricEmployees.objects.bulk_create(fresh)
    return len(fresh), refused, empty


@login_required
@install_required
@hx_request_required
@permission_required("biometric.add_biometricemployees")
def map_users_import(request, device_id):
    """Link device users to employees from an Excel sheet: the sheet gives a Badge ID for each User ID."""
    device = BiometricDevices.find(device_id)
    if device is None or device.machine_type != "zk":
        messages.error(request, _("Biometric device not found"))
        return HttpResponse("<script>window.location.reload();</script>")
    context = {
        "device_id": device.pk,
        "target": "#" + (request.headers.get("HX-Target") or "objectCreateModalTarget"),
    }
    if request.method == "POST":
        upload = request.FILES.get("file")
        if upload is None:
            context["error"] = _("Choose An Excel File To Import")
        else:
            try:
                linked, refused, empty = map_sheet_rows(device, read_map_sheet(upload))
                context.update(done=True, linked=linked, refused=refused, empty=empty)
            except (ValueError, UploadRefused, DeviceConnectionError) as error:
                context["error"] = str(error)
            except Exception:
                logger.error(
                    "Could not import the mapping sheet for %s",
                    device.name,
                    exc_info=True,
                )
                context["error"] = _("Could Not Read The Users From The Device")
    return render(request, "biometric/import_map_zk_users.html", context)


@login_required
@install_required
@hx_request_required
@permission_required("biometric.add_biometricemployees")
def map_users_resolve(request, device_id=None):
    """
    Link Users: a grid of employees against the ZK devices (one, or every active one) to link the users the
    devices hold. A POST with the chosen ``links`` and ``unlinks`` (employee, device, user_id) applies them.
    """
    from biometric import resolve

    if device_id is not None:
        found = BiometricDevices.find(device_id)
        devices = [found] if found is not None and found.machine_type == "zk" else []
    else:
        devices = list(
            BiometricDevices.objects.filter(machine_type="zk", is_active=True).order_by(
                "name"
            )
        )
    if not devices:
        messages.error(request, _("Biometric device not found"))
        return HttpResponse("<script>window.location.reload();</script>")
    if request.method == "POST":
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            return HttpResponseBadRequest()
        if not isinstance(body, dict):
            return HttpResponseBadRequest()
        linked, unlinked, left = resolve.save(
            devices,
            resolve.choices(body.get("links")),
            resolve.choices(body.get("unlinks")),
            may_unlink=lambda device: holds_permission_on(
                request.user, "biometric.delete_biometricemployees", device
            ),
        )
        return JsonResponse({"linked": linked, "unlinked": unlinked, "left_out": left})
    if not request.GET.get(
        "load"
    ):  # the page comes first with a progress bar, the devices are read by the next request
        target = "#" + (request.headers.get("HX-Target") or "objectCreateModalTarget")
        query = request.GET.copy()
        query["load"] = "1"
        return render(
            request,
            "biometric/resolve_map_zk_users_loading.html",
            {"load_url": f"{request.path}?{query.urlencode()}", "target": target},
        )
    payload = resolve.build(devices)
    payload["can_unlink"] = all(
        holds_permission_on(request.user, "biometric.delete_biometricemployees", device)
        for device in devices
    )
    context = {
        "payload": payload,
        "device_id": device_id,
        "target": "#" + (request.headers.get("HX-Target") or "objectCreateModalTarget"),
        "linked": request.GET.get("linked", ""),
        "unlinked": request.GET.get("unlinked", ""),
        "left_out": request.GET.get("left_out", ""),
    }
    return render(request, "biometric/resolve_map_zk_users.html", context)


@login_required
@install_required
@hx_request_required
@permission_required("biometric.add_biometricemployees")
@device_errors
def map_biometric_users(request, device_id):
    """
    Maps an horilla employee to a biometric user on a specified biometric device.
    """
    device = BiometricDevices.find(device_id)
    if device is None:
        raise Http404
    if device.machine_type == "zk":
        return map_zk_user(request, device)
    form = MapBioUsers(request.POST or None)
    template = "biometric_users/dahua/map_dahua_users.html"

    if device.machine_type == "etimeoffice":
        template = "biometric_users/etimeoffice/map_etimeoffice_users.html"
        form.fields["user_id"].label = _("Emp Code")

    if request.method == "POST" and form.is_valid():
        user_id = form.cleaned_data["user_id"]
        employee = form.cleaned_data["employee_id"]
        if device and employee:
            BiometricEmployees.objects.create(
                user_id=user_id, employee_id=employee, device_id=device
            )

            messages.success(
                request,
                _("Selected employee successfully mapped to the biometric user"),
            )
            form = MapBioUsers()

            if device.machine_type == "etimeoffice":
                form.fields["user_id"].label = _("Emp Code")

    return render(
        request,
        template,
        {"form": form, "device_id": device_id},
    )


@login_required
@install_required
@hx_request_required
@permission_required("biometric.add_biometricemployees")
@device_errors
def add_dahua_biometric_user(request, device_id):
    """
    Adds a new employee to a Dahua biometric device.

    This view handles the process of adding an employee as a user to a Dahua biometric device.
    """
    device = BiometricDevices.find(device_id)
    form = DahuaUserForm()
    if request.method == "POST":
        form = DahuaUserForm(request.POST)
        if form.is_valid():
            employee_id = form.cleaned_data["employee"]
            card_no = form.cleaned_data["card_no"]
            user_id = form.cleaned_data["user_id"]
            card_status = form.cleaned_data["card_status"]
            card_type = form.cleaned_data["card_type"]
            password = form.cleaned_data["password"]
            valid_date_end = form.cleaned_data["valid_date_end"]

            try:
                employee = Employee.objects.get(id=employee_id) if employee_id else None
            except Employee.DoesNotExist:
                messages.error(request, _("Employee not found."))
                return render(
                    request,
                    "biometric_users/dahua/add_dahua_user.html",
                    {"form": form, "device_id": device_id},
                )

            dahua = dahua_client(device)

            response = dahua.enroll_new_user(
                card_name=employee.get_full_name() if employee else "",
                card_no=card_no,
                user_id=user_id,
                card_status=card_status,
                card_type=card_type,
                password=password,
                valid_date_end=valid_date_end,
            )

            if response.get("status_code") == 200:
                BiometricEmployees.objects.create(
                    dahua_card_no=card_no,
                    user_id=user_id,
                    employee_id=employee,
                    device_id=device,
                )
                messages.success(
                    request,
                    _("{} added to biometric device successfully").format(
                        employee.get_full_name() if employee else ""
                    ),
                )
                form = DahuaUserForm()
            else:
                messages.error(request, _("Failed to add user to biometric device."))
    context = {"form": form, "device_id": device_id}
    return render(request, "biometric_users/dahua/add_dahua_user.html", context)


@login_required
@hx_request_required
@install_required
def find_employee_badge_id(request):
    """
    Retrieves the badge ID of an employee based on their employee ID.
    """
    employee_id = request.GET.get("employee")
    badge_id = ""
    if employee_id:
        employee = (
            Employee.objects.filter(id=employee_id).first()
            if employee_id.isdecimal()
            else None
        )
        # The form this fills in needs the permission; anybody may see their own badge ID.
        if employee is None or not (
            holds_permission_on(
                request.user, "biometric.add_biometricemployees", employee
            )
            or employee.employee_user_id == request.user
        ):
            return HttpResponse(status=404)
        badge_id = employee.badge_id or ""
    return HttpResponse(
        format_html(
            '<input type="text" name="user_id" maxlength="50" class="oh-input w-100"'
            ' placeholder="{}" required="" id="id_user_id" value="{}">',
            _("User ID"),
            badge_id,
        )
    )


def _device_mappings(request, device_id):
    """The user mappings of one device, or None when the device is not one the
    caller can reach (BiometricDevices is company scoped)."""
    try:
        device = BiometricDevices.objects.filter(id=device_id).first()
    except (ValueError, TypeError, ValidationError):
        device = None
    if device is None:
        return None
    return BiometricEmployees.objects.filter(device_id=device)


@login_required
@hx_request_required
@install_required
@permission_required("biometric.delete_biometricemployees")
def delete_dahua_user(request, obj_id=None):
    """
    Deletes a Dahua biometric user or multiple users from a device.
    """
    script = "<script>window.location.reload();</script>"
    try:
        if request.method == "POST" and obj_id:
            user = BiometricEmployees.objects.filter(id=obj_id).first()
            mappings = (
                _device_mappings(request, user.device_id_id)
                if user is not None and user.device_id_id
                else None
            )
            if mappings is None:
                return HttpResponse(status=404)
            user.delete()
            messages.success(
                request, _("{} successfully deleted!").format(user.employee_id)
            )
            script = "<script>reloadMessage();</script>"
        if request.method == "DELETE":
            user_ids = request.GET.getlist("ids")
            device_id = request.GET.get("device_id")
            mappings = _device_mappings(request, device_id)
            if mappings is None:
                return HttpResponse(status=404)
            # device_id is request-controlled and interpolated into
            # hand-built HTML, where autoescaping does not apply.
            script = format_html(
                '<span hx-get="/biometric/biometric-device-employees/{}/" '
                'hx-target="#dahuUsersList" hx-select="#dahuUsersList" '
                'hx-trigger="load delay:200ms" hx-swap="outerHTML" '
                'hx-on-htmx-before-request="reloadMessage();"></span>',
                device_id,
            )
            if user_ids:
                users = mappings.filter(user_id__in=user_ids)
                if users:
                    count = users.count()
                    users.delete()
                    messages.success(
                        request, _("{} users successfully deleted!").format(count)
                    ),
                else:
                    messages.warning(
                        request,
                        _("No rows are selected for deleting users from device."),
                    )
    except Exception as e:
        messages.error(request, _("An error occurred: {}").format(str(e)))
    return HttpResponse(script)


@login_required
@install_required
@hx_request_required
@permission_required("biometric.delete_biometricemployees")
def delete_etimeoffice_user(request, obj_id=None):
    """
    Deletes a user or multiple users from the eTimeOffice biometric system.
    """
    script = "<script>window.location.href = '/';</script>"
    if request.method == "POST":
        user = BiometricEmployees.objects.filter(id=obj_id).first()
        if (
            user is None
            or not user.device_id_id
            or _device_mappings(request, user.device_id_id) is None
        ):
            return HttpResponse(status=404)
        device_id = user.device_id.id
        user.delete()
        messages.success(
            request, _("{} successfully deleted!").format(user.employee_id)
        )
        script = "<script>reloadMessage();</script>"
    if request.method == "DELETE":
        user_ids = request.GET.getlist("ids")
        device_id = request.GET.get("device_id")
        mappings = _device_mappings(request, device_id)
        if mappings is None:
            return HttpResponse(status=404)
        if device_id:
            # device_id is request-controlled and interpolated into
            # hand-built HTML, where autoescaping does not apply.
            script = format_html(
                '<span hx-get="/biometric/biometric-device-employees/{}/" '
                'hx-target="#eTimeOfficeUsersList" hx-select="#eTimeOfficeUsersList" '
                'hx-trigger="load delay:200ms" hx-swap="outerHTML" '
                'hx-on-htmx-before-request="reloadMessage();"></span>',
                device_id,
            )
        if user_ids:
            users = mappings.filter(user_id__in=user_ids)
            if users:
                count = users.count()
                users.delete()
                messages.success(
                    request, _("{} users successfully deleted!").format(count)
                ),
            else:
                messages.warning(
                    request,
                    _("No rows are selected for deleting users from device."),
                )

    return HttpResponse(script)


@login_required
@install_required
@permission_required("biometric.view_biometricdevices")
def biometric_devices_live(request):
    """The health of the live capture workers, for the popover on the device cards; a worker found gone is started again."""
    ensure_workers()
    ensure_scheduler()
    devices = BiometricDevices.objects.filter(is_active=True).filter(
        Q(is_live=True) | Q(is_scheduler=True)
    )
    return JsonResponse(
        {
            "devices": {
                str(d.pk): (worker_info(d) if d.is_live else schedule_info(d))
                for d in devices
            }
        }
    )


@login_required
@require_http_methods(["POST"])
@install_required
@hx_request_required
@permission_required("biometric.change_biometricdevices")
@device_errors
def biometric_device_live(request):
    """
    Activate or deactivate live capture mode for a biometric device based on the request parameters.

    :param request: The Django request object.
    :return: A JsonResponse containing a script to be executed on the client side.
    """
    is_live = request.POST.get("is_live")
    device_id = request.GET.get("deviceId")
    device = BiometricDevices.objects.get(id=device_id)
    is_live = is_live == "on"
    if is_live:
        try:
            if device.machine_type == "zk":
                conn = zk_client(device).connect()
                try:
                    conn.test_voice(index=14)
                finally:
                    conn.disconnect()
            elif device.machine_type == "cosec":
                if not cosec_client(device, timeout=10).basic_config().get("app"):
                    raise TimeoutError("the device did not answer as expected")
            if device.machine_type in ("zk", "cosec"):
                device.is_live = True
                device.is_scheduler = False
                device.save()
                # a worker process of its own, started with no setup
                ensure_worker(device.pk)

            script = """<script>
                    Swal.fire({
                      text: "The live capture mode has been activated successfully.",
                      icon: "success",
                      showConfirmButton: false,
                      timer: 1500,
                      timerProgressBar: true, // Show a progress bar as the timer counts down
                      didOpen: () => { window.closeBiometricModals && closeBiometricModals(); },
                  didClose: () => { window.refreshBiometricDevices ? refreshBiometricDevices() : location.reload(); },
                    });
                    </script>
                """
        except (OSError, zk_exception.ZKError) as error:
            device.is_live = False
            device.save()
            logger.error("Live capture could not start: %s", error)
            script = """
           <script>
                Swal.fire({
                  title : "Connection unsuccessful",
                  text: "Please double-check the accuracy of the provided IP Address and Port Number for correctness",
                  icon: "warning",
                  showConfirmButton: false,
                  timer: 3000,
                  timerProgressBar: true,
                  didOpen: () => { window.closeBiometricModals && closeBiometricModals(); },
                  didClose: () => { window.refreshBiometricDevices ? refreshBiometricDevices() : location.reload(); },
                });
            </script>
            """
    else:
        device.is_live = False
        device.save()  # the worker lets go of it within a few seconds

        script = """
           <script>
                Swal.fire({
                  text: "The live capture mode has been deactivated successfully.",
                  icon: "warning",
                  showConfirmButton: false,
                  timer: 3000,
                  timerProgressBar: true,
                  didOpen: () => { window.closeBiometricModals && closeBiometricModals(); },
                  didClose: () => { window.refreshBiometricDevices ? refreshBiometricDevices() : location.reload(); },
                });
            </script>
            """
    return HttpResponse(script)


def zk_punch_code(direction, punch):
    """What a punch of a ZKTeco device is: the direction of the device decides, else its own code; None for an unknown code."""
    if direction in ("in", "out"):
        return PunchLog.IN if direction == "in" else PunchLog.OUT
    if punch in {0, 3, 4}:
        return PunchLog.IN
    if punch in {1, 2, 5}:
        return PunchLog.OUT
    return None


def read_zk_punches(device_or_devices, start_date=None, employee_ids=None):
    """
    Read the punches of one or more ZKTeco devices, without writing anything.

    Handles scenarios where the same user_id may exist across multiple devices for the same employee.

    :param device_or_devices: A single BiometricDevice instance or a queryset/list of them.
    :param start_date: when given, every punch from this date on is read, whatever was fetched before.
    :param employee_ids: when given, only the punches of these employees are kept.
    :return: dict with ``entries`` (employee id, aware time, punch code, device, place), ``markers`` (device id ->
        last punch time, to store once the punches are kept), ``read_ids`` (the devices that answered), ``count``
        (punches the devices gave back), ``employees`` (everyone enrolled on them) and ``errors``.
    """
    if hasattr(device_or_devices, "__iter__") and not isinstance(
        device_or_devices, dict
    ):
        devices = list(device_or_devices)
    else:
        devices = [device_or_devices]

    errors = []
    read_ids = []
    markers = {}
    combined_attendances = []

    bio_id_map = {
        (bio.device_id_id, bio.user_id): bio
        for bio in BiometricEmployees.objects.filter(device_id__in=devices)
    }

    for device in devices:
        conn = None
        try:
            conn = zk_client(device).connect()
            conn.enable_device()
            attendances = conn.get_attendance()
            read_ids.append(device.pk)
            if not attendances:
                continue

            since = None if start_date else read_until(device)
            filtered = []
            for attendance in attendances:
                attendance.when = django_timezone.make_aware(attendance.timestamp)
                if start_date and attendance.timestamp.date() < start_date:
                    continue
                if since is not None and attendance.when <= since:
                    continue
                # somebody who gives a start date decides how old a punch may be
                if is_possible(
                    device,
                    attendance.user_id,
                    attendance.when,
                    since,
                    any_age=bool(start_date),
                ):
                    filtered.append(attendance)

            # the "last fetched" markers move once the punches are kept
            if filtered and not start_date:
                newest = max(entry.timestamp for entry in filtered)
                markers[device.pk] = (newest.date(), newest.time())
            for attendance in filtered:
                attendance.device = device  # Attach device info
                combined_attendances.append(attendance)

        except zk_exception.ZKErrorResponse as e:
            errors.append(f"[{device.name}] ZKError: {str(e)}")
        except Exception as e:
            logger.error(f"[{device.name}] General Error", exc_info=True)
            errors.append(f"[{device.name}] Error: {str(e)}")
        finally:
            if conn:
                conn.disconnect()

    # Sort all filtered attendances by time
    combined_attendances.sort(key=lambda a: a.timestamp)

    entries = []
    for attendance in combined_attendances:
        device = attendance.device
        bio_id = bio_id_map.get((device.id, attendance.user_id))
        if bio_id is None:
            report_unknown_user(device, attendance.user_id, attendance.when)
            continue
        if employee_ids is not None and bio_id.employee_id_id not in employee_ids:
            continue
        code = zk_punch_code(device.device_direction, attendance.punch)
        if code is None:
            report_unknown_code(
                device, attendance.user_id, attendance.when, attendance.punch
            )
            continue
        entries.append(
            (
                bio_id.employee_id_id,
                attendance.when,
                code,
                device,
                place_of(device),
            )
        )
    return {
        "entries": entries,
        "markers": markers,
        "read_ids": read_ids,
        "count": len(combined_attendances),
        "employees": {
            bio.employee_id_id
            for bio in bio_id_map.values()
            if employee_ids is None or bio.employee_id_id in employee_ids
        },
        "errors": errors,
    }


def apply_zk_punches(read):
    """
    Keep what ``read_zk_punches`` read: move the "last fetched" markers, write every punch once in bulk, pair the
    employees that received new ones, and drop the attendance a day keeps after its punches moved to another day.

    :return: (punches the devices gave back, error text or None, new punches kept, the punch counts of the pairing)
    """
    errors = list(read["errors"])
    for device_id, (day, moment) in read["markers"].items():
        BiometricDevices.objects.filter(pk=device_id).update(
            last_fetch_date=day, last_fetch_time=moment
        )
    BiometricDevices.mark_fetched(read["read_ids"])
    try:
        written = PunchLog.record_batch(read["entries"])
    except Exception:
        logger.error("Could not keep the device punches", exc_info=True)
        errors.append("Could not keep the device punches")
        written = []
    counts = None
    if written:
        earliest = {}
        for punch in written:
            earliest[punch.employee_id_id] = min(
                punch.punch_time, earliest.get(punch.employee_id_id, punch.punch_time)
            )
        counts = pair_batch(earliest)
    try:  # everyone enrolled on these devices, new punches or not: an attendance left on a day its punches moved from goes now
        drop_orphan_attendance(read["employees"])
    except Exception:
        logger.error("Could not check for stale attendance", exc_info=True)
    return read["count"], "; ".join(errors) if errors else None, len(written), counts


def zk_biometric_attendance_logs(device_or_devices, start_date=None, employee_ids=None):
    """
    Retrieve and keep the attendance logs of one or more ZKTeco biometric devices, at once.

    The fetch pages read first and keep only after the summary is confirmed; the scheduler calls this directly.

    :return: Tuple (number_of_attendance_processed, error_message or None)
    """
    read = read_zk_punches(device_or_devices, start_date, employee_ids)
    count, error, _new, _counts = apply_zk_punches(read)
    return count, error


def scheduled_device(device_id, machine_type):
    """The device if it is still scheduled and still of this type, or None."""
    device = BiometricDevices.find(device_id)
    if device and device.is_scheduler and device.machine_type == machine_type:
        return device
    return None


def zk_biometric_attendance_scheduler(device_id):
    """
    Scheduler function used for attendance logs
    """
    device = scheduled_device(device_id, "zk")
    if device:
        zk_biometric_attendance_logs(device)


def employee_with_badge(device, badge_id):
    """
    The employee an Anviz punch belongs to: of the company of the device. A badge
    id that several employees have names nobody.
    """
    employees = Employee.objects.filter(badge_id=badge_id)
    if device.company_id_id:
        employees = employees.filter(
            employee_work_info__company_id=device.company_id_id
        )
    found = list(employees[:2])
    return found[0] if len(found) == 1 else None


@keeps_device_punches
def anviz_biometric_attendance_logs(device):
    """
    Retrieves attendance records from an Anviz biometric device
    and processes them based on device direction configuration.
    """

    current_utc_time = datetime.utcnow()

    anviz_device = anviz_client(device)

    since = read_until(device, zone=timezone.utc)
    begin_time = (
        since.replace(tzinfo=None)
        if since
        else current_utc_time.replace(hour=0, minute=0, second=0, microsecond=0)
    )

    # The saved token, or a new one when there is none or it expired.
    anviz_device.token = device.api_token or None
    anviz_device.expires = device.api_expires
    token, expires = anviz_device.get_token()
    if not token:
        raise DeviceConnectionError(_("API credentials might be incorrect."))
    if token != device.api_token:
        device.api_token, device.api_expires = token, expires
        device.save(update_fields=["api_token", "api_expires"])

    attendance_records = anviz_device.get_attendance_records(
        begin_time=begin_time,
        token=token,
    )

    # Update last fetch time immediately
    device.last_fetch_date = current_utc_time.date()
    device.last_fetch_time = current_utc_time.time()
    device.save(update_fields=["last_fetch_date", "last_fetch_time"])

    processed_count = 0

    for attendance in attendance_records.get("list", []):
        badge_id = attendance["employee"]["workno"]
        punch_code = attendance["checktype"]

        date_time_utc = datetime.strptime(
            attendance["checktime"], "%Y-%m-%dT%H:%M:%S%z"
        )
        date_time_obj = date_time_utc.astimezone(django_timezone.get_current_timezone())

        if not is_possible(device, badge_id, date_time_obj, since):
            continue

        employee = employee_with_badge(device, badge_id)
        if not employee:
            report_unknown_user(device, badge_id, date_time_obj)
            continue

        if device.device_direction == "in":
            check_in = True
        elif device.device_direction == "out":
            check_in = False
        elif device.device_direction == "alternate":
            check_in = not is_checked_in(employee, date_time_obj)
        else:
            # The device says it: 0 and 128 are a check in
            check_in = punch_code in {0, 128}

        if save_punch(device, employee, date_time_obj, check_in):
            processed_count += 1

    return processed_count


def anviz_biometric_attendance_scheduler(device_id):
    """
    Schedules the attendance log retrieval for an Anviz biometric device.
    """
    device = scheduled_device(device_id, "anviz")
    if device:
        anviz_biometric_attendance_logs(device)
        BiometricDevices.mark_fetched([device])


def cosec_biometric_attendance_logs(device):
    """
    Retrieves and processes attendance logs from a COSEC biometric device.
    """
    return fetch_cosec_events(device, cosec_client(device, timeout=10))


@keeps_device_punches
def fetch_cosec_events(device, cosec):
    """Save the new events of a COSEC device; None when it gave no list."""
    device_args = COSECAttendanceArguments.objects.filter(device_id=device).first()
    last_fetch_roll_ovr_count = (
        int(device_args.last_fetch_roll_ovr_count) if device_args else 0
    )
    last_fetch_seq_number = int(device_args.last_fetch_seq_number) if device_args else 1

    attendances = cosec.get_attendance_events(
        last_fetch_roll_ovr_count, last_fetch_seq_number + 1
    )
    if not isinstance(attendances, list):
        return None

    since = newest = read_until(device)
    for attendance in attendances:
        ref_user_id = attendance["detail-1"]
        when = django_timezone.make_aware(
            datetime.strptime(
                f"{attendance['date']} {attendance['time']}", "%d/%m/%Y %H:%M:%S"
            )
        )
        if not is_possible(device, ref_user_id, when, since):
            continue
        newest = max(newest or when, when)
        # The number counts from 100 on each device, so it says who somebody is
        # only together with the device.
        mapping = BiometricEmployees.objects.filter(
            ref_user_id=ref_user_id, device_id=device
        ).first()
        if mapping is None:
            report_unknown_user(device, ref_user_id, when)
            continue
        punch_code = attendance["detail-2"]
        record = f"{attendance.get('roll-over-count')}-{attendance.get('seq-No')}"
        if punch_code in ["1", "3", "5", "7", "9", "0"]:
            save_punch(device, mapping.employee_id, when, True, record)
        elif punch_code in ["2", "4", "6", "8", "10"]:
            save_punch(device, mapping.employee_id, when, False, record)

    if attendances:
        last_attendance = attendances[-1]
        COSECAttendanceArguments.objects.update_or_create(
            device_id=device,
            defaults={
                "last_fetch_roll_ovr_count": last_attendance["roll-over-count"],
                "last_fetch_seq_number": last_attendance["seq-No"],
            },
        )
        if newest != since:
            set_read_until(device, newest)
    return len(attendances)


def cosec_biometric_attendance_scheduler(device_id):
    """
    Retrieve and process attendance events from a COSEC biometric device.

    This function fetches attendance events from the specified COSEC biometric device
    and processes them to record clock-in and clock-out events for employees.

    Args:
        device_id (uuid): The ID of the COSEC biometric device.
    """
    device = scheduled_device(device_id, "cosec")
    if device:
        cosec_biometric_attendance_logs(device)
        BiometricDevices.mark_fetched([device])


@keeps_device_punches
def dahua_biometric_attendance_logs(device):
    """
    Retrieves logs from a Dahua biometric device and marks attendance in Horilla.

    This function fetches biometric logs from the specified device, processes the attendance records,
    and updates the attendance system in Horilla. If an employee has an active clock-in record,
    it marks their clock-out; otherwise, it registers a new clock-in entry.

    Args:
        device_id (int): The unique identifier of the biometric device.

    Returns:
        None
    """
    since = newest = read_until(device)
    begin_time = (
        django_timezone.make_naive(since) + timedelta(seconds=1)
        if since
        else datetime.combine(datetime.today(), datetime.min.time())
    )

    dahua = dahua_client(device)
    logs = dahua.get_control_card_rec(start_time=begin_time)

    if logs.get("status_code") == 200:
        for log in logs.get("records", []):
            user_id = log.get("user_id")
            if not user_id or not log.get("create_time"):
                continue

            when = log["create_time"].astimezone(django_timezone.get_default_timezone())
            if not is_possible(device, user_id, when, since):
                continue
            newest = max(newest or when, when)
            mapping = BiometricEmployees.objects.filter(
                user_id=user_id, device_id=device
            ).first()
            if not mapping:
                report_unknown_user(device, user_id, when)
                continue
            save_punch(
                device,
                mapping.employee_id,
                when,
                check_in=not is_checked_in(mapping.employee_id, when),
                record_id=log.get("rec_no") or "",
            )

        if newest != since:
            set_read_until(device, newest)
        return len(logs.get("records", []))
    else:
        return "error"


def dahua_biometric_attendance_scheduler(device_id):
    """
    Schedules the attendance log retrieval for a Dahua biometric device.
    """
    device = scheduled_device(device_id, "dahua")
    if device:
        dahua_biometric_attendance_logs(device)
        BiometricDevices.mark_fetched([device])


@keeps_device_punches
def etimeoffice_biometric_attendance_logs(device):
    """
    Retrieves and processes attendance logs from an eTimeOffice biometric device.
    """
    now = datetime.now()
    etimeoffice = etimeoffice_client(device)

    since = newest = read_until(device)
    from_date = (
        f"{django_timezone.make_naive(since) + timedelta(minutes=1):%d/%m/%Y_%H:%M}"
        if since
        else f"{now:%d/%m/%Y}_00:00"
    )
    to_date = f"{now:%d/%m/%Y_%H:%M}"

    logs = etimeoffice.download_punch_data(from_date=from_date, to_date=to_date)
    if logs.get("Msg") != "Success":
        return "error"

    punch_data = logs.get("PunchData", [])
    if not punch_data:
        return 0

    employee_map = {
        emp.user_id: emp for emp in BiometricEmployees.objects.filter(device_id=device)
    }

    # Oldest first, because the punch before decides whether one is a check in or out.
    dated = [log for log in punch_data if isinstance(log.get("PunchDate"), datetime)]
    for log in sorted(dated, key=lambda log: log["PunchDate"]):
        user_id = log.get("Empcode")
        if not user_id:
            continue
        when = log["PunchDate"].astimezone(django_timezone.get_default_timezone())
        if not is_possible(device, user_id, when, since):
            continue
        newest = max(newest or when, when)
        if user_id not in employee_map:
            report_unknown_user(device, user_id, when)
            continue
        employee = employee_map[user_id].employee_id
        save_punch(device, employee, when, check_in=not is_checked_in(employee, when))

    if newest != since:
        set_read_until(device, newest)

    return len(punch_data)


def etimeoffice_biometric_attendance_scheduler(device_id):
    """
    Schedules the attendance log retrieval for an eTimeOffice biometric device.
    """
    device = scheduled_device(device_id, "etimeoffice")
    if device:
        etimeoffice_biometric_attendance_logs(device)
        BiometricDevices.mark_fetched([device])


# What each device type is fetched with when it is due. The fetches themselves run in the process of
# ``biometric.fetch_scheduler`` (started when a device is scheduled); this job is the same thing for an installation that
# runs ``run_scheduler`` as well, and the claim made in the database before a device is fetched keeps it once per interval.
_BIOMETRIC_SCHEDULERS = {
    "anviz": anviz_biometric_attendance_scheduler,
    "zk": zk_biometric_attendance_scheduler,
    "dahua": dahua_biometric_attendance_scheduler,
    "cosec": cosec_biometric_attendance_scheduler,
    "etimeoffice": etimeoffice_biometric_attendance_scheduler,
}


def poll_biometric_devices():
    """Fetch each scheduled device whose interval has passed."""
    run_due()


register_job(
    poll_biometric_devices,
    "interval",
    job_id="biometric.poll_devices",
    minutes=1,
)
