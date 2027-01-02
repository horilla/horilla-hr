"""
models.py

This module is used to register models for recruitment app

"""

import contextlib
import datetime as dt
import hashlib
import json
from datetime import date, datetime, timedelta

import pandas as pd
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import F, Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, format_html
from django.utils.translation import gettext_lazy as _

from attendance.methods.utils import (
    MONTH_MAPPING,
    attendance_date_validate,
    current_year,
    format_time,
    get_diff_dict,
    month_date_range,
    strtime_seconds,
    validate_hh_mm_ss_format,
    validate_time_format,
    validate_time_in_minutes,
)
from base.horilla_company_manager import (
    AttachmentManager,
    CompanyRowsManager,
    HorillaCompanyManager,
)
from base.models import Company, EmployeeShift, EmployeeShiftDay, Roster, WorkType
from employee.models import Employee

# Create your models here.
from horilla.methods import get_horilla_model_class
from horilla.models import HorillaModel, upload_path
from horilla.own_request import decide
from horilla_audit.models import HorillaAuditInfo, HorillaAuditLog
from horilla_views.cbv_methods import render_template

# to skip the migration issue with the old migrations
_validate_time_in_minutes = validate_time_in_minutes


# Create your models here.


class AttendanceActivity(HorillaModel):
    """
    AttendanceActivity model
    """

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="employee_attendance_activities",
        verbose_name=_("Employee"),
    )
    attendance_date = models.DateField(
        null=True,
        validators=[attendance_date_validate],
        verbose_name=_("Attendance Date"),
    )
    shift_day = models.ForeignKey(
        EmployeeShiftDay,
        null=True,
        on_delete=models.DO_NOTHING,
        verbose_name=_("Shift Day"),
    )
    in_datetime = models.DateTimeField(null=True)
    clock_in_date = models.DateField(null=True, verbose_name=_("In Date"))
    clock_in = models.TimeField(verbose_name=_("Check In"))
    clock_out_date = models.DateField(null=True, verbose_name=_("Out Date"))
    out_datetime = models.DateTimeField(null=True)
    clock_out = models.TimeField(null=True, verbose_name=_("Check Out"))
    check_in_latitude = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(-90.0), MaxValueValidator(90.0)],
        verbose_name=_("Check-In Latitude"),
    )
    check_in_longitude = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(-180.0), MaxValueValidator(180.0)],
        verbose_name=_("Check-In Longitude"),
    )
    check_in_address = models.TextField(
        null=True, blank=True, verbose_name=_("Check-In Address")
    )
    check_in_location_timestamp = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Check-In Location Captured At")
    )
    check_out_latitude = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(-90.0), MaxValueValidator(90.0)],
        verbose_name=_("Check-Out Latitude"),
    )
    check_out_longitude = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(-180.0), MaxValueValidator(180.0)],
        verbose_name=_("Check-Out Longitude"),
    )
    check_out_address = models.TextField(
        null=True, blank=True, verbose_name=_("Check-Out Address")
    )
    check_out_location_timestamp = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Check-Out Location Captured At")
    )
    objects = HorillaCompanyManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )
    history = HorillaAuditLog(
        related_name="history_set",
        bases=[
            HorillaAuditInfo,
        ],
    )

    class Meta:
        """
        Meta class to add some additional options
        """

        ordering = ["-attendance_date", "employee_id__employee_first_name", "clock_in"]

    @property
    def check_in_shown(self):
        """The check in, or None for a stray check out whose row only holds the punch time."""
        stray = self.punch_logs.filter(
            punch_code=PunchLog.OUT, pair_status__in=["conflict", "unpaired"]
        ).exists()
        return None if stray else self.clock_in

    @property
    def pairing(self):
        """Paired, Open or Conflict from the punches Compute Activity linked here; Not Computed when there are none."""
        statuses = set(self.punch_logs.values_list("pair_status", flat=True))
        if not statuses:
            key, label = "", _("Not Computed")
        elif "conflict" in statuses:
            key, label = "conflict", _("Conflict")
        elif "unpaired" in statuses:
            key, label = "unpaired", _("No Pair")
        elif (
            "open" in statuses
        ):  # not clock_out: duration() fills that in on an open row
            key, label = "open", _("Open")
        else:
            key, label = "paired", _("Paired")
        colours = {
            "paired": "#067647",
            "open": "#1d63b8",
            "conflict": "#b42318",
            "unpaired": "#b54708",
            "": "#667085",
        }
        return format_html(
            '<span style="color:{};font-weight:600">{}</span>', colours[key], label
        )

    def get_status(self):
        """
        Display status
        """

        DAY = [
            ("monday", _("Monday")),
            ("tuesday", _("Tuesday")),
            ("wednesday", _("Wednesday")),
            ("thursday", _("Thursday")),
            ("friday", _("Friday")),
            ("saturday", _("Saturday")),
            ("sunday", _("Sunday")),
        ]
        return dict(DAY).get(self.shift_day.day)

    def row_actions(self):
        """Resolve (when a punch here needs it) and Delete buttons for the activity list row."""
        from horilla.horilla_middlewares import _thread_locals

        user = getattr(getattr(_thread_locals, "request", None), "user", None)
        can = user.has_perm if user else (lambda perm: False)
        punch = None
        if can("attendance.change_punchlog"):
            punch = (
                self.punch_logs.filter(pair_status__in=["conflict", "unpaired"])
                .order_by("punch_time", "id")
                .first()
            )
        return render_template(
            path="cbv/attendance_activity/activity_row_actions.html",
            context={
                "instance": self,
                "resolve_punch": punch,
                "can_resolve": can("attendance.change_punchlog"),
                "can_delete": can("attendance.delete_attendanceactivity"),
            },
        )

    def get_delete_attendance(self):
        """
        for delete button
        """

        return render_template(
            path="cbv/attendance_activity/delete_action.html",
            context={"instance": self},
        )

    def attendance_detail_subtitle(self):
        """
        Return subtitle containing both department and job position information.
        """
        return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

    def attendance_detail_view(self):
        """
        for detail view of page
        """
        url = reverse("attendance-activity-single-view", kwargs={"pk": self.pk})
        return url

    def diff_cell(self):
        if self.clock_out == None:
            return 'style="background-color: rgba(255, 166, 0, 0.158);"'

    def detail_view_delete_attendance(self):
        """
        for delete button
        """

        return render_template(
            path="cbv/attendance_activity/detail_delete_action.html",
            context={"instance": self},
        )

    def duration_format_time(self, seconds):
        """
        This method is used to format seconds to H:M:S and return it
        args:
            seconds : seconds
        """
        hour = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        seconds = int((seconds % 3600) % 60)
        return f"{hour:02d}:{minutes:02d}:{seconds:02d}"

    def duration(self):
        """
        Duration calc b/w in-out method
        """

        if not self.clock_out or not self.clock_out_date:
            self.clock_out_date = datetime.today().date()
            self.clock_out = datetime.now().time()

        clock_in_datetime = datetime.combine(self.clock_in_date, self.clock_in)
        clock_out_datetime = datetime.combine(self.clock_out_date, self.clock_out)

        time_difference = clock_out_datetime - clock_in_datetime

        return time_difference.total_seconds()

    def duration_format(self):
        """
        Function to return the duration time in hh:mm:ss
        """
        total_seconds = self.duration()
        formatted_duration = self.duration_format_time(total_seconds)

        return formatted_duration

    def check_in_google_maps_url(self):
        """Return Google Maps URL for check-in coordinates, or None."""
        if self.check_in_latitude is not None and self.check_in_longitude is not None:
            return f"https://www.google.com/maps?q={self.check_in_latitude},{self.check_in_longitude}"
        return None

    def check_out_google_maps_url(self):
        """Return Google Maps URL for check-out coordinates, or None."""
        if self.check_out_latitude is not None and self.check_out_longitude is not None:
            return f"https://www.google.com/maps?q={self.check_out_latitude},{self.check_out_longitude}"
        return None

    def check_in_address_col(self):
        """Return concise check-in address or coordinates for table rows."""
        if self.check_in_address:
            return escape(self.check_in_address)
        if self.check_in_latitude is not None and self.check_in_longitude is not None:
            return f"{self.check_in_latitude:.5f}, {self.check_in_longitude:.5f}"
        return "—"

    def check_out_address_col(self):
        """Return concise check-out address or coordinates for table rows."""
        if self.check_out_address:
            return escape(self.check_out_address)
        if self.check_out_latitude is not None and self.check_out_longitude is not None:
            return f"{self.check_out_latitude:.5f}, {self.check_out_longitude:.5f}"
        return "—"

    def gps_tracking_enabled(self):
        """Whether the employee's company tracks GPS, which is when the location is shown."""
        from attendance.methods.location import get_gps_settings

        employee = self.employee_id
        return bool(employee and get_gps_settings(employee.get_company())[0])

    def locations_col(self):
        """Render both check-in and check-out GPS locations side-by-side in one row; nothing when GPS tracking is off."""
        if not self.gps_tracking_enabled():
            return ""
        return render_template(
            path="cbv/attendances/locations_pair_col.html",
            context={
                "check_in_title": _("Check-In Location"),
                "check_in_latitude": self.check_in_latitude,
                "check_in_longitude": self.check_in_longitude,
                "check_in_address": self.check_in_address,
                "check_in_timestamp": self.check_in_location_timestamp,
                "check_in_maps_url": self.check_in_google_maps_url(),
                "check_out_title": _("Check-Out Location"),
                "check_out_latitude": self.check_out_latitude,
                "check_out_longitude": self.check_out_longitude,
                "check_out_address": self.check_out_address,
                "check_out_timestamp": self.check_out_location_timestamp,
                "check_out_maps_url": self.check_out_google_maps_url(),
            },
        )

    def check_in_location_col(self):
        """Render check-in GPS location details for detail views."""
        return render_template(
            path="cbv/attendances/location_col.html",
            context={
                "kind": "check_in",
                "title": _("Check-In Location"),
                "latitude": self.check_in_latitude,
                "longitude": self.check_in_longitude,
                "address": self.check_in_address,
                "timestamp": self.check_in_location_timestamp,
                "maps_url": self.check_in_google_maps_url(),
            },
        )

    def check_out_location_col(self):
        """Render check-out GPS location details for detail views."""
        return render_template(
            path="cbv/attendances/location_col.html",
            context={
                "kind": "check_out",
                "title": _("Check-Out Location"),
                "latitude": self.check_out_latitude,
                "longitude": self.check_out_longitude,
                "address": self.check_out_address,
                "timestamp": self.check_out_location_timestamp,
                "maps_url": self.check_out_google_maps_url(),
            },
        )

    def __str__(self):
        return f"{self.employee_id} - {self.attendance_date} - {self.clock_in} - {self.clock_out}"


class LivePunchManager(HorillaCompanyManager):
    """Punch logs that have not been archived: what every list, pairing run and report works on."""

    def get_queryset(self):
        return super().get_queryset().filter(archived_at__isnull=True)


