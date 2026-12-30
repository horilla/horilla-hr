"""
GPS Location Tracking settings page (5th option under Settings -> Attendance
alongside Geofencing, IP Restriction, Face Detection, and Punch Treatments).
"""

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _

from attendance.models import AttendanceGeneralSetting
from base.models import Company
from horilla.decorators import company_setting, login_required, permission_required


def _selected_company(request):
    selected = request.session.get("selected_company")
    if selected and selected != "all":
        return Company.objects.filter(id=selected).first()
    return None


def _get_or_create_company_setting(company):
    """
    Return the AttendanceGeneralSetting for ``company``, creating one by copying
    the global row's values when present so toggles don't reset unrelated flags.
    """
    setting = (
        AttendanceGeneralSetting.objects.entire().filter(company_id=company).first()
    )
    if setting is not None:
        return setting
    defaults = {}
    if company is not None:
        global_setting = (
            AttendanceGeneralSetting.objects.entire().filter(company_id=None).first()
        )
        if global_setting is not None:
            defaults = {
                "time_runner": global_setting.time_runner,
                "enable_check_in": global_setting.enable_check_in,
                "enable_gps_tracking": global_setting.enable_gps_tracking,
                "require_gps_location": global_setting.require_gps_location,
            }
    return AttendanceGeneralSetting.objects.create(company_id=company, **defaults)


@login_required
@permission_required("attendance.view_attendancegeneralsetting")
def gps_location_settings_view(request):
    """Render the GPS Location Tracking settings page for the selected company."""
    company = _selected_company(request)
    setting = (
        AttendanceGeneralSetting.objects.entire().filter(company_id=company).first()
    )
    if setting is None and company is not None:
        setting = (
            AttendanceGeneralSetting.objects.entire().filter(company_id=None).first()
        )
    return render(
        request,
        "attendance/settings/gps_location_settings.html",
        {
            "setting": setting,
            "company": company,
            "enable_gps_tracking": setting.enable_gps_tracking if setting else False,
            "require_gps_location": setting.require_gps_location if setting else False,
        },
    )


@login_required
@permission_required("attendance.change_attendancegeneralsetting")
@company_setting
def gps_location_settings_save(request):
    """Save GPS Location Tracking toggles for the selected company (or global)."""
    if request.method != "POST":
        return redirect("gps-location-settings")

    company = _selected_company(request)
    setting = _get_or_create_company_setting(company)
    if "enable_gps_tracking" in request.POST or "gps_form_submit" in request.POST:
        setting.enable_gps_tracking = request.POST.get("enable_gps_tracking") == "on"
    if "require_gps_location" in request.POST or "gps_form_submit" in request.POST:
        setting.require_gps_location = request.POST.get("require_gps_location") == "on"
    if not setting.enable_gps_tracking:
        setting.require_gps_location = False
    setting.save(update_fields=["enable_gps_tracking", "require_gps_location"])
    messages.success(request, _("GPS Location Tracking settings updated."))
    if request.headers.get("HX-Request"):
        return HttpResponse("<script>window.location.reload()</script>")
    return redirect("gps-location-settings")


@login_required
@permission_required("attendance.change_attendancegeneralsetting")
@company_setting
def gps_location_toggle(request):
    """Toggle enable_gps_tracking from the Attendance Rules page."""
    if request.method != "POST":
        return HttpResponse(status=405)
    company = _selected_company(request)
    setting = _get_or_create_company_setting(company)
    setting.enable_gps_tracking = not setting.enable_gps_tracking
    if not setting.enable_gps_tracking:
        setting.require_gps_location = False
    setting.save(update_fields=["enable_gps_tracking", "require_gps_location"])
    messages.success(
        request,
        (
            _("GPS Location Tracking enabled.")
            if setting.enable_gps_tracking
            else _("GPS Location Tracking disabled.")
        ),
    )
    return HttpResponse("<script>window.location.reload()</script>")
