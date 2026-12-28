"""A shift and its weekly schedule, created and edited together in one form."""

from django import forms
from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from base.models import (
    Company,
    EmployeeShift,
    EmployeeShiftDay,
    EmployeeShiftSchedule,
    validate_time_format,
)
from horilla.company_scope import companies_to_choose, other_companies

WEEK = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WORKDAYS = WEEK[:5]
DEFAULT_ROW = {
    "days": WORKDAYS,
    "start_time": "09:00",
    "end_time": "18:00",
    "minimum_working_hour": "08:15",
    "is_night_shift": False,
    "auto_out": False,
    "auto_time": "",
}


def ordered_days():
    """
    The weekdays in the order of the week.

    Returns:
        list of EmployeeShiftDay, Monday first.
    """
    rank = {name: index for index, name in enumerate(WEEK)}
    return sorted(EmployeeShiftDay.objects.all(), key=lambda day: rank.get(day.day, 7))


def _clock(value):
    return value.strftime("%H:%M") if value else ""


def rows_from(shift, days):
    """
    The schedule of a shift as rows: days that share their timings share a row.

    Parameters:
        shift: an EmployeeShift.
        days: the ordered EmployeeShiftDay list.

    Returns:
        list of row dicts, in the order of the first day of each.
    """
    rank = {day.pk: index for index, day in enumerate(days)}
    grouped = {}
    for schedule in EmployeeShiftSchedule.objects.filter(shift_id=shift).select_related(
        "day"
    ):
        key = (
            _clock(schedule.start_time),
            _clock(schedule.end_time),
            schedule.minimum_working_hour,
            schedule.is_night_shift,
            schedule.is_auto_punch_out_enabled,
            _clock(schedule.auto_punch_out_time),
        )
        grouped.setdefault(key, []).append(str(schedule.day_id))
    rows = []
    for index, (key, ids) in enumerate(
        sorted(
            grouped.items(), key=lambda item: min(rank.get(int(i), 7) for i in item[1])
        )
    ):
        rows.append(
            {
                "id": index,
                "days": sorted(ids, key=lambda pk: rank.get(int(pk), 7)),
                "start_time": key[0],
                "end_time": key[1],
                "minimum_working_hour": key[2],
                "is_night_shift": key[3],
                "auto_out": key[4],
                "auto_time": key[5],
                "errors": [],
            }
        )
    return rows


