"""
Rows as they exist in a deployment that has used geofencing and the IP allow-list before multiple
locations and assignments: the shapes every later change has to keep working.

Rows are inserted without ``save()`` -- legacy rows were never checked by today's model code, and
``GeoFencing.save()`` asks an online geocoder. ``snapshot()`` reads the raw tables, so a migration
or a read-only check can be shown to leave every existing row byte-for-byte the same.
"""

from django.db import connection

from base.models import AttendanceAllowedIP
from geofencing.models import GeoFencing

OFFICE = (12.97, 77.59)  # the fence centre every fixture uses
INSIDE = ("12.97", "77.59")
OUTSIDE = ("40.0", "-74.0")


def fence(
    company=None, *, start=True, radius=100, latitude=OFFICE[0], longitude=OFFICE[1]
):
    """A fence row, written the way an old install would have it."""
    return GeoFencing.objects.bulk_create(
        [
            GeoFencing(
                company_id=company,
                start=start,
                radius_in_meters=radius,
                latitude=latitude,
                longitude=longitude,
            )
        ]
    )[0]


_UNSET = object()


def ip_rule(company=None, *, enabled=True, allowed=("203.0.113.0/24",), raw=_UNSET):
    """
    An allow-list row. ``raw`` replaces ``additional_data`` outright, for the odd shapes old rows
    can hold (empty, no ``allowed_ips`` key, a null column: pass ``raw=None``).
    """
    data = {"allowed_ips": list(allowed)} if raw is _UNSET else raw
    return AttendanceAllowedIP.objects.bulk_create(
        [
            AttendanceAllowedIP(
                company_id=company, is_enabled=enabled, additional_data=data
            )
        ]
    )[0]


def snapshot():
    """Every column of every existing geofence and IP-rule row, in a stable order."""
    rows = {}
    with connection.cursor() as cursor:
        for table in ("geofencing_geofencing", "base_attendanceallowedip"):
            cursor.execute(f"SELECT * FROM {table} ORDER BY id")
            columns = [c[0] for c in cursor.description]
            rows[table] = [dict(zip(columns, row)) for row in cursor.fetchall()]
    return rows