class PunchLog(HorillaModel):
    """
    One row per punch, whatever recorded it: the browser, the mobile API, a biometric device,
    an import or the automatic check out. A punch removed by hand is archived, not deleted, so the
    next fetch from the device does not bring it back.
    """

    IN, OUT = 0, 1
    PAIRED, OPEN, CONFLICT, UNPAIRED = "paired", "open", "conflict", "unpaired"
    PAIR_STATUSES = [
        (PAIRED, _("Paired")),
        (OPEN, _("Open")),
        (CONFLICT, _("Conflict")),
        (UNPAIRED, _("No Pair")),
    ]
    PUNCH_CODES = [(IN, _("Check In")), (OUT, _("Check Out"))]
    SOURCES = [
        ("web", _("Web")),
        ("api", _("Mobile API")),
        ("biometric", _("Biometric")),
        ("import", _("Import")),
        ("auto", _("Automatic Check Out")),
    ]

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="punch_logs",
        verbose_name=_("Employee"),
    )
    punch_time = models.DateTimeField(db_index=True, verbose_name=_("Timestamp"))
    punch_code = models.PositiveSmallIntegerField(
        choices=PUNCH_CODES, verbose_name=_("Punch Code")
    )
    source = models.CharField(
        max_length=20, choices=SOURCES, default="web", verbose_name=_("Source")
    )
    location = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name=_("Location"),
        help_text=_(
            "The geofence, or the biometric device's location or name, the punch came from."
        ),
    )
    latitude = models.FloatField(null=True, blank=True, verbose_name=_("Latitude"))
    longitude = models.FloatField(null=True, blank=True, verbose_name=_("Longitude"))
    address = models.TextField(
        null=True,
        blank=True,
        verbose_name=_("Address"),
        help_text=_("The address of the GPS fix, when GPS tracking is on."),
    )
    activity = models.ForeignKey(
        AttendanceActivity,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="punch_logs",
        verbose_name=_("Activity"),
        help_text=_("The attendance activity Compute Activity paired this punch into."),
    )
    pair_status = models.CharField(
        max_length=10,
        blank=True,
        default="",
        choices=PAIR_STATUSES,
        verbose_name=_("Pairing"),
        help_text=_("Set by Compute Activity; empty until it has run."),
    )
    device = models.ForeignKey(
        "biometric.BiometricDevices",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="punch_logs",
        verbose_name=_("Device"),
        help_text=_("The biometric device the punch was read from."),
    )
    assigned_day = models.DateField(
        null=True,
        blank=True,
        verbose_name=_("Assigned Day"),
        help_text=_(
            "The attendance day chosen by hand for this punch; it overrides the shift window."
        ),
    )
    device_record = models.CharField(
        max_length=64,
        blank=True,
        default="",
        editable=False,
        db_index=True,
        verbose_name=_("Device Record"),
        help_text=_(
            "The id the device gave this record, for devices that number their records; a record is kept once per id."
        ),
    )
    archived_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        editable=False,
        verbose_name=_("Archived At"),
        help_text=_(
            "Set when the punch was removed by hand; it is kept so a device fetch does not add it again."
        ),
    )
    archived_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        related_name="+",
        verbose_name=_("Archived By"),
    )
    objects = LivePunchManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )
    with_archived = HorillaCompanyManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )

    class Meta:
        """
        Meta class to add some additional options
        """

        ordering = ["-punch_time", "-id"]
        indexes = [models.Index(fields=["employee_id", "punch_time"])]

    def __str__(self):
        return f"{self.employee_id} {self.get_punch_code_display()} {self.punch_time:%Y-%m-%d %H:%M:%S}"

    @property
    def is_archived(self):
        return self.archived_at is not None

    def archive(self, user=None):
        """Take the punch out of pairing and every list, keeping the row so a device fetch skips it."""
        self.archived_at, self.archived_by = timezone.now(), (
            user if getattr(user, "pk", None) else None
        )
        self.activity, self.pair_status, self.assigned_day = None, "", None
        self.save(
            update_fields=[
                "archived_at",
                "archived_by",
                "activity",
                "pair_status",
                "assigned_day",
            ]
        )

    def restore(self):
        """Bring an archived punch back; the next pairing run places it again."""
        self.archived_at = self.archived_by = None
        self.save(update_fields=["archived_at", "archived_by"])

    def archive_original(self, user=None):
        """Keep a copy of this punch as it was read from the device, archived, before it is edited."""
        return type(self).with_archived.create(
            employee_id=self.employee_id,
            punch_time=self.punch_time,
            punch_code=self.punch_code,
            source=self.source,
            location=self.location,
            latitude=self.latitude,
            longitude=self.longitude,
            device=self.device,
            archived_at=timezone.now(),
            archived_by=user if getattr(user, "pk", None) else None,
        )

    @classmethod
    def archive_many(cls, queryset, user=None):
        """Archive many live punches at once; returns how many."""
        return queryset.update(
            archived_at=timezone.now(),
            archived_by=user if getattr(user, "pk", None) else None,
            activity=None,
            pair_status="",
            assigned_day=None,
        )

    @staticmethod
    def fixed_codes(device_ids):
        """The code a device with a fixed direction always gives (In is 0, Out is 1), read fresh from the database."""
        from biometric.models import BiometricDevices

        found = BiometricDevices.objects.entire().filter(
            pk__in=set(device_ids), device_direction__in=["in", "out"]
        )
        way_code = {"in": 0, "out": 1}
        return {
            pk: way_code[way] for pk, way in found.values_list("pk", "device_direction")
        }

    @classmethod
    def record(
        cls, employee, punch_time, punch_code, source="web", place=None, device=None
    ):
        """
        Write one punch. A naive time is read in the current time zone.

        Parameters:
            employee: the Employee who punched.
            punch_time: when the punch happened.
            punch_code: PunchLog.IN (0) or PunchLog.OUT (1).
            source: one of the SOURCES keys.
            place: where it came from, a dict with any of "location", "latitude" and "longitude".
            device: the BiometricDevices a biometric punch was read from.

        Returns:
            the new PunchLog.
        """
        if timezone.is_naive(punch_time):
            punch_time = timezone.make_aware(punch_time)
        place = place or {}
        if device is not None:  # a device with a fixed direction is taken as it is
            punch_code = cls.fixed_codes([device.pk]).get(device.pk, punch_code)
        if source == "biometric":
            # a device is read again on every fetch: the same punch is kept once
            same = cls.with_archived.filter(  # one archived by hand is not added again
                employee_id=employee,
                punch_time=punch_time,
                punch_code=punch_code,
                source=source,
            ).first()
            if same:
                if device and not same.device_id:
                    same.device = device
                    same.save(update_fields=["device"])
                return same
        return cls.objects.create(
            employee_id=employee,
            punch_time=punch_time,
            punch_code=punch_code,
            source=source,
            location=(place.get("location") or "")[:255],
            latitude=place.get("latitude"),
            longitude=place.get("longitude"),
            address=place.get("address") or None,
            device=device,
        )

    BOUNCE_SECONDS = (
        60  # a device taps the same direction again within this: one punch, not two
    )

    @classmethod
    def record_batch(cls, entries, source="biometric"):
        """
        Write many device punches at once, with a fixed number of queries.

        A punch already held (same employee, time, direction and source) is skipped, and so is a repeat of the
        direction just before it within ``BOUNCE_SECONDS``: a second tap of the same finger, not a new punch.

        Parameters:
            entries: (employee id, aware time, punch code, device or None, place dict or None[, device record id]) tuples.
            source: one of the SOURCES keys.

        Returns:
            the PunchLog rows written, in time order per employee.
        """
        from bisect import bisect_right, insort

        if not entries:
            return []
        fixed = cls.fixed_codes({e[3].pk for e in entries if e[3] is not None})
        if (
            fixed
        ):  # a device with a fixed direction is taken as it is, whatever code the caller worked out
            entries = [
                (
                    e[0],
                    e[1],
                    fixed.get(e[3].pk, e[2]) if e[3] is not None else e[2],
                    *e[3:],
                )
                for e in entries
            ]
        entries = sorted(entries, key=lambda e: (e[0], e[1]))
        # a device that numbers its records gives each one an id: a record already kept under that id is never kept again
        ids = {
            (e[3].pk, e[5]) for e in entries if len(e) > 5 and e[5] and e[3] is not None
        }
        known = set()
        if ids:
            known = set(
                cls.with_archived.filter(
                    device_id__in={d for d, _ in ids},
                    device_record__in={r for _, r in ids},
                ).values_list("device_id", "device_record")
            )
        bounce = timedelta(seconds=cls.BOUNCE_SECONDS)
        employees = {e[0] for e in entries}
        low, high = min(e[1] for e in entries) - bounce, max(e[1] for e in entries)
        timeline, held = {}, set()
        for employee, moment, code, kind, gone in (
            cls.with_archived.filter(
                employee_id__in=employees, punch_time__gte=low, punch_time__lte=high
            )
            .order_by()
            .values_list(
                "employee_id", "punch_time", "punch_code", "source", "archived_at"
            )
        ):
            if (
                gone is None
            ):  # an archived punch is not a tap to bounce against, but it is still held
                timeline.setdefault(employee, []).append((moment, code))
            if kind == source:
                held.add((employee, moment, code))
        for rows in timeline.values():
            rows.sort()
        fresh = []
        for entry in entries:
            employee, moment, code, device, place = entry[:5]
            record = entry[5] if len(entry) > 5 else ""
            if record and device is not None and (device.pk, record) in known:
                continue
            if (employee, moment, code) in held:
                continue
            rows = timeline.setdefault(employee, [])
            at = bisect_right(rows, (moment, 99))
            if at and rows[at - 1][1] == code and moment - rows[at - 1][0] <= bounce:
                continue
            insort(rows, (moment, code))
            held.add((employee, moment, code))
            if record and device is not None:
                known.add((device.pk, record))
            place = place or {}
            fresh.append(
                cls(
                    employee_id_id=employee,
                    punch_time=moment,
                    punch_code=code,
                    source=source,
                    location=(place.get("location") or "")[:255],
                    latitude=place.get("latitude"),
                    longitude=place.get("longitude"),
                    device=device,
                    device_record=record or "",
                )
            )
        return cls.objects.bulk_create(fresh, batch_size=1000)

    @classmethod
    def repeated(cls, employee, punch_code, seconds=5):
        """Whether the same punch was just made, so a double click is recorded once."""
        since = timezone.now() - timedelta(seconds=seconds)
        return cls.objects.filter(
            employee_id=employee, punch_code=punch_code, punch_time__gte=since
        ).exists()

    @classmethod
    def is_open(cls, employee, now=None):
        """
        Whether the next punch is a check out: the latest punch is a check in whose shift window is still running.
        Once the window is over (the middle of the gap to the next shift) the check in was left open, and the next
        punch is a check in again.
        """
        from attendance.methods.legacy_punches import adopt_legacy_activities

        try:  # a check in made before punches were kept is brought across, so it can be checked out
            adopt_legacy_activities([employee])
        except Exception:  # the button must still draw
            import logging

            logging.getLogger(__name__).exception(
                "Could not bring the earlier activity of employee_id=%s across",
                getattr(employee, "pk", None),
            )
        last = (
            cls.objects.filter(employee_id=employee).order_by("punch_time", "id").last()
        )
        if last is None or last.punch_code != cls.IN:
            return False
        from django.core.cache import cache

        from attendance.methods.shift_window import group_end, local_naive

        key = f"punch-window-end:{employee.pk}:{last.pk}:{int(last.punch_time.timestamp())}"
        try:
            end = cache.get(key)
            if end is None:
                end = group_end(employee, last.punch_time)
                cache.set(key, end, 600)
            return local_naive(now or timezone.now()) < end
        except Exception:  # the button must still draw: assume the window is running
            return True

    def resolve_action(self):
        """The Resolve button of a punch that has no pair; empty for the others."""
        return render_template(
            path="cbv/attendance_activity/punch_resolve_action.html",
            context={"instance": self},
        )

    @property
    def pairing(self):
        """A coloured label of the pairing result, or "Not Computed" before Compute Activity has run."""
        colours = {
            "paired": "#067647",
            "open": "#1d63b8",
            "conflict": "#b42318",
            "unpaired": "#b54708",
        }
        label = (
            self.get_pair_status_display() if self.pair_status else _("Not Computed")
        )
        colour = colours.get(self.pair_status, "#667085")
        return format_html(
            '<span style="color:{};font-weight:600">{}</span>', colour, label
        )

    @property
    def geotag(self):
        """The coordinates the punch was made from, "12.971600, 77.594600", or empty when none were sent."""
        if self.latitude is None or self.longitude is None:
            return ""
        return f"{self.latitude:.6f}, {self.longitude:.6f}"


