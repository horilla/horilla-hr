"""
GPS coordinate validation, reverse geocoding, and per-company GPS tracking settings
for employee check-in and check-out.
"""

import logging
import math
import sys
import threading

from django.core.cache import cache
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from geopy.geocoders import Nominatim

logger = logging.getLogger(__name__)

GEO_ERROR_MESSAGES = {
    "insecure": gettext_lazy(
        "Location access requires a secure (HTTPS) connection. Please enable HTTPS and try again."
    ),
    "denied": gettext_lazy(
        "Location permission was denied. Please allow browser/device location access to continue."
    ),
    "unavailable": gettext_lazy(
        "Your device could not determine its GPS location. Please enable GPS/location services and try again."
    ),
    "timeout": gettext_lazy(
        "Timed out while reading your GPS location. Please try again."
    ),
}


def parse_and_validate_coordinates(latitude, longitude):
    """
    Parse and validate latitude/longitude values.
    Returns (None, None) if both are blank/None.
    Raises ValueError if only one is provided, non-numeric, NaN/Inf, or out of bounds.
    """
    lat_empty = latitude is None or str(latitude).strip() == ""
    lon_empty = longitude is None or str(longitude).strip() == ""
    if lat_empty and lon_empty:
        return None, None
    if lat_empty or lon_empty:
        raise ValueError(_("Both latitude and longitude are required together."))

    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError) as exc:
        raise ValueError(_("Latitude and longitude must be valid numbers.")) from exc

    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ValueError(_("Latitude and longitude must be finite numbers."))
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(_("Latitude must be between -90 and 90."))
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(_("Longitude must be between -180 and 180."))

    return lat, lon


def _geo_cache_key(latitude, longitude):
    return f"horilla:revgeo:{round(float(latitude), 4)}:{round(float(longitude), 4)}"


def reverse_geocode_coordinates(latitude, longitude, timeout=3):
    """
    Resolve (latitude, longitude) into a human-readable address via Nominatim,
    caching results for 24h so repeat punches from the same spot are instant.
    Returns None if the lookup fails or times out so punches are never blocked.
    """
    key = _geo_cache_key(latitude, longitude)
    cached = cache.get(key)
    if cached:
        return cached
    try:
        geolocator = Nominatim(user_agent="horilla_hr_attendance")
        location = geolocator.reverse(
            (latitude, longitude), exactly_one=True, timeout=timeout
        )
        if location and getattr(location, "address", None):
            address = str(location.address)
            cache.set(key, address, 86400)
            return address
    except Exception as exc:
        # Where somebody was does not belong in a log, and the text of the error
        # can hold the address that was asked for with the coordinates in it.
        logger.debug("Reverse geocoding failed: %s", type(exc).__name__)
    return None


def schedule_reverse_geocode(
    *,
    activity_id=None,
    attendance_id=None,
    kind="check_in",
    latitude=None,
    longitude=None,
):
    """
    Populate ``<kind>_address`` on AttendanceActivity / Attendance asynchronously
    in production so Check-In/Check-Out responds immediately without waiting on
    external Nominatim HTTP latency. Runs synchronously under ``manage.py test``.
    """
    if latitude is None or longitude is None:
        return

    def _run():
        address = reverse_geocode_coordinates(latitude, longitude)
        if not address:
            return
        from attendance.models import Attendance, AttendanceActivity

        field = f"{kind}_address"
        if activity_id:
            AttendanceActivity.objects.filter(
                pk=activity_id, **{f"{field}__isnull": True}
            ).update(**{field: address})
        if attendance_id:
            Attendance.objects.filter(
                pk=attendance_id, **{f"{field}__isnull": True}
            ).update(**{field: address})

    if "test" in sys.argv:
        _run()
    else:
        threading.Thread(target=_run, daemon=True).start()


def schedule_punch_geocode(*, punch_id, employee_id, latitude, longitude):
    """
    Name the place of a punch kept in the Punch Log: the punch, and the activity and attendance paired from it,
    get the address once it is known, without the punch waiting for the lookup (run inline under ``manage.py test``).
    """
    if latitude is None or longitude is None:
        return

    def _run():
        address = reverse_geocode_coordinates(latitude, longitude)
        if not address:
            return
        from attendance.models import Attendance, AttendanceActivity, PunchLog

        PunchLog.objects.filter(pk=punch_id, address__isnull=True).update(
            address=address
        )
        for kind in ("check_in", "check_out"):
            where = {
                "employee_id": employee_id,
                f"{kind}_latitude": latitude,
                f"{kind}_longitude": longitude,
                f"{kind}_address__isnull": True,
            }
            AttendanceActivity._base_manager.filter(**where).update(
                **{f"{kind}_address": address}
            )
            Attendance._base_manager.filter(**where).update(
                **{f"{kind}_address": address}
            )

    if "test" in sys.argv:
        _run()
    else:
        threading.Thread(target=_run, daemon=True).start()


def get_gps_settings(company):
    """
    Return (enable_gps_tracking, require_gps_location) for ``company``,
    falling back to the global setting (company_id=None) or (False, False).
    """
    from attendance.models import AttendanceGeneralSetting

    setting = None
    if company is not None:
        setting = (
            AttendanceGeneralSetting.objects.entire().filter(company_id=company).first()
        )
    if setting is None:
        setting = (
            AttendanceGeneralSetting.objects.entire().filter(company_id=None).first()
        )
    if setting is None:
        return False, False
    return bool(setting.enable_gps_tracking), bool(setting.require_gps_location)


def extract_location_from_data(data, company=None, resolve_address=True):
    """
    Extract and validate GPS coordinates from request data and derive the address
    server-side (from cache or Nominatim when ``resolve_address`` is True).
    Client-supplied addresses are ignored to prevent spoofing and HTML injection.
    Returns a dict with latitude, longitude, address, timestamp, or None when no
    coordinates are present.
    Raises ValueError when coordinates are provided but invalid.
    """
    enable_gps, _require_gps = get_gps_settings(company)
    if not enable_gps:
        return None

    lat, lon = parse_and_validate_coordinates(
        data.get("latitude"), data.get("longitude")
    )
    if lat is None or lon is None:
        return None

    address = cache.get(_geo_cache_key(lat, lon)) or ""
    if not address and resolve_address:
        address = reverse_geocode_coordinates(lat, lon) or ""

    return {
        "latitude": lat,
        "longitude": lon,
        "address": address or None,
        "timestamp": timezone.now(),
    }


def gps_denial_message(request, company, action_label="Check-In"):
    """
    Return an error message if GPS location is required for ``company`` and missing/invalid,
    otherwise return None.
    """
    enable_gps, require_gps = get_gps_settings(company)
    if not (enable_gps and require_gps):
        return None

    data = getattr(request, "data", None)
    if data is None:
        data = request.POST

    try:
        lat, lon = parse_and_validate_coordinates(
            data.get("latitude"), data.get("longitude")
        )
    except ValueError as exc:
        return str(exc)

    if lat is not None and lon is not None:
        return None

    geo_error = str(data.get("geo_error") or "").strip()
    if geo_error in GEO_ERROR_MESSAGES:
        return f"{action_label}: {GEO_ERROR_MESSAGES[geo_error]}"
    return _(
        "%(action)s requires your GPS location. Please enable location access and try again."
    ) % {"action": action_label}