class ShiftWizardForm(forms.Form):
    """
    The shift's own details and its schedule rows, posted as repeated row fields.

    Each row is posted as row_ids plus row-<id>-days, -start_time, -end_time,
    -minimum_working_hour, -is_night_shift, -auto_out and -auto_time.
    """

    employee_shift = forms.CharField(max_length=50, label=_("Employee Shift"))
    company_id = forms.ModelMultipleChoiceField(
        queryset=Company.objects.none(), required=False, label=_("Company")
    )

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        if instance is not None:
            kwargs["initial"] = {
                "employee_shift": instance.employee_shift,
                "company_id": list(instance.company_id.values_list("pk", flat=True)),
                "grace_time_id": getattr(instance, "grace_time_id_id", None),
                **(kwargs.get("initial") or {}),
            }
        super().__init__(*args, **kwargs)
        self.days = ordered_days()
        self.fields["company_id"].queryset = companies_to_choose()
        if apps.is_installed("attendance"):
            from attendance.models import GraceTime

            self.fields["grace_time_id"] = forms.ModelChoiceField(
                queryset=GraceTime.objects.all(), required=False, label=_("Grace Time")
            )
        self.has_attendance = apps.is_installed("attendance")
        self.rows = self._rows()

    @property
    def blank_row(self):
        """
        An empty row for the template new rows are cloned from.

        Returns:
            dict.
        """
        return {**DEFAULT_ROW, "id": "__ID__", "days": [], "errors": []}

    def _default_row(self):
        wanted = {name for name in DEFAULT_ROW["days"]}
        return {
            **DEFAULT_ROW,
            "id": 0,
            "days": [str(day.pk) for day in self.days if day.day in wanted],
            "errors": [],
        }

    def _rows(self):
        if not self.is_bound:
            if self.instance is not None:
                found = rows_from(self.instance, self.days)
                if found:
                    return found
            return [self._default_row()]
        rows = []
        for raw in self.data.getlist("row_ids"):
            if not str(raw).isdigit():
                continue
            prefix = f"row-{raw}-"
            rows.append(
                {
                    "id": int(raw),
                    "days": self.data.getlist(prefix + "days"),
                    "start_time": self.data.get(prefix + "start_time", "").strip(),
                    "end_time": self.data.get(prefix + "end_time", "").strip(),
                    "minimum_working_hour": self.data.get(
                        prefix + "minimum_working_hour", ""
                    ).strip(),
                    "is_night_shift": bool(self.data.get(prefix + "is_night_shift")),
                    "auto_out": bool(self.data.get(prefix + "auto_out")),
                    "auto_time": self.data.get(prefix + "auto_time", "").strip(),
                    "errors": [],
                }
            )
        return rows

    @staticmethod
    def _time(value):
        if not value:
            return None
        try:
            return forms.TimeField().clean(value)
        except ValidationError:
            return None

    def _check_row(self, row, known, seen):
        """
        Validate one row, adding to its errors and parsing its times.
        """
        problems = row["errors"]
        ids = [pk for pk in row["days"] if pk in known]
        if not ids:
            problems.append(_("Choose at least one day."))
        for pk in ids:
            if pk in seen:
                problems.append(
                    _("%(day)s is already in another schedule.") % {"day": known[pk]}
                )
            seen.add(pk)
        row["day_ids"] = [int(pk) for pk in ids]
        row["start"] = self._time(row["start_time"])
        row["end"] = self._time(row["end_time"])
        # a shift that ends before it starts runs into the next day, whatever was posted
        row["is_night_shift"] = bool(
            row["start"] and row["end"] and row["end"] < row["start"]
        )
        if row["start"] is None or row["end"] is None:
            problems.append(_("Enter a start and an end time."))
        elif row["start"] == row["end"]:
            problems.append(_("The start and end time cannot be the same."))
        try:
            validate_time_format(row["minimum_working_hour"])
        except (ValidationError, AttributeError):
            problems.append(_("Minimum working hours must look like 08:15."))
        row["auto"] = None
        if self.has_attendance and row["auto_out"]:
            row["auto"] = self._time(row["auto_time"])
            if row["auto"] is None:
                problems.append(_("Enter the automatic check out time."))
            elif row["end"] and row["auto"] < row["end"] and not row["is_night_shift"]:
                problems.append(
                    _("Automatic check out cannot be earlier than the end time.")
                )

    def clean(self):
        cleaned = super().clean()
        known = {str(day.pk): day for day in self.days}
        if not self.rows:
            raise ValidationError(_("Add at least one schedule for the shift."))
        seen = set()
        for row in self.rows:
            self._check_row(row, known, seen)
        if any(row["errors"] for row in self.rows):
            raise ValidationError(_("Some schedules need attention."))
        return cleaned

    @transaction.atomic
    def save(self):
        """
        Create or update the shift and replace its schedule with the rows.

        Returns:
            the EmployeeShift.
        """
        cleaned = self.cleaned_data
        shift = self.instance or EmployeeShift()
        shift.employee_shift = cleaned["employee_shift"].strip()
        if self.has_attendance:
            shift.grace_time_id = cleaned.get("grace_time_id")
        shift.save()
        companies = cleaned.get("company_id") or []
        companies = [*companies, *Company.objects.filter(pk__in=other_companies(shift))]
        shift.company_id.set(companies)

        wanted = {}
        for row in self.rows:
            for pk in row["day_ids"]:
                wanted[pk] = row
        existing = {
            schedule.day_id: schedule
            for schedule in EmployeeShiftSchedule.objects.filter(shift_id=shift)
        }
        for pk, schedule in existing.items():
            if pk not in wanted:
                schedule.delete()
        for pk, row in wanted.items():
            schedule = existing.get(pk) or EmployeeShiftSchedule(
                shift_id=shift, day_id=pk
            )
            schedule.start_time = row["start"]
            schedule.end_time = row["end"]
            schedule.minimum_working_hour = row["minimum_working_hour"]
            schedule.is_night_shift = row["is_night_shift"]
            if self.has_attendance:
                schedule.is_auto_punch_out_enabled = bool(
                    row["auto_out"] and row["auto"]
                )
                schedule.auto_punch_out_time = row["auto"] if row["auto_out"] else None
            schedule.save()
            schedule.company_id.set(companies)
        return shift