class PunchFixRequest(HorillaModel):
    """
    An employee's request to correct their punches, drawn in the timeline editor: the edits wait here, as changes,
    until a manager or admin approves them, and only then are applied to the punches.
    """

    REQUESTED, APPROVED, REJECTED, CANCELLED = (
        "requested",
        "approved",
        "rejected",
        "cancelled",
    )
    STATUSES = [
        (REQUESTED, _("Requested")),
        (APPROVED, _("Approved")),
        (REJECTED, _("Rejected")),
        (CANCELLED, _("Cancelled")),
    ]

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="punch_fix_requests",
        verbose_name=_("Employee"),
    )
    day = models.DateField(db_index=True, verbose_name=_("Date"))
    reason = models.TextField(verbose_name=_("Reason"))
    changes = models.JSONField(default=list, verbose_name=_("Changes"))
    status = models.CharField(
        max_length=12,
        choices=STATUSES,
        default=REQUESTED,
        db_index=True,
        verbose_name=_("Status"),
    )
    reviewed_by = models.ForeignKey(
        Employee,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("Reviewed By"),
    )
    reviewed_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Reviewed On")
    )
    review_note = models.TextField(
        blank=True, default="", verbose_name=_("Review Note")
    )

    objects = HorillaCompanyManager("employee_id__employee_work_info__company_id")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("Punch Fix Request")
        verbose_name_plural = _("Punch Fix Requests")

    def __str__(self):
        return f"{self.employee_id} {self.day}"

    @property
    def version(self):
        """Stands for the changes asked for, so that an answer is for the ones the reviewer saw."""
        text = json.dumps(self.changes, sort_keys=True, default=str)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    @property
    def change_count(self):
        return len(self.changes or [])

    def change_summary(self):
        """How many of each kind of change, for the list."""
        names = {
            "add": _("Added"),
            "update": _("Changed"),
            "delete": _("Removed"),
            "assign": _("Moved"),
        }
        counts = {}
        for change in self.changes or []:
            counts[change.get("op")] = counts.get(change.get("op"), 0) + 1
        return ", ".join(f"{n} {names.get(op, op)}" for op, n in counts.items()) or "-"

    def status_badge(self):
        colours = {
            "requested": "#f79009",
            "approved": "#12b76a",
            "rejected": "#f04438",
            "cancelled": "#98a2b3",
        }
        return format_html(
            '<span style="color:{0};font-weight:600">{1}</span>',
            colours.get(self.status, "#98a2b3"),
            self.get_status_display(),
        )

    def review_url(self):
        return reverse("punch-fix-review", args=[self.pk])

    def reviewer_name(self):
        return str(self.reviewed_by) if self.reviewed_by_id else "-"

    def fix_actions(self):
        """Approve and Reject buttons for a request the viewer may answer; empty otherwise."""
        from attendance.views.punch_fix import can_review
        from horilla.horilla_middlewares import _thread_locals

        user = getattr(getattr(_thread_locals, "request", None), "user", None)
        waiting = self.status == self.REQUESTED
        can = bool(user) and waiting and can_review(user, self.employee_id)
        why = ""  # why the buttons are off; a conflict only stops Approve, a request can still be rejected
        if not waiting:
            why = _("Already Answered")
        elif not can:
            why = _("Only A Manager Or Admin Can Answer")
        clash = (
            _("The Punches Conflict, Open The Request To Resolve Them")
            if not why and self.figures()["conflicts"]
            else ""
        )
        return render_template(
            path="cbv/attendance_activity/punch_fix_actions.html",
            context={"instance": self, "why": why, "clash": clash},
        )

    def figures(self):
        """What the day adds up to with the requested changes (the punches as they are once approved)."""
        if not hasattr(self, "_figures"):
            from attendance.methods.punch_fix_summary import summarize

            ops = None if self.status == self.APPROVED else self.changes
            self._figures = summarize(self.employee_id, self.day, ops)
        return self._figures

    def first_in(self):
        value = self.figures()["first_in"]
        return value.strftime("%H:%M:%S") if value else "-"

    def last_out(self):
        value = self.figures()["last_out"]
        return value.strftime("%H:%M:%S") if value else "-"

    def worked_time(self):
        from attendance.methods.punch_fix_summary import hms

        return hms(self.figures()["worked"])

    def break_time(self):
        from attendance.methods.punch_fix_summary import hms

        return hms(self.figures()["away"])

    def pending_time(self):
        from attendance.methods.punch_fix_summary import hms

        return hms(self.figures()["pending"])

    def shift_name(self):
        f = self.figures()
        return (
            f"{f['shift']} {f['start']:%H:%M}-{f['end']:%H:%M}" if f["start"] else "-"
        )

    def minimum_hour(self):
        return self.figures()["minimum"] or "-"

    def day_status(self):
        f = self.figures()
        if f["conflicts"]:
            return format_html(
                '<span style="color:#f04438;font-weight:600">{}</span>', _("Conflict")
            )
        return _("Open") if f["open"] else (_("Complete") if f["pairs"] else "-")


class PunchChange(HorillaModel):
    """
    One edit made by hand to a punch: added in the editor, retimed or flipped, or removed. The editor lists them for
    the day, with who did it (``created_by``) and when (``created_at``), and a fix request that was approved links here.
    """

    ADDED, CHANGED, REMOVED = "added", "changed", "removed"
    KINDS = [(ADDED, _("Added")), (CHANGED, _("Changed")), (REMOVED, _("Removed"))]
    VIAS = [
        ("editor", _("Editor")),
        ("request", _("Approved Request")),
        ("bulk", _("Bulk Resolve")),
    ]

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="punch_changes",
        verbose_name=_("Employee"),
    )
    punch = models.ForeignKey(
        PunchLog,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="changes",
        verbose_name=_("Punch"),
    )
    kind = models.CharField(
        max_length=10, choices=KINDS, db_index=True, verbose_name=_("Change")
    )
    code = models.PositiveSmallIntegerField(
        choices=PunchLog.PUNCH_CODES, verbose_name=_("Punch Code")
    )
    time = models.DateTimeField(db_index=True, verbose_name=_("Punch Time"))
    old_code = models.PositiveSmallIntegerField(
        null=True, blank=True, choices=PunchLog.PUNCH_CODES, verbose_name=_("Was Code")
    )
    old_time = models.DateTimeField(null=True, blank=True, verbose_name=_("Was Time"))
    via = models.CharField(
        max_length=10, choices=VIAS, default="editor", verbose_name=_("Made Through")
    )
    request = models.ForeignKey(
        "attendance.PunchFixRequest",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="punch_changes",
        verbose_name=_("Request"),
    )
    batch = models.CharField(
        max_length=40, blank=True, default="", db_index=True, verbose_name=_("Bulk Run")
    )

    objects = HorillaCompanyManager("employee_id__employee_work_info__company_id")

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = _("Punch Change")
        verbose_name_plural = _("Punch Changes")

    def __str__(self):
        return f"{self.employee_id} {self.kind} {self.time}"

    @classmethod
    def note(
        cls,
        employee,
        kind,
        punch=None,
        code=None,
        time=None,
        was=None,
        via="editor",
        request=None,
        batch="",
    ):
        """Write the entry for one edit; ``was`` is the (code, time) a changed punch had. Never stops the edit itself."""
        try:
            return cls.objects.create(
                employee_id=employee,
                punch=punch,
                kind=kind,
                code=punch.punch_code if code is None else code,
                time=punch.punch_time if time is None else time,
                old_code=was[0] if was else None,
                old_time=was[1] if was else None,
                via=via,
                request=request,
                batch=batch,
            )
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "Could not write the punch change for employee_id=%s",
                getattr(employee, "pk", employee),
            )
            return None


class PunchBulkRun(HorillaModel):
    """
    One run of Bulk Resolve: the options chosen and, per day, the status the summary had before, so the run can be undone.
    Its punch edits are the ``PunchChange`` rows that carry its ``token``.
    """

    token = models.CharField(max_length=32, unique=True, verbose_name=_("Token"))
    options = models.JSONField(default=dict, blank=True, verbose_name=_("Options"))
    rows = models.JSONField(default=list, blank=True, verbose_name=_("Days"))
    skipped = models.JSONField(
        default=list, blank=True, verbose_name=_("Left As They Were")
    )
    state = models.CharField(
        max_length=10, default="done", verbose_name=_("State")
    )  # running, done or failed
    total = models.PositiveIntegerField(default=0, verbose_name=_("Days To Do"))
    processed = models.PositiveIntegerField(default=0, verbose_name=_("Days Done"))
    undone = models.BooleanField(default=False, verbose_name=_("Undone"))

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("Bulk Resolve Run")
        verbose_name_plural = _("Bulk Resolve Runs")

    def __str__(self):
        return f"{self.token} ({len(self.rows)})"


class BatchAttendance(HorillaModel):
    """
    Batch attendance model
    """

    title = models.CharField(max_length=150, verbose_name=_("Title"))

    def __str__(self):
        return f"{self.title}-{self.id}"


class Attendance(HorillaModel):
    """
    Attendance model
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    status = [
        ("create_request", _("Create Request")),
        ("update_request", _("Update Request")),
        ("created_request", _("Created Request")),
    ]

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        null=True,
        related_name="employee_attendances",
        verbose_name=_("Employee"),
    )
    attendance_date = models.DateField(
        null=False,
        validators=[attendance_date_validate],
        verbose_name=_("Attendance date"),
    )
    shift_id = models.ForeignKey(
        EmployeeShift, on_delete=models.SET_NULL, null=True, verbose_name=_("Shift")
    )
    work_type_id = models.ForeignKey(
        WorkType,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,  # 796
        verbose_name=_("Work Type"),
    )
    attendance_day = models.ForeignKey(
        EmployeeShiftDay,
        on_delete=models.DO_NOTHING,
        null=True,
        verbose_name=_("Attendance day"),
    )
    attendance_clock_in_date = models.DateField(
        null=True, verbose_name=_("Check-In Date")
    )
    attendance_clock_in = models.TimeField(
        null=True, verbose_name=_("Check-In"), help_text=_("First Check-In Time")
    )
    attendance_clock_out_date = models.DateField(
        null=True, verbose_name=_("Check-Out Date")
    )
    attendance_clock_out = models.TimeField(
        null=True, verbose_name=_("Check-Out"), help_text=_("Last Check-Out Time")
    )
    check_in_latitude = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(-90.0), MaxValueValidator(90.0)],
        verbose_name=_("Check-In Latitude"),
    )
    check_in_longitude = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(-180.0), MaxValueValidator(180.0)],
        verbose_name=_("Check-In Longitude"),
    )
    check_in_address = models.TextField(
        null=True, blank=True, verbose_name=_("Check-In Address")
    )
    check_in_location_timestamp = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Check-In Location Captured At")
    )
    check_out_latitude = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(-90.0), MaxValueValidator(90.0)],
        verbose_name=_("Check-Out Latitude"),
    )
    check_out_longitude = models.FloatField(
        null=True,
        blank=True,
        validators=[MinValueValidator(-180.0), MaxValueValidator(180.0)],
        verbose_name=_("Check-Out Longitude"),
    )
    check_out_address = models.TextField(
        null=True, blank=True, verbose_name=_("Check-Out Address")
    )
    check_out_location_timestamp = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Check-Out Location Captured At")
    )
    attendance_worked_hour = models.CharField(
        null=True,
        default="00:00",
        max_length=10,
        validators=[validate_time_format],
        verbose_name=_("Worked Hours"),
    )
    minimum_hour = models.CharField(
        max_length=10,
        default="00:00",
        validators=[validate_time_format],
        verbose_name=_("Minimum hour"),
    )
    batch_attendance_id = models.ForeignKey(
        BatchAttendance,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        verbose_name=_("Batch Attendance"),
    )
    attendance_overtime = models.CharField(
        default="00:00",
        validators=[validate_time_format],
        max_length=10,
        verbose_name=_("Overtime"),
    )
    attendance_overtime_approve = models.BooleanField(
        default=False, verbose_name=_("Overtime Approve")
    )
    attendance_validated = models.BooleanField(
        default=False, verbose_name=_("Attendance Validate")
    )
    punch_locked = models.BooleanField(
        default=False,
        editable=False,
        verbose_name=_("Punches Locked"),
        help_text=_(
            "Set once the attendance is validated or approved: pairing leaves it alone, and corrections go through a request."
        ),
    )
    at_work_second = models.IntegerField(null=True, blank=True)
    overtime_second = models.IntegerField(
        null=True, blank=True, verbose_name=_("Overtime In Second")
    )
    approved_overtime_second = models.IntegerField(default=0)
    is_validate_request = models.BooleanField(
        default=False, verbose_name=_("Validate request")
    )
    is_bulk_request = models.BooleanField(default=False, editable=False)
    is_validate_request_approved = models.BooleanField(
        default=False, verbose_name=_("Validate request approved")
    )
    request_description = models.TextField(
        null=True, verbose_name=_("Request Description")
    )
    request_type = models.CharField(
        max_length=18, null=True, choices=status, default="update_request"
    )
    is_holiday = models.BooleanField(default=False)
    requested_data = models.JSONField(null=True, editable=False)
    VALIDATED_HOURS = "validated_hours"  # a key of requested_data
    approved_by = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("Approved By"),
        editable=False,
    )
    objects = HorillaCompanyManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )
    history = HorillaAuditLog(
        related_name="history_set",
        bases=[
            HorillaAuditInfo,
        ],
    )

    def get_instance_id(self):
        return self.id

    def diff_cell(self):
        if self.request_type == "created_request":
            return 'style="background-color: rgba(255, 166, 0, 0.158);"'

    # Per-column CSS classes for the "Requested Attendances" list. Consumed by
    # HorillaListView.cell_class_method, which looks the rendered column's
    # attribute name up in this dict. Kept here (rather than as per-column
    # {% if %} branches in a forked list template) so the tab renders through
    # the shared generic table and cannot drift from it again.
    REQUEST_CELL_FORMAT_CLASSES = {
        "attendance_date": "dateformat_changer",
        "attendance_clock_in": "timeformat_changer",
        "attendance_clock_in_date": "dateformat_changer",
        "attendance_clock_out": "timeformat_changer",
        "attendance_clock_out_date": "dateformat_changer",
    }
    REQUEST_DIFF_FIELDS = [
        "attendance_date",
        "attendance_day",
        "attendance_clock_in",
        "attendance_clock_in_date",
        "attendance_clock_out",
        "attendance_clock_out_date",
        "shift_id",
        "work_type_id",
        "minimum_hour",
        "attendance_worked_hour",
        "attendance_overtime",
    ]

    def request_cell_classes(self):
        """
        Map column attribute -> CSS classes for the attendance request list.

        `diff-cell` shades the fields this request actually wants changed, so a
        reviewer can see at a glance what differs. `requested_fields` re-parses
        the requested JSON on every call, and the template resolves this once
        per rendered column, so memoise the whole map per instance.
        """
        cached = getattr(self, "_request_cell_classes", None)
        if cached is not None:
            return cached
        highlight_all = self.request_type == "create_request"
        changed = set() if highlight_all else set(self.requested_fields())
        classes = {}
        for field in self.REQUEST_DIFF_FIELDS:
            names = []
            if highlight_all or field in changed:
                names.append("diff-cell")
            format_class = self.REQUEST_CELL_FORMAT_CLASSES.get(field)
            if format_class:
                names.append(format_class)
            if names:
                classes[field] = " ".join(names)
        self._request_cell_classes = classes
        return classes

    def status_col(self):
        """
        This method for get custome coloumn for rating.
        """

        return render_template(
            path="cbv/attendance_request/status.html",
            context={"instance": self},
        )

    def punch_problems(self):
        """How many of the day's punches are a conflict or have no pair; a day with any is not validated."""
        return PunchLog.objects.filter(
            employee_id=self.employee_id_id,
            activity__attendance_date=self.attendance_date,
            pair_status__in=(PunchLog.CONFLICT, PunchLog.UNPAIRED),
        ).count()

    @property
    def punch_pairing(self):
        """How the day's punches paired: Conflict (with how many), No Pair, Open or Paired; a dash when it has none."""
        from collections import Counter

        counts = Counter(
            PunchLog.objects.filter(
                employee_id=self.employee_id_id,
                activity__attendance_date=self.attendance_date,
            ).values_list("pair_status", flat=True)
        )
        bad = counts["conflict"] + counts["unpaired"]
        if bad:
            key, label = (
                ("conflict", _("Conflict"))
                if counts["conflict"]
                else ("unpaired", _("No Pair"))
            )
            label = format_html("{} ({})", label, bad)
        elif counts["open"]:
            key, label = "open", _("Open")
        elif counts["paired"]:
            key, label = "paired", _("Paired")
        else:
            return "-"
        colours = {
            "paired": "#067647",
            "open": "#1d63b8",
            "conflict": "#b42318",
            "unpaired": "#b54708",
        }
        background = {
            "paired": "#ecfdf3",
            "open": "#eff8ff",
            "conflict": "#fef3f2",
            "unpaired": "#fffaeb",
        }
        return format_html(
            '<span style="color:{};background:{};font-weight:600;font-size:.78rem;padding:2px 9px;border-radius:999px;white-space:nowrap">{}</span>',
            colours[key],
            background[key],
            label,
        )

    def attendance_status_col(self):
        """
        On Time or Late Arrival, and Early Departure, as the Attendance Status
        filter reads them: late or early when the day has that record, on
        time when it has no late arrival record.
        """
        kinds = {record.type for record in self.late_come_early_out.all()}
        return render_template(
            path="cbv/attendances/attendance_status.html",
            context={"late": "late_come" in kinds, "early": "early_out" in kinds},
        )

    def penalty_col(self):
        """
        Penalty badges of the late come / early out records of this attendance.
        """

        penalised = [
            late_early
            for late_early in self.late_come_early_out.all()
            if late_early.get_penalties_count()
        ]
        if not penalised:
            return render_template(
                path="generic/penalty_badge.html",
                context={"count": 0},
            )

        return " ".join(late_early.penalties_column() for late_early in penalised)

    def my_attendance_subtitle(self):
        """
        Detail view subtitle
        """

        return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

    def my_attendance_detail(self):
        """
        detail view
        """

        url = reverse("my-attendance-detail", kwargs={"pk": self.pk})

        return url

    def attendance_detail_view(self):
        """
        detail view
        """

        url = reverse("attendances-tab-detail-view", kwargs={"pk": self.pk})

        return url

    class Meta:
        """
        Meta class to add some additional options
        """

        unique_together = ("employee_id", "attendance_date")
        # The unique_together above yields a (employee_id, attendance_date)
        # index, which serves lookups that pin an employee. It cannot serve a
        # date-range scan that does not -- which is what every dashboard and
        # report does -- because attendance_date is not the leading column.
        indexes = [
            models.Index(
                fields=["attendance_date"],
                name="attendance_date_idx",
            ),
            # Validation queues and payroll both filter unvalidated rows
            # within a period; date leads because it is the selective half.
            models.Index(
                fields=["attendance_date", "attendance_validated"],
                name="attendance_date_validated_idx",
            ),
        ]
        permissions = [
            ("change_validateattendance", "Validate Attendance"),
            ("change_approveovertime", "Change Approve Overtime"),
        ]
        ordering = [
            "-attendance_date",
            "employee_id__employee_first_name",
            "attendance_clock_in",
        ]
        verbose_name = _("Attendance")
        verbose_name_plural = _("Attendances")

    def check_min_ot(self):
        """
        Method to check the min ot for the attendance
        """

    def is_night_shift(self):
        """
        check is night shift or not
        """
        return self.resolved_day().is_night

    def resolved_day(self):
        """The roster day of this attendance; a caller that has just resolved it can hand it over in ``_resolved``."""
        return getattr(self, "_resolved", None) or Roster.day_info(
            self.employee_id, self.attendance_date
        )

    def __str__(self) -> str:
        return f"{self.employee_id.employee_first_name} \
            {self.employee_id.employee_last_name} - {self.attendance_date}"

    def attendance_actions(self):
        """
        method for rendering actions(edit,delete)
        """

        return render_template(
            path="cbv/attendances/attendance_actions.html",
            context={"instance": self},
        )

    def comment_col(self):
        """
        This method for get custom coloumn for comment.
        """

        return render_template(
            path="cbv/attendance_request/comment.html",
            context={"instance": self},
        )

    def detail_tabs_col(self):
        """The detail view's lower part in tabs: the activities, and the location when the company tracks GPS."""
        tabs = [
            {
                "key": "activity",
                "icon": "git-compare-outline",
                "label": _("Activities"),
                "html": self.attendance_detail_activity_col(),
            }
        ]
        if self.gps_tracking_enabled():
            tabs.append(
                {
                    "key": "location",
                    "icon": "location-outline",
                    "label": _("Location"),
                    "html": self.locations_col(),
                }
            )
        return render_template(
            path="cbv/attendances/detail_tabs.html",
            context={"tabs": tabs, "uid": self.pk},
        )

    def has_activity_logs(self):
        """
        Whether the day has any activity or punch stored. An attendance made before activity logs were kept, or
        created by hand, has none: the timeline editor has nothing to open for it.
        """
        if self.activities()["count"]:
            return True
        from attendance.methods.punch_fix_summary import day_punches

        return day_punches(self.employee_id, self.attendance_date).exists()

    def attendance_detail_activity_col(self):
        """
        this method is used to return attendance detail view activity custom col
        """

        return render_template(
            path="cbv/attendances/detail_view_activity_col.html",
            context={"instance": self},
        )

    def check_in_google_maps_url(self):
        """Return Google Maps URL for check-in coordinates, or None."""
        if self.check_in_latitude is not None and self.check_in_longitude is not None:
            return f"https://www.google.com/maps?q={self.check_in_latitude},{self.check_in_longitude}"
        return None

    def check_out_google_maps_url(self):
        """Return Google Maps URL for check-out coordinates, or None."""
        if self.check_out_latitude is not None and self.check_out_longitude is not None:
            return f"https://www.google.com/maps?q={self.check_out_latitude},{self.check_out_longitude}"
        return None

    def check_in_address_col(self):
        """Return concise check-in address or coordinates for table rows."""
        if self.check_in_address:
            return escape(self.check_in_address)
        if self.check_in_latitude is not None and self.check_in_longitude is not None:
            return f"{self.check_in_latitude:.5f}, {self.check_in_longitude:.5f}"
        return "—"

    def check_out_address_col(self):
        """Return concise check-out address or coordinates for table rows."""
        if self.check_out_address:
            return escape(self.check_out_address)
        if self.check_out_latitude is not None and self.check_out_longitude is not None:
            return f"{self.check_out_latitude:.5f}, {self.check_out_longitude:.5f}"
        return "—"

    def gps_tracking_enabled(self):
        """Whether the employee's company tracks GPS, which is when the location is shown."""
        from attendance.methods.location import get_gps_settings

        employee = self.employee_id
        return bool(employee and get_gps_settings(employee.get_company())[0])

    def locations_col(self):
        """Render both check-in and check-out GPS locations side-by-side in one row; nothing when GPS tracking is off."""
        if not self.gps_tracking_enabled():
            return ""
        return render_template(
            path="cbv/attendances/locations_pair_col.html",
            context={
                "check_in_title": _("Check-In Location"),
                "check_in_latitude": self.check_in_latitude,
                "check_in_longitude": self.check_in_longitude,
                "check_in_address": self.check_in_address,
                "check_in_timestamp": self.check_in_location_timestamp,
                "check_in_maps_url": self.check_in_google_maps_url(),
                "check_out_title": _("Check-Out Location"),
                "check_out_latitude": self.check_out_latitude,
                "check_out_longitude": self.check_out_longitude,
                "check_out_address": self.check_out_address,
                "check_out_timestamp": self.check_out_location_timestamp,
                "check_out_maps_url": self.check_out_google_maps_url(),
            },
        )

    def check_in_location_col(self):
        """Render check-in GPS location details for detail views."""
        return render_template(
            path="cbv/attendances/location_col.html",
            context={
                "kind": "check_in",
                "title": _("Check-In Location"),
                "latitude": self.check_in_latitude,
                "longitude": self.check_in_longitude,
                "address": self.check_in_address,
                "timestamp": self.check_in_location_timestamp,
                "maps_url": self.check_in_google_maps_url(),
            },
        )

    def check_out_location_col(self):
        """Render check-out GPS location details for detail views."""
        return render_template(
            path="cbv/attendances/location_col.html",
            context={
                "kind": "check_out",
                "title": _("Check-Out Location"),
                "latitude": self.check_out_latitude,
                "longitude": self.check_out_longitude,
                "address": self.check_out_address,
                "timestamp": self.check_out_location_timestamp,
                "maps_url": self.check_out_google_maps_url(),
            },
        )

    def request_actions(self):
        """
        This method for get custom coloumn for comment.
        """

        return render_template(
            path="cbv/attendance_request/request_actions.html",
            context={"instance": self},
        )

    def detail_actions(self):
        """
        This method is used to render the action buttons shown in the
        attendance detail view modal (All Attendances tab). Mirrors the
        row's Edit action (see AttendanceListTab.actions in
        attendance/cbv/attendance_request.py) using the modal's labeled
        pill-button convention.
        """

        return render_template(
            path="cbv/attendance_request/detail_actions.html",
            context={"instance": self},
        )

    def request_options(self):
        """
        This method for get custom options for request.
        """
        return render_template(
            path="cbv/attendance_request/attendance_request_option.html",
            context={"instance": self},
        )

    def validate_detail_view(self):
        """
        detail view of validate tab
        """
        url = reverse("validate-detail-view", kwargs={"pk": self.pk})
        return url

    def individual_validate_detail_view(self):
        """
        detail view of validate tab
        """
        url = reverse("individual-validate-detail-view", kwargs={"pk": self.pk})
        return url

    def ot_detail_view(self):
        """
        detail view of OT tab
        """
        url = reverse("ot-detail-view", kwargs={"pk": self.pk})
        return url

    def validated_detail_view(self):
        """
        detail view of validated tab
        """
        url = reverse("validated-detail-view", kwargs={"pk": self.pk})
        return url

    def detail_view(self):
        """
        deteil view of requested attendances
        """
        url = reverse("validate-attendance-request", kwargs={"attendance_id": self.pk})
        return url

    def change_attendance(self):
        """
        Edit url
        """
        url = reverse("punch-fix-attendance", kwargs={"pk": self.pk})
        return url

    def ot_approve(self):
        """
        method for rendering approve OT
        """
        minot = strtime_seconds("00:30")
        condition = AttendanceValidationCondition.for_shift(self.shift_id)
        if condition is not None:
            minot = strtime_seconds(condition.minimum_overtime_to_approve)

        return render_template(
            path="cbv/attendances/ot_confirmation.html",
            context={"instance": self, "minot": minot},
        )

    def validate_actions(self):
        """
        combined actions column for validate tab: validate + edit + delete
        """

        return render_template(
            path="cbv/attendances/validate_actions.html",
            context={"instance": self},
        )

    def overtime_cell(self):
        """
        Overtime column of the OT tab: the overtime plus a "Min OT" warning when
        it is below the minimum OT required for approval.
        """
        min_ot = strtime_seconds("00:30")
        min_ot_display = "00:30"
        condition = AttendanceValidationCondition.for_shift(self.shift_id)
        if condition is not None:
            min_ot = strtime_seconds(condition.minimum_overtime_to_approve)
            min_ot_display = condition.minimum_overtime_to_approve

        return render_template(
            path="cbv/attendances/ot_cell.html",
            context={
                "instance": self,
                "below_min": 0 < (self.overtime_second or 0) < min_ot,
                "min_ot_display": min_ot_display,
            },
        )

    def ot_actions(self):
        """
        combined actions column for OT tab: approve OT + edit + delete
        """
        minot = strtime_seconds("00:30")
        condition = AttendanceValidationCondition.for_shift(self.shift_id)
        if condition is not None:
            minot = strtime_seconds(condition.minimum_overtime_to_approve)

        return render_template(
            path="cbv/attendances/ot_actions.html",
            context={"instance": self, "minot": minot},
        )

    def validate_detail_actions(self):
        """
        detail view actions of validate tab
        """

        return render_template(
            path="cbv/attendances/validate_tab_action.html",
            context={"instance": self},
        )

    def ot_detail_actions(self):
        """
        detail view actions of OT tab
        """

        minot = strtime_seconds("00:30")
        condition = AttendanceValidationCondition.for_shift(self.shift_id)
        if condition is not None:
            minot = strtime_seconds(condition.minimum_overtime_to_approve)

        return render_template(
            path="cbv/attendances/ot_tab_action.html",
            context={"instance": self, "minot": minot},
        )

    def validated_detail_actions(self):
        """
        detail view actions of validated tab
        """

        return render_template(
            path="cbv/attendances/validated_tab_action.html",
            context={"instance": self},
        )

    def validate_button(self):
        """
        detail view actions of validated tab
        """

        return render_template(
            path="cbv/attendances/validate_button.html",
            context={"instance": self},
        )

    def attendances_detail_subtitle(self):
        """
        Return subtitle containing both department and job position information.
        """
        return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

    def activities(self):
        """
        This method is used to return the activites and count of activites comes for an attendance
        """
        activities = AttendanceActivity.objects.filter(
            attendance_date=self.attendance_date, employee_id=self.employee_id
        )
        return {"query": activities, "count": activities.count()}

    def requested_fields(self):
        """
        This method will returns the value difference fields
        """
        keys = []
        if self.requested_data is not None:
            data = json.loads(self.requested_data)
            diffs = get_diff_dict(self.serialize(), data)
            keys = diffs.keys()
        return keys

    def get_last_clock_out(self, null_activity=False):
        """
        This method is used to get the last attendance activity if exists
        """
        activities = AttendanceActivity.objects.filter(
            employee_id=self.employee_id,
            attendance_date=self.attendance_date,
            clock_out__isnull=null_activity,
        ).order_by("id")
        return activities.last()

    def get_at_work_from_activities(self):
        """
        This method is used to retun the at work calculated from the activities
        """
        activities = AttendanceActivity.objects.filter(
            attendance_date=self.attendance_date, employee_id=self.employee_id
        ).order_by("clock_in")
        at_work_seconds = 0
        now = datetime.now()
        for activity in activities:
            out_time = activity.clock_out
            if out_time is None:
                combined_out = datetime.combine(
                    now, dt.time(hour=now.hour, minute=now.minute, second=now.second)
                )
            else:
                combined_out = datetime.combine(activity.clock_out_date, out_time)
            in_time = activity.clock_in
            combined_in = datetime.combine(activity.clock_in_date, in_time)
            diffs = combined_out - combined_in
            at_work_seconds = at_work_seconds + diffs.total_seconds()
        return at_work_seconds

    def hours_pending(self):
        """
        This method will returns difference between minimum_hour and attendance_worked_hour
        """
        minimum_hours = strtime_seconds(self.minimum_hour)
        worked_hour = strtime_seconds(self.attendance_worked_hour)
        pending_seconds = minimum_hours - worked_hour
        if pending_seconds < 0:
            return "00:00"
        pending_hours = format_time(pending_seconds)
        return pending_hours

    def adjust_minimum_hour(self):
        """
        Set minimum_hour to the shift's standard minimum instead of 00:00,
        even if the attendance date is not a working day in the roster,
        to properly evaluate part-day working hours.
        """
        if self.resolved_day().is_working:
            self.is_holiday = False
        else:
            standard_min_hour = self.minimum_hour
            if self.shift_id:
                day_name = self.attendance_date.strftime("%A").lower()
                # Fall back to the shift's first schedule if the off-day has no day-specific entry (#1223).
                schedule = (
                    self.shift_id.employeeshiftschedule_set.filter(
                        day__day=day_name
                    ).first()
                    or self.shift_id.employeeshiftschedule_set.first()
                )
                if schedule and schedule.minimum_working_hour:
                    standard_min_hour = str(schedule.minimum_working_hour)

            self.minimum_hour = standard_min_hour
            self.is_holiday = True

    def update_attendance_overtime(self):
        """
        Calculate and update attendance overtime and worked seconds.
        """
        self.attendance_overtime = format_time(
            max(
                0,
                (
                    strtime_seconds(self.attendance_worked_hour)
                    - strtime_seconds(self.minimum_hour)
                ),
            )
        )
        self.at_work_second = strtime_seconds(self.attendance_worked_hour)
        self.overtime_second = strtime_seconds(self.attendance_overtime)

    def handle_overtime_conditions(self):
        condition = AttendanceValidationCondition.for_shift(self.shift_id)
        if self.is_validate_request:
            # A request changes nothing before it is approved: also no overtime
            # for a day that has no attendance yet.
            self.is_validate_request_approved = self.attendance_validated = False
            if self.request_type == "create_request":
                self.attendance_overtime_approve = False

        if condition:
            # Handle overtime cutoff
            if condition.overtime_cutoff:
                cutoff_seconds = strtime_seconds(condition.overtime_cutoff)
                if self.overtime_second > cutoff_seconds:
                    self.overtime_second = cutoff_seconds
                    self.attendance_overtime = format_time(cutoff_seconds)

            # Auto-approve overtime if conditions are met
            if not self.is_validate_request and self.overtime_is_automatic(condition):
                self.attendance_overtime_approve = True

    def keep_validated_hours(self, before):
        """
        A waiting change request takes the validation away. Keep with the request which
        hours were validated, so that they are validated again when it is not approved.
        ``before`` is the row as stored.
        """
        if not self.is_validate_request or not self.requested_data:
            return
        data = json.loads(self.requested_data)
        data.pop(self.VALIDATED_HOURS, None)
        if before.is_validate_request:
            hours = before.validated_hours()
        else:
            hours = before.attendance_validated and before.attendance_worked_hour
        if hours:
            data[self.VALIDATED_HOURS] = hours
        self.requested_data = json.dumps(data)

    def validated_hours(self):
        """The hours that were validated before the waiting request, or None."""
        data = json.loads(self.requested_data) if self.requested_data else {}
        return data.get(self.VALIDATED_HOURS)

    def overtime_is_automatic(self, condition=None):
        """Whether the validation condition approves this overtime by itself."""
        condition = condition or AttendanceValidationCondition.for_shift(self.shift_id)
        return bool(
            condition
            and condition.auto_approve_ot
            and (self.overtime_second or 0)
            >= strtime_seconds(condition.minimum_overtime_to_approve)
        )

    def overtime_is_payable(self, regularised=False, approved_by_hand=False):
        """
        Whether payroll counts the overtime of this day. Never while a request
        waits. Overtime counts when it is approved and the attendance is
        validated, or when HR regularised the day. An approval on an attendance
        that is not validated counts only if a person gave it, not the automatic
        rule: nobody has looked at those hours yet. ``approved_by_hand`` says that
        HR approved the overtime of the day in the monthly summary.
        """
        if self.is_validate_request:
            return False
        if regularised:
            return True
        if not self.attendance_overtime_approve:
            return False
        return bool(
            self.attendance_validated
            or approved_by_hand
            or not self.overtime_is_automatic()
        )

    def book_overtime(self, seconds):
        """Add approved overtime to, or take it from, the hour account of the month."""
        account = AttendanceOverTime._base_manager.filter(
            employee_id=self.employee_id,
            month=self.attendance_date.strftime("%B").lower(),
            year=str(self.attendance_date.year),
        ).first()
        if account is None or not seconds:
            return
        AttendanceOverTime._base_manager.filter(pk=account.pk).update(
            overtime_second=F("overtime_second") + seconds
        )
        account.refresh_from_db()
        account.save()  # writes the text fields from the seconds

    # def save(self, *args, **kwargs):
    #     self.update_attendance_overtime()
    #     self.attendance_day = EmployeeShiftDay.objects.get(
    #         day=self.attendance_date.strftime("%A").lower()
    #     )
    #     prev_attendance_approved = False
    #     self.adjust_minimum_hour()

    #     # Handle overtime cutoff and auto-approval
    #     self.handle_overtime_conditions()

    #     if self.pk is not None:
    #         # Get the previous values of the boolean field
    #         prev_state = Attendance.objects.get(pk=self.pk)
    #         prev_attendance_approved = prev_state.attendance_overtime_approve

    #     # super().save(*args, **kwargs)  #commend this line, it take too much time to complete
    #     employee_ot = self.employee_id.employee_overtime.filter(
    #         month=self.attendance_date.strftime("%B").lower(),
    #         year=self.attendance_date.year,
    #     ).first()
    #     if employee_ot:
    #         # Update if exists
    #         self.update_ot(employee_ot)
    #     else:
    #         # Create and update in one call
    #         employee_ot = self.create_ot()
    #         self.update_ot(employee_ot)
    #     approved = self.attendance_overtime_approve
    #     attendance_account = self.employee_id.employee_overtime.filter(
    #         month=self.attendance_date.strftime("%B").lower(),
    #         year=self.attendance_date.year,
    #     ).first()
    #     total_ot_seconds = attendance_account.overtime_second
    #     if approved and prev_attendance_approved is False:
    #         self.approved_overtime_second = self.overtime_second
    #         total_ot_seconds = total_ot_seconds + self.approved_overtime_second
    #     elif not approved:
    #         total_ot_seconds = total_ot_seconds - self.approved_overtime_second
    #         self.approved_overtime_second = 0
    #     attendance_account.overtime = format_time(total_ot_seconds)
    #     attendance_account.save()
    #     super().save(*args, **kwargs)
    #     self.first_save = False

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        old = None

        if not self.attendance_day:
            self.attendance_day = EmployeeShiftDay.objects.get(
                day=self.attendance_date.strftime("%A").lower()
            )

        if not is_new:
            old = Attendance.objects.only(
                "at_work_second",
                "approved_overtime_second",
                "minimum_hour",
                "attendance_overtime_approve",
                "attendance_validated",
                "attendance_worked_hour",
                "is_validate_request",
                "requested_data",
            ).get(pk=self.pk)

            old_work = old.at_work_second or 0
            old_approved_ot = old.approved_overtime_second or 0
            old_approved_flag = old.attendance_overtime_approve or False
            old_validated = old.attendance_validated or False

            old_min = strtime_seconds(old.minimum_hour)
            old_pending_today = max(0, old_min - old_work)
        else:
            old_work = 0
            old_approved_ot = 0
            old_pending_today = 0
            old_approved_flag = False
            old_validated = False

        self.update_attendance_overtime()
        self.adjust_minimum_hour()
        self.handle_overtime_conditions()
        if old is not None:
            self.keep_validated_hours(old)

        if self.attendance_overtime_approve and not old_approved_flag:
            self.approved_overtime_second = self.overtime_second
        elif not self.attendance_overtime_approve:
            self.approved_overtime_second = 0
        else:
            self.approved_overtime_second = old_approved_ot

        new_work = self.at_work_second or 0
        new_approved_ot = self.approved_overtime_second or 0

        new_min = strtime_seconds(self.minimum_hour)
        new_pending_today = max(0, new_min - new_work)

        diff_work = new_work - old_work
        diff_approved_ot = new_approved_ot - old_approved_ot
        diff_pending = new_pending_today - old_pending_today

        super().save(*args, **kwargs)

        # The account has the validated days only, so it follows the validation.
        validated_changed = bool(self.attendance_validated) != old_validated
        if diff_work == diff_approved_ot == diff_pending == 0 and not validated_changed:
            return

        month = self.attendance_date.strftime("%B").lower()
        year = self.attendance_date.year

        with transaction.atomic():
            ot, _ = AttendanceOverTime.objects.get_or_create(
                employee_id=self.employee_id,
                month=month,
                year=year,
                defaults={
                    "hour_account_second": 0,
                    "hour_pending_second": 0,
                    "overtime_second": 0,
                },
            )

            # Approved overtime still moves by this row's delta. Worked and
            # pending are rebuilt from the month below; a delta against a
            # counter that demo loads never filled is how a full month showed
            # up as a few negative hours.
            if diff_approved_ot:
                AttendanceOverTime.objects.filter(pk=ot.pk).update(
                    overtime_second=F("overtime_second") + diff_approved_ot
                )
                ot.refresh_from_db(fields=["overtime_second"])
            self.update_ot(ot)

    @classmethod
    def approve_overtime_bulk(cls, attendances, user=None):
        """
        Approve the overtime of many attendances at once.

        Calling save() per record costs ~0.1s each (re-deriving the row, the
        audit logs, and rebuilding the whole month's hour account every time),
        which made approving a few hundred rows take minutes. Approving only
        flips the approval flag and credits the approved seconds, so do just
        that: one bulk update (with the same history rows save() leaves), one
        audit-log insert, and one monthly overtime update per employee/month.
        Worked and pending hours don't change on approval, so the month
        rebuild save() does is not needed.

        Returns the attendances that were approved. Already approved ones, those
        with a waiting request and, except for a superuser, the own ones are
        skipped.
        """
        from collections import defaultdict

        from simple_history.utils import bulk_update_with_history

        attendances = list(attendances)
        with transaction.atomic():
            # The rows as they are now, held until the approval is saved.
            current = {
                row["pk"]: row
                for row in cls._base_manager.select_for_update()
                .filter(pk__in=[att.pk for att in attendances])
                .order_by("pk")  # the usual order joins a table, which cannot be locked
                .values(
                    "pk",
                    "attendance_overtime_approve",
                    "approved_overtime_second",
                    "overtime_second",
                    "is_validate_request",
                )
            }
            pending = [
                att
                for att in attendances
                if att.pk in current
                and not current[att.pk]["attendance_overtime_approve"]
                and not current[att.pk]["is_validate_request"]
                and (user is None or decide(user, att, "overtime approved"))
            ]
            if not pending:
                return []
            previous_seconds = {}
            for att in pending:
                row = current[att.pk]
                previous_seconds[att.pk] = row["approved_overtime_second"] or 0
                att.overtime_second = row["overtime_second"]
                att.attendance_overtime_approve = True
                att.punch_locked = True  # the hours the overtime was approved for
                att.approved_overtime_second = att.overtime_second or 0

            bulk_update_with_history(
                pending,
                cls,
                [
                    "attendance_overtime_approve",
                    "approved_overtime_second",
                    "punch_locked",
                ],
                default_user=user if getattr(user, "is_authenticated", False) else None,
            )

            totals = defaultdict(int)
            employees = {}
            for att in pending:
                employees[att.employee_id_id] = att.employee_id
                key = (
                    att.employee_id_id,
                    att.attendance_date.strftime("%B").lower(),
                    # AttendanceOverTime.year is a text field.
                    str(att.attendance_date.year),
                )
                totals[key] += att.approved_overtime_second
            existing = {
                (ot.employee_id_id, ot.month, ot.year): ot
                for ot in AttendanceOverTime._base_manager.select_for_update().filter(
                    employee_id__in=list(employees.values()),
                    year__in={key[2] for key in totals},
                    month__in={key[1] for key in totals},
                )
            }
            to_update = []
            for key, seconds in totals.items():
                employee_ot = existing.get(key)
                if employee_ot is None:
                    # First overtime for this month: a full save() fills in the
                    # remaining text fields and the month sequence.
                    employee_ot = AttendanceOverTime(
                        employee_id=employees[key[0]],
                        month=key[1],
                        year=key[2],
                        hour_account_second=0,
                        hour_pending_second=0,
                        overtime_second=seconds,
                    )
                    employee_ot.save()
                    continue
                employee_ot.overtime_second = (
                    employee_ot.overtime_second or 0
                ) + seconds
                employee_ot.overtime = format_time(employee_ot.overtime_second)
                to_update.append(employee_ot)
            if to_update:
                AttendanceOverTime.objects.bulk_update(
                    to_update, ["overtime_second", "overtime"]
                )

        # Audit log entries, as save() would have left. Not worth failing the
        # approval over.
        with contextlib.suppress(Exception), transaction.atomic():
            from auditlog.cid import get_cid
            from auditlog.models import LogEntry
            from django.contrib.contenttypes.models import ContentType

            content_type = ContentType.objects.get_for_model(cls)
            now = timezone.now()
            cid = get_cid()
            actor = user if getattr(user, "is_authenticated", False) else None
            LogEntry.objects.bulk_create(
                [
                    LogEntry(
                        content_type=content_type,
                        object_pk=str(att.pk),
                        object_id=att.pk,
                        object_repr=str(att)[:200],
                        action=LogEntry.Action.UPDATE,
                        changes={
                            "attendance_overtime_approve": ["False", "True"],
                            "approved_overtime_second": [
                                str(previous_seconds[att.pk]),
                                str(att.approved_overtime_second),
                            ],
                        },
                        actor=actor,
                        timestamp=now,
                        cid=cid,
                    )
                    for att in pending
                ]
            )
        return pending

    def serialize(self):
        """
        Used to serialize attendance instance
        """
        # Return a dictionary containing the data you want to store
        # strftime("%d %b %Y") date
        # strftime("%I:%M %p") time
        serialized_data = {
            "employee_id": self.employee_id.id,
            "attendance_date": str(self.attendance_date),
            "attendance_clock_in_date": str(self.attendance_clock_in_date),
            "attendance_clock_in": str(self.attendance_clock_in),
            "attendance_clock_out": str(self.attendance_clock_out),
            "attendance_clock_out_date": str(self.attendance_clock_out_date),
            "shift_id": self.shift_id.id if self.shift_id else "",
            "work_type_id": self.work_type_id.id if self.work_type_id else "",
            "attendance_worked_hour": self.attendance_worked_hour,
            "minimum_hour": self.minimum_hour,
            "batch_attendance_id": (
                self.batch_attendance_id.id if self.batch_attendance_id else ""
            ),
            # Add other fields you want to store
        }
        return serialized_data

    def delete(self, *args, **kwargs):
        # Custom delete logic
        # Perform additional operations before deleting the object
        with contextlib.suppress(Exception):
            AttendanceActivity.objects.filter(
                attendance_date=self.attendance_date, employee_id=self.employee_id
            ).delete()
        # Call the superclass delete() method to delete the object
        super().delete(*args, **kwargs)

        # The approved overtime of the day goes with it.
        self.book_overtime(-(self.approved_overtime_second or 0))

        # Rebuild after the row is gone. Doing it before left the deleted
        # day's hours in the month total.
        with contextlib.suppress(Exception):
            employee_ot = self.employee_id.employee_overtime.filter(
                month=self.attendance_date.strftime("%B").lower(),
                year=self.attendance_date.strftime("%Y"),
            )
            if employee_ot.exists():
                self.update_ot(employee_ot.first())

    def create_ot(self):
        """
        Create a new Hours Balance instance if it doesn't exist for a specific month and year.
        Returns:
            AttendanceOverTime: The created or fetched AttendanceOverTime instance.
        """
        # Create or fetch the AttendanceOverTime instance
        employee_ot, created = AttendanceOverTime.objects.get_or_create(
            employee_id=self.employee_id,
            month=self.attendance_date.strftime("%B").lower(),
            year=self.attendance_date.year,
        )

        # Update only if the fields are available
        if self.attendance_overtime_approve:
            employee_ot.overtime = self.attendance_overtime

        if self.attendance_validated:
            employee_ot.hour_account = self.attendance_worked_hour

        employee_ot.save()
        return employee_ot

    def update_ot(self, employee_ot):
        """
        Update the hour account for the given employee.

        Args:
            employee_ot (obj): AttendanceOverTime instance
        """
        if apps.is_installed("leave"):
            approved_leave_requests = self.employee_id.leaverequest_set.filter(
                start_date__lte=self.attendance_date,
                end_date__gte=self.attendance_date,
                status__in=["approved", "cancel_requested"],
            )
        else:
            approved_leave_requests = []

        # Create exclude condition using Q objects
        exclude_condition = Q()
        if approved_leave_requests:
            # Combine multiple conditions for the exclude clause
            for leave in approved_leave_requests:
                exclude_condition |= Q(
                    attendance_date__range=(leave.start_date, leave.end_date)
                )

        # Filter month attendances in a single query
        month_attendances = (
            Attendance.objects.filter(
                employee_id=self.employee_id,
                # Range rather than __month/__year: those wrap the column in a
                # database function, which a B-tree index on attendance_date
                # cannot serve.
                attendance_date__range=month_date_range(
                    self.attendance_date.year, self.attendance_date.month
                ),
                attendance_validated=True,
            )
            .exclude(exclude_condition)
            .values("minimum_hour", "at_work_second", "attendance_worked_hour")
        )

        # Calculate hour balance and hours pending in a single loop
        hour_balance = 0
        minimum_hour_second = 0
        for attendance in month_attendances:
            required_work_second = strtime_seconds(attendance["minimum_hour"])
            at_work_second = attendance["at_work_second"]
            # bulk_create leaves the integer empty and the worked-hour string set.
            if at_work_second is None:
                at_work_second = strtime_seconds(
                    attendance["attendance_worked_hour"] or "00:00"
                )
            at_work_second = min(required_work_second, at_work_second)
            hour_balance += at_work_second
            minimum_hour_second += required_work_second

        hours_pending = minimum_hour_second - hour_balance
        # save() rewrites the text fields from these integers. Setting only
        # the text fields is discarded.
        employee_ot.hour_account_second = hour_balance
        employee_ot.hour_pending_second = hours_pending
        employee_ot.save()

        return employee_ot

    def clean(self, *args, **kwargs):
        super().clean(*args, **kwargs)
        now = datetime.now().time()
        today = datetime.today().date()

        # Convert to time if it's a string
        if isinstance(self.attendance_clock_out, str):
            out_time = datetime.strptime(self.attendance_clock_out, "%H:%M:%S").time()
        else:
            out_time = self.attendance_clock_out

        if (
            self.attendance_clock_in_date
            and self.attendance_clock_in_date < self.attendance_date
        ):
            raise ValidationError(
                {
                    "attendance_clock_in_date": "Attendance check-in date cannot be earlier than attendance date"
                }
            )

        if (
            self.attendance_clock_out_date
            and self.attendance_clock_in_date
            and self.attendance_clock_out_date < self.attendance_clock_in_date
        ):
            raise ValidationError(
                {
                    "attendance_clock_out_date": "Attendance check-out date cannot be earlier than check-in date"
                }
            )

        if self.attendance_clock_out_date and self.attendance_clock_out_date >= today:
            if out_time > now:
                raise ValidationError(
                    {"attendance_clock_out": "Check-out time cannot be in the future"}
                )


class AttendanceRequestFile(HorillaModel):
    file = models.FileField(upload_to=upload_path)
    objects = AttachmentManager()


class AttendanceRequestComment(HorillaModel):
    """
    AttendanceRequestComment Model
    """

    request_id = models.ForeignKey(Attendance, on_delete=models.CASCADE)
    employee_id = models.ForeignKey(Employee, on_delete=models.CASCADE)
    files = models.ManyToManyField(AttendanceRequestFile, blank=True)
    comment = models.TextField(null=True, verbose_name=_("Comment"), max_length=255)
    objects = CompanyRowsManager(
        "request_id__employee_id__employee_work_info__company_id"
    )

    def __str__(self) -> str:
        return f"{self.comment}"


class AttendanceOverTime(HorillaModel):
    """
    AttendanceOverTime model
    """

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="employee_overtime",
        verbose_name=_("Employee"),
    )
    month = models.CharField(
        max_length=10,
        verbose_name=_("Month"),
    )
    month_sequence = models.PositiveSmallIntegerField(default=0)
    year = models.CharField(
        default=current_year,
        null=True,
        max_length=10,
        verbose_name=_("Year"),
    )
    worked_hours = models.CharField(
        max_length=10,
        default="00:00",
        null=True,
        validators=[validate_time_format],
        verbose_name=_("Worked Hours"),
    )
    pending_hours = models.CharField(
        max_length=10,
        default="00:00",
        null=True,
        validators=[validate_time_format],
        verbose_name=_("Pending Hours"),
    )
    overtime = models.CharField(
        max_length=20,
        default="00:00",
        validators=[validate_time_format],
        verbose_name=_("Overtime Hours"),
    )
    hour_account_second = models.IntegerField(
        default=0,
        null=True,
        verbose_name=_("Worked Seconds"),
    )
    hour_pending_second = models.IntegerField(
        default=0,
        null=True,
        verbose_name=_("Pending Seconds"),
    )
    overtime_second = models.IntegerField(
        default=0,
        null=True,
        verbose_name=_("Overtime Seconds"),
    )
    objects = HorillaCompanyManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )

    class Meta:
        """
        Meta class to add some additional options
        """

        unique_together = [("employee_id"), ("month"), ("year")]
        ordering = ["-year", "-month_sequence"]
        verbose_name = _("Hours Balance")
        verbose_name_plural = _("Hours Balances")

    def __str__(self):
        return f"{self.employee_id} - {self.month}"

    def get_month_capitalized(self):
        """
        capitalize month
        """
        return self.month.capitalize()

    def edit_url_overtime(self):
        """
        Edit url
        """

        url = reverse("attendance-overtime-update", kwargs={"obj_id": self.pk})

        return url

    def delete_url_overtime(self):
        """
        delete url
        """

        url = reverse("attendance-overtime-delete", kwargs={"obj_id": self.pk})

        return url

    def hour_actions(self):
        """
        actions in hour account

        """

        return render_template(
            path="cbv/hour_account/hour_actions.html",
            context={"instance": self},
        )

    def hour_options(self):
        """
        options in hour account

        """

        return render_template(
            path="cbv/hour_account/hour_options.html",
            context={"instance": self},
        )

    def hour_account_subtitle(self):
        """
        Detail view subtitle
        """

        return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

    def hour_account_detail(self):
        """
        detail view
        """

        url = reverse("hour-account-detail-view", kwargs={"pk": self.pk})

        return url

    def hour_detail_actions(self):
        """
        actions in hour account detail view

        """

        return render_template(
            path="cbv/hour_account/hour_detail_action.html",
            context={"instance": self},
        )

    def clean(self):
        try:
            year = int(self.year)
            if not (1900 <= year <= 2100):
                raise ValidationError(
                    {"year": _("Year must be an integer value between 1900 and 2100")}
                )
        except (ValueError, TypeError):
            raise ValidationError(
                {"year": _("Year must be an integer value between 1900 and 2100")}
            )

    def month_days(self):
        """
        this method is used to create new AttendanceOvertime's instance if there
        is no existing for a specific month and year
        """
        month = self.month_sequence + 1
        year = int(self.year)
        start_date = date(year, month, 1)
        if month == 12:
            end_date = date(year + 1, 1, 1) - timedelta(days=1)
        else:
            end_date = date(year, month + 1, 1) - timedelta(days=1)
        return start_date, end_date

    def not_validated_hrs(self):
        """
        This method will return not validated hours in a month
        """
        # Range rather than __month/__year so an index on attendance_date can
        # be used, and Sum() rather than pulling every row into Python to add
        # up -- the database can do this without transferring the rows.
        hrs_to_vlaidate = (
            Attendance.objects.filter(
                attendance_date__range=month_date_range(
                    self.year, MONTH_MAPPING[self.month]
                ),
                employee_id=self.employee_id,
                attendance_validated=False,
            ).aggregate(total=Sum("at_work_second"))["total"]
            or 0
        )
        return format_time(hrs_to_vlaidate)

    def not_approved_ot_hrs(self):
        """
        This method will return the overtime hours to be approved
        """
        hrs_to_approve = (
            Attendance.objects.filter(
                attendance_date__range=month_date_range(
                    self.year, MONTH_MAPPING[self.month]
                ),
                employee_id=self.employee_id,
                attendance_validated=True,
                attendance_overtime_approve=False,
                overtime_second__isnull=False,
            ).aggregate(total=Sum("overtime_second"))["total"]
            or 0
        )
        return format_time(hrs_to_approve)

    def get_month_index(self):
        """
        This method will return the index of the month
        """
        return MONTH_MAPPING[self.month]

    # def save(self, *args, **kwargs):
    #     self.hour_account_second = strtime_seconds(self.worked_hours)
    #     self.hour_pending_second = strtime_seconds(self.pending_hours)
    #     self.overtime_second = strtime_seconds(self.overtime)
    #     month_name = self.month.split("-")[0]
    #     months = [
    #         "january",
    #         "february",
    #         "march",
    #         "april",
    #         "may",
    #         "june",
    #         "july",
    #         "august",
    #         "september",
    #         "october",
    #         "november",
    #         "december",
    #     ]
    #     self.month_sequence = months.index(month_name)
    #     super().save(*args, **kwargs)

    def save(self, *args, **kwargs):
        self.worked_hours = format_time(self.hour_account_second or 0)
        self.pending_hours = format_time(self.hour_pending_second or 0)
        self.overtime = format_time(self.overtime_second or 0)

        month_name = self.month.split("-")[0]
        months = [
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ]
        self.month_sequence = months.index(month_name)

        super().save(*args, **kwargs)


class AttendanceLateComeEarlyOut(HorillaModel):
    """
    AttendanceLateComeEarlyOut model
    """

    choices = [
        ("late_come", _("Late Arrival")),
        ("early_out", _("Early Departure")),
    ]

    attendance_id = models.ForeignKey(
        Attendance,
        on_delete=models.PROTECT,
        related_name="late_come_early_out",
        verbose_name=_("Attendance"),
    )
    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.DO_NOTHING,
        null=True,
        related_name="late_come_early_out",
        verbose_name=_("Employee"),
        editable=False,
    )
    type = models.CharField(max_length=20, choices=choices, verbose_name=_("Type"))
    objects = HorillaCompanyManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )
    created_at = models.DateTimeField(auto_now_add=True, null=True)

    def get_penalties_count(self):
        """
        This method is used to return the total penalties in the late early instance
        """
        return self.penaltyaccounts_set.count()

    def save(self, *args, **kwargs) -> None:
        super().save(*args, **kwargs)
        self.employee_id = self.attendance_id.employee_id
        super().save(*args, **kwargs)

    class Meta:
        """
        Meta class to add some additional options
        """

        unique_together = [("attendance_id"), ("type")]
        ordering = ["-attendance_id__attendance_date"]

    def get_type(self):
        """
        Display work type
        """
        choices = [
            ("late_come", _("Late Arrival")),
            ("early_out", _("Early Departure")),
        ]
        return dict(choices).get(self.type)

    def penalties_column(self):
        """
        To get penalties

        """

        return render_template(
            path="cbv/late_come_and_early_out/penalty.html",
            context={"instance": self},
        )

    def actions_column(self):
        """
        actions in hour account

        """

        return render_template(
            path="cbv/late_come_and_early_out/actions_column.html",
            context={"instance": self},
        )

    def detail_actions(self):
        """
        actions in hour account

        """

        return render_template(
            path="cbv/late_come_and_early_out/detail_action.html",
            context={"instance": self},
        )

    def late_come_subtitle(self):
        """
        Detail view subtitle
        """

        return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

    def attendance_validated_check(self):
        if self.attendance_id.attendance_validated == True:
            return _("Yes")
        else:
            return _("No")

    def late_come_detail(self):
        """
        detail view
        """

        url = reverse("late-in-early-out-single-view", kwargs={"pk": self.pk})

        return url

    def __str__(self) -> str:
        return f"{self.attendance_id.employee_id.employee_first_name} \
            {self.attendance_id.employee_id.employee_last_name} - {self.type}"


class AttendanceValidationCondition(HorillaModel):
    """
    AttendanceValidationCondition model
    """

    minimum_at_work_to_validate = models.CharField(
        default="00:00",
        max_length=10,
        validators=[validate_time_format],
        verbose_name=_("Minimum Hours to Auto Validate"),
    )
    validation_at_work = models.CharField(
        max_length=10,
        validators=[validate_time_format],
        verbose_name=_("Worked Hours Auto Approve Till"),
    )
    minimum_overtime_to_approve = models.CharField(
        blank=True, null=True, max_length=10, validators=[validate_time_format]
    )
    overtime_cutoff = models.CharField(
        blank=True, null=True, max_length=10, validators=[validate_time_format]
    )
    auto_approve_ot = models.BooleanField(
        default=False, verbose_name=_("Auto Approve OT")
    )
    shift_ids = models.ManyToManyField(
        EmployeeShift,
        blank=True,
        verbose_name=_("Shifts"),
        help_text=_(
            "Leave empty to apply to every shift that has no condition of its own."
        ),
    )
    company_id = models.ManyToManyField(Company, blank=True, verbose_name=_("Company"))
    objects = HorillaCompanyManager()

    @classmethod
    def for_shift(cls, shift=None):
        """
        Return the condition of the shift, else the shift-less default, else None.
        """
        conditions = cls.objects.all().order_by("pk")
        if shift is not None:
            specific = conditions.filter(shift_ids=shift).first()
            if specific is not None:
                return specific
        return conditions.filter(shift_ids__isnull=True).first()

    @classmethod
    def min_overtime_q(cls, default_seconds=0):
        """
        Return a Q matching attendances whose overtime reaches their shift's minimum.
        """
        covered_shift_ids = set()
        shift_q = Q()
        fallback_seconds = default_seconds
        has_default = False
        conditions = cls.objects.all().prefetch_related("shift_ids").order_by("pk")
        for condition in conditions:
            minimum = (
                strtime_seconds(condition.minimum_overtime_to_approve)
                if condition.minimum_overtime_to_approve
                else default_seconds
            )
            shift_ids = {shift.id for shift in condition.shift_ids.all()}
            if shift_ids:
                new_shift_ids = shift_ids - covered_shift_ids
                if new_shift_ids:
                    covered_shift_ids |= new_shift_ids
                    shift_q |= Q(
                        shift_id__in=new_shift_ids, overtime_second__gte=minimum
                    )
            elif not has_default:
                has_default = True
                fallback_seconds = minimum
        fallback_q = Q(overtime_second__gte=fallback_seconds)
        if covered_shift_ids:
            fallback_q &= ~Q(shift_id__in=covered_shift_ids)
        return shift_q | fallback_q

    def shifts_col(self):
        """
        Return the shift names of the condition, or "All Shifts" for the default one.
        """
        shifts = ", ".join(shift.employee_shift for shift in self.shift_ids.all())
        return shifts or _("All Shifts")

    def break_point_actions(self):
        """
        actions in hour account

        """

        return render_template(
            path="cbv/settings/break_point_action.html",
            context={"instance": self},
        )


class GraceTime(HorillaModel):
    """
    Model for saving Grace time
    """

    allowed_time = models.CharField(
        default="00:00:00",
        validators=[validate_hh_mm_ss_format],
        max_length=10,
        verbose_name=_("Allowed Time"),
    )
    allowed_time_in_secs = models.IntegerField()
    allowed_clock_in = models.BooleanField(
        default=True,
        help_text=_("Allcocate this grace time for Check-In Attendance"),
        verbose_name=_("Allowed Clock-In"),
    )
    allowed_clock_out = models.BooleanField(
        default=False,
        help_text=_("Allcocate this grace time for Check-Out Attendance"),
        verbose_name=_("Allowed Clock-Out"),
    )
    is_default = models.BooleanField(default=False)

    company_id = models.ManyToManyField(Company, blank=True, verbose_name=_("Company"))
    objects = HorillaCompanyManager()

    def __str__(self) -> str:
        return str(f"{self.allowed_time} - Hours")

    def get_instance_id(self):
        return self.id

    def is_active_col(self):
        """
        This method for get custome coloumn .
        """

        return render_template(
            path="cbv/settings/is_active_col_grace_time.html",
            context={"instance": self},
        )

    def allowed_time_col(self):
        """
        Allowed time col
        """
        return f"{self.allowed_time} Hours"

    def is_default_col(self):
        """
        Allowed time col
        """
        return _("Yes") if self.is_default else _("No")

    def action_col(self):
        """
        This method for get custome coloumn .
        """

        return render_template(
            path="cbv/settings/grace_time_default_action.html",
            context={"instance": self},
        )

    def applicable_on_clock_in_col(self):
        """
        This method for get custom column .
        """

        return render_template(
            path="cbv/settings/applicable_on_clock_in_col.html",
            context={"instance": self},
        )

    def applicable_on_clock_out_col(self):
        """
        This method for get custom column .
        """

        return render_template(
            path="cbv/settings/applicable_on_clock_out_col.html",
            context={"instance": self},
        )

    def get_shifts_display(self):
        """
        This method for get custom column .
        """

        return render_template(
            path="cbv/settings/grace_time_shift.html",
            context={"instance": self},
        )

    def clean(self):
        """
        This method is used to perform some custom validations
        """
        super().clean()
        if self.is_default:
            if GraceTime.objects.filter(is_default=True).exclude(id=self.id).exists():
                raise ValidationError(
                    _("There is already a default grace time that exists.")
                )

        allowed_time = self.allowed_time
        is_default = self.is_default
        exclude_default = not is_default

        if (
            GraceTime.objects.filter(allowed_time=allowed_time)
            .exclude(is_default=exclude_default)
            .exclude(id=self.id)
            .exists()
        ):
            raise ValidationError(
                {
                    "allowed_time": _(
                        "There is already an existing grace time with this allowed time."
                    )
                }
            )

    def save(self, *args, **kwargs):
        allowed_time = self.allowed_time
        hours, minutes, secs = allowed_time.split(":")

        hours_int = int(hours)
        minutes_int = int(minutes)
        secs_int = int(secs)

        hours_str = f"{hours_int:02d}"
        minutes_str = f"{minutes_int:02d}"
        secs_str = f"{secs_int:02d}"

        self.allowed_time = f"{hours_str}:{minutes_str}:{secs_str}"
        self.allowed_time_in_secs = hours_int * 3600 + minutes_int * 60 + secs_int
        super().save(*args, **kwargs)


class AttendanceGeneralSetting(HorillaModel):
    """
    AttendanceGeneralSettings
    """

    time_runner = models.BooleanField(default=True)
    enable_check_in = models.BooleanField(
        default=True,
        verbose_name=_("Enable Check in/Check out"),
        help_text=_(
            "Enabling this feature allows employees to record their attendance using the Check-In/Check-Out button."
        ),
    )
    enable_gps_tracking = models.BooleanField(
        default=False,
        verbose_name=_("Enable GPS Location Tracking"),
        help_text=_(
            "Capture employees' GPS coordinates and address during check-in and check-out."
        ),
    )
    require_gps_location = models.BooleanField(
        default=False,
        verbose_name=_("Require GPS Location"),
        help_text=_(
            "When enabled, check-in and check-out are blocked if browser or device GPS location is unavailable or denied."
        ),
    )
    company_id = models.ForeignKey(
        Company, on_delete=models.CASCADE, null=True, blank=True
    )
    objects = HorillaCompanyManager()

    def company_col(self):
        if self.company_id:
            return self.company_id.company
        else:
            return "All Company"

    def check_in_check_out_col(self):
        """
        This method for get custom coloumn .
        """

        return render_template(
            path="cbv/settings/check_in_check_out_col.html",
            context={"instance": self},
        )


class WorkRecords(models.Model):
    """
    WorkRecord Model
    """

    choices = [
        ("FDP", _("Present")),
        ("HDP", _("Half Day Present")),
        ("ABS", _("Absent")),
        ("HD", _("Holiday / Weekly Off")),
        ("CONF", _("Conflict")),
        ("DFT", _("Draft")),
    ]

    record_name = models.CharField(max_length=250, null=True, blank=True)
    work_record_type = models.CharField(max_length=10, null=True, choices=choices)
    employee_id = models.ForeignKey(
        Employee, on_delete=models.CASCADE, verbose_name=_("Employee")
    )
    date = models.DateField(null=True, blank=True)
    at_work = models.CharField(
        null=True,
        blank=True,
        validators=[
            validate_time_format,
        ],
        default="00:00",
        max_length=10,
    )  # 841
    min_hour = models.CharField(
        null=True,
        blank=True,
        validators=[
            validate_time_format,
        ],
        default="00:00",
        max_length=10,
    )
    at_work_second = models.IntegerField(null=True, blank=True, default=0)
    min_hour_second = models.IntegerField(null=True, blank=True, default=0)
    note = models.TextField(max_length=255)
    message = models.CharField(max_length=100, null=True, blank=True)
    is_attendance_record = models.BooleanField(default=False)
    attendance_id = models.ForeignKey(
        Attendance, on_delete=models.SET_NULL, blank=True, null=True
    )
    is_leave_record = models.BooleanField(default=False)
    if apps.is_installed("leave"):
        leave_request_id = models.ForeignKey(
            "leave.LeaveRequest",
            on_delete=models.SET_NULL,
            blank=True,
            null=True,
        )
    shift_id = models.ForeignKey(
        EmployeeShift, on_delete=models.SET_NULL, blank=True, null=True
    )
    day_percentage = models.FloatField(default=0)
    last_update = models.DateTimeField(null=True, blank=True)
    objects = HorillaCompanyManager("employee_id__employee_work_info__company_id")

    def title_message(self):
        title_message = self.message
        if title_message == "Leave":
            if apps.is_installed("leave"):
                title_message += f" | {self.leave_request_id.leave_type_id}"
        return title_message

    def save(self, *args, **kwargs):
        self.last_update = timezone.now()

        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if not 0.0 <= self.day_percentage <= 1.0:
            raise ValidationError(_("Day percentage must be between 0.0 and 1.0"))

    def __str__(self):
        return (
            self.record_name
            if self.record_name is not None
            else f"{self.work_record_type}-{self.date}-{self.employee_id}"
        )

    class Meta:
        verbose_name = _("Daily Work Status")
        verbose_name_plural = _("Daily Work Status")
        constraints = [
            models.UniqueConstraint(
                fields=["employee_id", "date"],
                name="unique_work_record_per_employee_per_date",
            )
        ]


class AttendanceConflictResolution(HorillaModel):
    """
    HR decision for days where an attendance record overlaps a leave/holiday/week-off.
    resolution="attendance" → the day counts as attendance (leave/holiday ignored in summary).
    resolution="leave"      → the day counts as leave/holiday (attendance ignored in summary).
    """

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="conflict_resolutions",
        verbose_name=_("Employee"),
    )
    date = models.DateField(verbose_name=_("Date"))
    resolution = models.CharField(
        max_length=20,
        choices=[
            ("full_present", _("Full Present")),
            ("half_present", _("Half Day")),
            ("half_absent", _("Half Absent")),
            ("partial_hours", _("Partial Hours")),
            ("absent", _("Absent")),
            ("paid_leave", _("Paid Leave")),
            ("unpaid_leave", _("Unpaid Leave")),
            ("holiday", _("Holiday")),
            ("week_off", _("Week Off")),
            # legacy values kept for existing records
            ("attendance", _("Count as Attendance")),
            ("leave", _("Count as Leave / Holiday")),
        ],
        verbose_name=_("Resolution"),
    )
    conflict_type = models.CharField(
        max_length=20,
        blank=True,
        default="",
        verbose_name=_("Conflict Type"),
    )
    objects = HorillaCompanyManager("employee_id__employee_work_info__company_id")

    class Meta:
        unique_together = [["employee_id", "date"]]
        verbose_name = _("Attendance Conflict Resolution")
        verbose_name_plural = _("Attendance Conflict Resolutions")

    def __str__(self):
        return f"{self.employee_id} — {self.date} → {self.resolution}"


class AttendanceSummaryHours(HorillaModel):
    """
    Stores computed (or HR-overridden) total worked seconds for an employee
    over a specific date range.  Created/updated on every summary load;
    is_manually_edited=True records are never overwritten by the auto-compute.
    """

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="summary_hours",
        verbose_name=_("Employee"),
    )
    from_date = models.DateField(verbose_name=_("From Date"))
    to_date = models.DateField(verbose_name=_("To Date"))
    hours_second = models.IntegerField(
        default=0,
        verbose_name=_("Hours (seconds)"),
    )
    is_manually_edited = models.BooleanField(
        default=False,
        verbose_name=_("Manually Edited"),
    )

    objects = HorillaCompanyManager("employee_id__employee_work_info__company_id")

    class Meta:
        unique_together = [["employee_id", "from_date", "to_date"]]
        verbose_name = _("Attendance Summary Hours")
        verbose_name_plural = _("Attendance Summary Hours")

    def __str__(self):
        h, m = self.hours_second // 3600, (self.hours_second % 3600) // 60
        return f"{self.employee_id} {self.from_date}–{self.to_date}: {h}h{m:02d}m"


class AttendanceSummaryOverride(HorillaModel):
    """
    A month's attendance totals, stated by HR instead of counted.

    Regularising day by day is the right tool for a handful of conflicts. It is
    the wrong one at month end, where what HR actually knows is "this person
    worked nineteen days, not three" -- a statement about the month, not about
    any particular date. Reconstructing that into per-day decisions is work
    nobody wants to do, and the per-day record it produces would be invented.

    So this stores the month as given. Each count is nullable, and null means
    "leave that one computed": correcting only ``absent`` is a normal thing to
    want, and blanking the rest would silently zero them.

    Separate from ``AttendanceSummaryHours`` rather than columns added to it.
    That row is written on every summary load, for every employee, whether or
    not anybody edited anything -- so its presence means nothing. Here the
    presence of a row IS the override, and its absence is the absence of one.

    An override also settles that employee's conflicts for the period: having
    stated the totals, there is nothing left to decide about the individual
    days, and payroll would otherwise stay blocked on conflicts the override
    was written to answer.
    """

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="summary_overrides",
        verbose_name=_("Employee"),
    )
    from_date = models.DateField(verbose_name=_("From Date"))
    to_date = models.DateField(verbose_name=_("To Date"))

    present = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Present"),
        help_text=_("Days present. Half days count as 0.5."),
    )
    paid_leave = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Paid Leave"),
    )
    unpaid_leave = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Unpaid Leave"),
    )
    absent = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Absent"),
    )

    note = models.CharField(
        max_length=255,
        blank=True,
        default="",
        verbose_name=_("Reason"),
        help_text=_("Why the counted figures were replaced."),
    )

    objects = HorillaCompanyManager("employee_id__employee_work_info__company_id")

    class Meta:
        unique_together = [["employee_id", "from_date", "to_date"]]
        verbose_name = _("Attendance Summary Override")
        verbose_name_plural = _("Attendance Summary Overrides")

    def __str__(self):
        return f"{self.employee_id} {self.from_date}–{self.to_date} (stated)"

    def applied_to(self, row):
        """
        Overlay this override on a computed summary row, in place.

        Only the counts that were given are replaced; the rest stay as counted.
        """
        for field in ("present", "paid_leave", "unpaid_leave", "absent"):
            value = getattr(self, field)
            if value is not None:
                row[field] = value

        # Stating the month answers the individual days it was written about.
        # Without this, payroll stays blocked on conflicts the override exists
        # precisely to settle.
        row["unresolved_conflicts"] = 0
        row["unresolved_conflict_dates"] = []
        row["summary_overridden"] = True

        # paid_days/unpaid_days are derived, so they have to follow.
        row["paid_days"] = (
            row.get("present", 0)
            + row.get("paid_leave", 0)
            + row.get("holiday", 0)
            + row.get("week_off", 0)
        )
        row["unpaid_days"] = row.get("absent", 0) + row.get("unpaid_leave", 0)
        row["working_days"] = (
            row.get("present", 0)
            + row.get("paid_leave", 0)
            + row.get("unpaid_leave", 0)
            + row.get("absent", 0)
        )
        return row


class AttendanceDailyHours(HorillaModel):
    """
    Per-employee per-date worked hours, editable inside the calendar modal.
    Created when a manager manually edits a single day's hours.
    When present with is_manually_edited=True, overrides the computed daily
    contribution in build_monthly_summary.
    """

    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="daily_hours",
        verbose_name=_("Employee"),
    )
    date = models.DateField(verbose_name=_("Date"))
    hours_second = models.IntegerField(default=0, verbose_name=_("Hours (seconds)"))
    is_manually_edited = models.BooleanField(
        default=False,
        verbose_name=_("Manually Edited"),
    )
    modified_at = models.DateTimeField(auto_now=True, verbose_name=_("Modified At"))

    objects = HorillaCompanyManager("employee_id__employee_work_info__company_id")

    class Meta:
        unique_together = [["employee_id", "date"]]
        verbose_name = _("Attendance Daily Hours")
        verbose_name_plural = _("Attendance Daily Hours")

    def __str__(self):
        h, m = self.hours_second // 3600, (self.hours_second % 3600) // 60
        return f"{self.employee_id} {self.date}: {h}h{m:02d}m"
