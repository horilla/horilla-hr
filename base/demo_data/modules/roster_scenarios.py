"""Roster demo scenarios.

Seeds the sparse shift roster with one named exception per employee, so each
resolution rule has a visible example: shift swaps, extra working days, days
off, drafts, overnight shifts, holiday and company-leave overrides, request
and rotation rows, a department-wide day off, and past days worked on a day
off with matching attendance. Every note starts with "Demo:".
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from django.apps import apps
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

PRECISE_PAYROLL_DOMAIN = "@precise-payroll-demo.horilla"
DEMO_NOTE = "Demo: "
SEARCH_WINDOW_DAYS = 45
OFFICE_START = time(9, 0)
OFFICE_END = time(17, 0)
OFFICE_MINIMUM = "08:00"
NIGHT_START = time(22, 0)
NIGHT_END = time(6, 0)
PUBLISH_SPAN_DAYS = 20
PLANNED_WEEKS = 4
PLANNED_STRIDE = 3
ROSTER_WEEKS_BACK = 3
ROSTER_WEEKS_AHEAD = 5


def _aware(day, clock):
    """
    A timezone-aware datetime from a date and a clock time.

    Parameters:
        day: the date.
        clock: the time as "HH:MM:SS".

    Returns:
        the aware datetime.
    """
    return timezone.make_aware(datetime.combine(day, time.fromisoformat(clock)))


GOLDEN_RATIO_STEP = 0.6180339887


def _spread(infos):
    """
    Order employees so that consecutive picks fall evenly through the name list.

    Parameters:
        infos: EmployeeWorkInformation rows.

    Returns:
        list of the same rows, reordered.
    """
    by_name = sorted(
        infos,
        key=lambda info: (
            info.employee_id.employee_first_name or "",
            info.employee_id.employee_last_name or "",
            info.pk,
        ),
    )
    order = sorted(
        range(len(by_name)), key=lambda index: (index * GOLDEN_RATIO_STEP) % 1
    )
    return [by_name[index] for index in order]


class _CompanySeeder:
    """
    Seeds the roster scenarios for the employees of one company.

    Each scenario takes the next unused employee, so no two scenarios share a
    person.
    """

    def __init__(self, infos, shifts, today):
        """
        Parameters:
            infos: EmployeeWorkInformation rows of the employees to use.
            shifts: every EmployeeShift, ordered by id.
            today: the date the scenarios are anchored to.
        """
        from base.models import EmployeeShiftSchedule

        self.all_infos = list(infos)
        self.pool = _spread(self.all_infos)
        self.shifts = shifts
        self.today = today
        self.this_week = today - timedelta(days=today.weekday())
        self.next_week = self.this_week + timedelta(days=7)
        self.last_week = self.this_week - timedelta(days=7)
        self.rows = 0
        self.attendance = 0
        self.skipped = []
        self.touched = {}
        self.scheduled = {}
        for shift_id, day in EmployeeShiftSchedule.objects.entire().values_list(
            "shift_id_id", "day__day"
        ):
            self.scheduled.setdefault(day, set()).add(shift_id)

    def take(self, label):
        """
        Hand out the next unused employee.

        Parameters:
            label: scenario name, recorded when the pool is empty.

        Returns:
            an EmployeeWorkInformation row, or None when none is left.
        """
        if not self.pool:
            self.skipped.append(label)
            return None
        return self.pool.pop(0)

    def take_with_day(self, label, start, end, kind, note, latest=False):
        """
        Hand out the first unused employee who has a day of the given kind.

        Parameters:
            label: scenario name, recorded when nobody qualifies.
            start: first date searched.
            end: last date searched.
            kind: "working", "week_off", "holiday" or "company_leave".
            note: the scenario note; a day already carrying it is reused.
            latest: when True, each search runs from the end backwards.

        Returns:
            (EmployeeWorkInformation, date), or (None, None).
        """
        for index, info in enumerate(self.pool):
            day = self.first_day(info, start, end, kind, note, latest)
            if day:
                self.pool.pop(index)
                return info, day
        self.skipped.append(f"{label}: nobody has a {kind} day")
        return None, None

    def alt_shift(self, info, day):
        """
        Pick a shift other than the employee's own that runs on a weekday.

        Parameters:
            info: the employee's EmployeeWorkInformation.
            day: the date the shift must be scheduled on.

        Returns:
            an EmployeeShift id, or None.
        """
        runs = self.scheduled.get(day.strftime("%A").lower(), set())
        for shift in self.shifts:
            if shift.pk != info.shift_id_id and shift.pk in runs:
                return shift.pk
        return None

    def put(
        self,
        info,
        day,
        *,
        shift=None,
        off=False,
        published=True,
        start=None,
        end=None,
        minimum=None,
        source="manual",
        note="",
        overwrite=True,
    ):
        """
        Write one roster row.

        Parameters:
            info: the employee's EmployeeWorkInformation.
            day: the date of the row.
            shift: EmployeeShift id; defaults to the employee's own shift.
            off: True for a day off.
            published: whether calculations count the row.
            start: custom start time.
            end: custom end time.
            minimum: custom minimum working hours as "HH:MM".
            source: "manual", "request" or "rotation".
            note: text shown on the row, prefixed with "Demo: ".
            overwrite: when False, an existing row for the day is kept.

        Returns:
            None. A row that exists and was not written by this seeder is never changed.
        """
        from base.models import Roster

        defaults = {
            "shift_id": None if off else (shift or info.shift_id_id),
            "department_id": info.department_id_id,
            "is_published": published,
            "is_off": off,
            "notes": DEMO_NOTE + note,
            "source": source,
            "start_time": start,
            "end_time": end,
            "minimum_working_hour": minimum,
        }
        manager = Roster.objects.entire()
        existing = manager.filter(employee_id=info.employee_id_id, date=day).first()
        if existing and not existing.notes.startswith(DEMO_NOTE):
            return
        if overwrite:
            _, created = manager.update_or_create(
                employee_id=info.employee_id_id, date=day, defaults=defaults
            )
        else:
            _, created = manager.get_or_create(
                employee_id=info.employee_id_id, date=day, defaults=defaults
            )
        if created:
            self.rows += 1
        if published:
            self.touched.setdefault(info.department_id_id, set()).add(
                info.employee_id_id
            )

    def resolved(self, info, start, end):
        """
        Resolve an employee over a range.

        Parameters:
            info: the employee's EmployeeWorkInformation.
            start: first date.
            end: last date.

        Returns:
            a ResolvedRoster.
        """
        from base.methods import resolve_days

        return resolve_days([info.employee_id_id], start, end)

    def remembered_day(self, info, note, start, end):
        """
        Find the day an earlier run already gave this scenario.

        Parameters:
            info: the employee's EmployeeWorkInformation.
            note: the scenario note, without the "Demo: " prefix.
            start: first date searched.
            end: last date searched.

        Returns:
            a date, or None.
        """
        from base.models import Roster

        return (
            Roster.objects.entire()
            .filter(
                employee_id=info.employee_id_id,
                notes=DEMO_NOTE + note,
                date__range=(start, end),
            )
            .values_list("date", flat=True)
            .first()
        )

    def first_day(self, info, start, end, kind, note, latest=False):
        """
        Find the first day in a range with a given kind.

        Parameters:
            info: the employee's EmployeeWorkInformation.
            start: first date searched.
            end: last date searched.
            kind: "working", "week_off", "holiday" or "company_leave".
            note: the scenario note; a day already carrying it is reused.
            latest: when True, search from the end of the range backwards.

        Returns:
            a date, or None.
        """
        remembered = self.remembered_day(info, note, start, end)
        if remembered:
            return remembered
        resolved = self.resolved(info, start, end)
        days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
        for day in reversed(days) if latest else days:
            found = resolved.day(info.employee_id_id, day)
            if found.kind == kind and found.source in ("default", kind):
                return day
        return None

    def nearest_day(self, info, kind, note):
        """
        Find the day closest to today with a given kind.

        Parameters:
            info: the employee's EmployeeWorkInformation.
            kind: "holiday" or "company_leave".
            note: the scenario note; a day already carrying it is reused.

        Returns:
            a date, or None.
        """
        window_start = self.today - timedelta(days=SEARCH_WINDOW_DAYS)
        window_end = self.today + timedelta(days=SEARCH_WINDOW_DAYS)
        remembered = self.remembered_day(info, note, window_start, window_end)
        if remembered:
            return remembered
        resolved = self.resolved(info, window_start, window_end)
        offsets = sorted(
            range(-SEARCH_WINDOW_DAYS, SEARCH_WINDOW_DAYS + 1),
            key=lambda offset: (abs(offset), offset),
        )
        for offset in offsets:
            day = self.today + timedelta(days=offset)
            if resolved.day(info.employee_id_id, day).kind == kind:
                return day
        return None

    def attend(self, info, day, clock_in, clock_out, out_date=None, worked="08:00"):
        """
        Write one attendance row that matches the roster.

        Parameters:
            info: the employee's EmployeeWorkInformation.
            day: the attendance date.
            clock_in: clock-in time as "HH:MM:SS".
            clock_out: clock-out time as "HH:MM:SS", or None to leave it open.
            out_date: the clock-out date when it differs from the day.
            worked: worked hours as "HH:MM".

        Returns:
            None. An attendance row that already exists for the day is never changed;
            a new row also gets the activity that worked hours are summed from.
        """
        from attendance.models import Attendance, AttendanceActivity
        from base.models import EmployeeShiftDay

        resolved = self.resolved(info, day, day).day(info.employee_id_id, day)
        day_row = (
            EmployeeShiftDay.objects.entire()
            .filter(day=day.strftime("%A").lower())
            .first()
        )
        closed = clock_out is not None
        _, created = Attendance.objects.entire().get_or_create(
            employee_id_id=info.employee_id_id,
            attendance_date=day,
            defaults={
                "shift_id_id": (
                    resolved.shift.pk if resolved.shift else info.shift_id_id
                ),
                "work_type_id_id": info.work_type_id_id,
                "attendance_day_id": day_row.pk if day_row else None,
                "attendance_clock_in": clock_in,
                "attendance_clock_in_date": day,
                "attendance_clock_out": clock_out,
                "attendance_clock_out_date": (out_date or day) if closed else None,
                "attendance_worked_hour": worked if closed else "00:00",
                "minimum_hour": resolved.min_hours,
                "attendance_validated": closed,
            },
        )
        if created:
            self.attendance += 1
            out_day = out_date or day
            AttendanceActivity.objects.create(
                employee_id_id=info.employee_id_id,
                attendance_date=day,
                shift_day_id=day_row.pk if day_row else None,
                in_datetime=_aware(day, clock_in),
                clock_in_date=day,
                clock_in=clock_in,
                out_datetime=_aware(out_day, clock_out) if closed else None,
                clock_out_date=out_day if closed else None,
                clock_out=clock_out,
            )

    def shift_swap(self):
        """A published week on another shift."""
        info = self.take("shift_swap")
        if not info:
            return
        for offset in range(5):
            day = self.next_week + timedelta(days=offset)
            alt = self.alt_shift(info, day)
            if alt:
                self.put(info, day, shift=alt, note="shift swap for the week")

    def week_off_worked(self):
        """A working row on a default week off, with custom times."""
        note = "working on a week off"
        info, day = self.take_with_day(
            "week_off_worked",
            self.next_week,
            self.next_week + timedelta(days=27),
            "week_off",
            note,
        )
        if info:
            self.put(
                info,
                day,
                start=OFFICE_START,
                end=OFFICE_END,
                minimum=OFFICE_MINIMUM,
                note=note,
            )

    def day_off(self):
        """A published day off in the middle of a working week."""
        info = self.take("day_off")
        if info:
            self.put(
                info,
                self.next_week + timedelta(days=2),
                off=True,
                note="day off on a working day",
            )

    def drafts(self):
        """Unpublished rows that calculations must ignore."""
        info = self.take("drafts")
        if not info:
            return
        thursday = self.next_week + timedelta(days=3)
        alt = self.alt_shift(info, thursday)
        if alt:
            self.put(
                info,
                thursday,
                shift=alt,
                published=False,
                note="draft swap, ignored until published",
            )
        self.put(
            info,
            self.next_week + timedelta(days=4),
            off=True,
            published=False,
            note="draft day off, ignored until published",
        )

    def overnight(self):
        """A published shift that runs past midnight."""
        info = self.take("overnight")
        if info:
            self.put(
                info,
                self.next_week + timedelta(days=1),
                start=NIGHT_START,
                end=NIGHT_END,
                minimum=OFFICE_MINIMUM,
                note="overnight shift",
            )

    def half_day(self):
        """A published half day with its own minimum hours."""
        info = self.take("half_day")
        if info:
            self.put(
                info,
                self.next_week + timedelta(days=4),
                start=OFFICE_START,
                end=time(13, 0),
                minimum="04:00",
                note="half day",
            )

    def holiday_working(self):
        """A working row on a holiday."""
        info = self.take("holiday_working")
        if not info:
            return
        note = "working on a holiday"
        day = self.nearest_day(info, "holiday", note)
        if day:
            self.put(
                info,
                day,
                start=OFFICE_START,
                end=OFFICE_END,
                minimum=OFFICE_MINIMUM,
                note=note,
            )
        else:
            self.skipped.append("holiday_working: no holiday in range")

    def holiday_off(self):
        """An off row on a holiday."""
        info = self.take("holiday_off")
        if not info:
            return
        note = "day off on a holiday"
        day = self.nearest_day(info, "holiday", note)
        if day:
            self.put(info, day, off=True, note=note)
        else:
            self.skipped.append("holiday_off: no holiday in range")

    def company_leave_working(self):
        """A working row on a company-leave day."""
        info = self.take("company_leave_working")
        if not info:
            return
        note = "working on a company leave day"
        day = self.nearest_day(info, "company_leave", note)
        if day:
            self.put(
                info,
                day,
                start=OFFICE_START,
                end=OFFICE_END,
                minimum=OFFICE_MINIMUM,
                note=note,
            )
        else:
            self.skipped.append("company_leave_working: no company leave in range")

    def long_off(self):
        """Seven consecutive days off, two weeks ahead."""
        info = self.take("long_off")
        if not info:
            return
        for offset in range(7):
            self.put(
                info,
                self.next_week + timedelta(days=14 + offset),
                off=True,
                note="long leave block",
            )

    def request_rows(self):
        """Rows written by an approved shift request."""
        info = self.take("request_rows")
        if not info:
            return
        for offset in range(3):
            day = self.next_week + timedelta(days=offset)
            alt = self.alt_shift(info, day)
            if alt:
                self.put(
                    info,
                    day,
                    shift=alt,
                    source="request",
                    note="approved shift request",
                )

    def rotation_rows(self):
        """Rows written by a rotating shift."""
        info = self.take("rotation_rows")
        if not info:
            return
        for offset in range(5):
            day = self.next_week + timedelta(days=offset)
            alt = self.alt_shift(info, day)
            if alt:
                self.put(info, day, shift=alt, source="rotation", note="rotating shift")

    def month_boundary(self):
        """Custom-time rows across a month end."""
        info = self.take("month_boundary")
        if not info:
            return
        month_end = (self.today.replace(day=28) + timedelta(days=4)).replace(
            day=1
        ) - timedelta(days=1)
        for offset in range(-1, 3):
            self.put(
                info,
                month_end + timedelta(days=offset),
                start=time(7, 0),
                end=time(15, 0),
                minimum=OFFICE_MINIMUM,
                note="early shift across the month end",
            )

    def department_day_off(self):
        """A day off for a whole department that keeps existing rows."""
        if not self.pool:
            self.skipped.append("department_day_off")
            return
        department_id = self.pool[0].department_id_id
        for info in self.all_infos:
            if info.department_id_id == department_id:
                self.put(
                    info,
                    self.next_week + timedelta(days=11),
                    off=True,
                    note="department off-site day",
                    overwrite=False,
                )

    def worked_on_week_off(self):
        """Past attendance on a default week off; eligible for compensatory leave."""
        info, day = self.take_with_day(
            "worked_on_week_off",
            self.last_week - timedelta(days=21),
            self.last_week + timedelta(days=6),
            "week_off",
            "worked on a week off",
            latest=True,
        )
        if info:
            self.attend(info, day, "09:00:00", "17:00:00")

    def worked_on_manual_off(self):
        """Past attendance on a manual day off; eligible for compensatory leave."""
        info = self.take("worked_on_manual_off")
        if not info:
            return
        day = self.last_week + timedelta(days=2)
        self.put(info, day, off=True, note="day off, worked anyway")
        self.attend(info, day, "09:00:00", "17:00:00")

    def worked_on_rostered_week_off(self):
        """Past attendance on a week off that has a working row; not eligible."""
        note = "working row on a week off, worked"
        info, day = self.take_with_day(
            "worked_on_rostered_week_off",
            self.last_week - timedelta(days=21),
            self.last_week + timedelta(days=6),
            "week_off",
            note,
            latest=True,
        )
        if info:
            self.put(
                info,
                day,
                start=OFFICE_START,
                end=OFFICE_END,
                minimum=OFFICE_MINIMUM,
                note=note,
            )
            self.attend(info, day, "09:00:00", "17:00:00")

    def overnight_closed(self):
        """Yesterday's overnight shift, clocked out this morning."""
        info = self.take("overnight_closed")
        if not info:
            return
        yesterday = self.today - timedelta(days=1)
        self.put(
            info,
            yesterday,
            start=NIGHT_START,
            end=NIGHT_END,
            minimum=OFFICE_MINIMUM,
            note="overnight shift, closed after midnight",
        )
        self.attend(
            info,
            yesterday,
            "22:03:00",
            "06:05:00",
            out_date=self.today,
            worked="08:02",
        )

    def overnight_open(self):
        """Yesterday's overnight shift, still clocked in."""
        info = self.take("overnight_open")
        if not info:
            return
        yesterday = self.today - timedelta(days=1)
        self.put(
            info,
            yesterday,
            start=NIGHT_START,
            end=NIGHT_END,
            minimum=OFFICE_MINIMUM,
            note="overnight shift, not clocked out",
        )
        self.attend(info, yesterday, "22:00:00", None)

    def published_roster(self):
        """
        A published row on every default working day of the window.

        Each row is on the employee's own shift, so results are unchanged,
        and days that already have a row are left as they are.
        """
        from base.methods import resolve_days
        from base.models import Roster

        first = self.this_week - timedelta(days=7 * ROSTER_WEEKS_BACK)
        last = self.this_week + timedelta(days=7 * ROSTER_WEEKS_AHEAD - 1)
        employee_ids = [info.employee_id_id for info in self.all_infos]
        manager = Roster.objects.entire()
        taken = set(
            manager.filter(
                employee_id__in=employee_ids, date__range=(first, last)
            ).values_list("employee_id", "date")
        )
        resolved = resolve_days(employee_ids, first, last)
        days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        rows = []
        for info in self.all_infos:
            employee_id = info.employee_id_id
            for day in days:
                if (employee_id, day) in taken:
                    continue
                planned = resolved.day(employee_id, day)
                if planned.kind != "working" or planned.source != "default":
                    continue
                if planned.shift is None:
                    continue
                rows.append(
                    Roster(
                        employee_id=employee_id,
                        date=day,
                        shift_id=planned.shift.pk,
                        department_id=info.department_id_id,
                        is_published=True,
                        notes=DEMO_NOTE + "published roster",
                        source="manual",
                    )
                )
        manager.bulk_create(rows, batch_size=1000, ignore_conflicts=True)
        self.rows += len(rows)

    def planned_changes(self):
        """
        A planned shift change or day off for one employee in three, each week.

        Only future working days with no roster row are used, so the rest of
        the roster stays on the default shifts.
        """
        by_name = sorted(
            self.all_infos,
            key=lambda info: (
                info.employee_id.employee_first_name or "",
                info.employee_id.employee_last_name or "",
                info.pk,
            ),
        )
        last_day = self.this_week + timedelta(days=7 * PLANNED_WEEKS - 1)
        for rank, info in enumerate(by_name):
            if rank % PLANNED_STRIDE:
                continue
            resolved = self.resolved(info, self.this_week, last_day)
            employee_id = info.employee_id_id
            for week in range(PLANNED_WEEKS):
                day = self.this_week + timedelta(days=7 * week + (rank + week) % 5)
                planned = resolved.day(employee_id, day)
                if (
                    day <= self.today
                    or planned.kind != "working"
                    or planned.source != "default"
                ):
                    continue
                if (rank // PLANNED_STRIDE + week) % 4 == 3:
                    self.put(
                        info, day, off=True, overwrite=False, note="planned day off"
                    )
                    continue
                alt = self.alt_shift(info, day)
                if alt:
                    self.put(
                        info,
                        day,
                        shift=alt,
                        overwrite=False,
                        note="planned shift change",
                    )

    def log_publishes(self):
        """
        Record one publish log per department that has published rows.

        Returns:
            the number of logs created.
        """
        from base.models import RosterPublishLog

        created_count = 0
        for department_id, employee_ids in self.touched.items():
            _, created = RosterPublishLog.objects.get_or_create(
                department_id=department_id,
                from_date=self.next_week,
                to_date=self.next_week + timedelta(days=PUBLISH_SPAN_DAYS),
                defaults={
                    "published_by_id": min(employee_ids),
                    "total_employees": len(employee_ids),
                },
            )
            created_count += int(created)
        return created_count

    def run(self):
        """
        Seed every scenario.

        Returns:
            dict with rows, attendance, publish_logs and skipped.
        """
        for scenario in (
            self.shift_swap,
            self.week_off_worked,
            self.day_off,
            self.drafts,
            self.overnight,
            self.half_day,
            self.holiday_working,
            self.holiday_off,
            self.company_leave_working,
            self.long_off,
            self.request_rows,
            self.rotation_rows,
            self.month_boundary,
            self.worked_on_week_off,
            self.worked_on_manual_off,
            self.worked_on_rostered_week_off,
            self.overnight_closed,
            self.overnight_open,
            self.department_day_off,
            self.planned_changes,
            self.published_roster,
        ):
            scenario()
        return {
            "rows": self.rows,
            "attendance": self.attendance,
            "publish_logs": self.log_publishes(),
            "skipped": self.skipped,
        }


def seed_company_roster(infos, today=None):
    """
    Seed the roster scenarios for the employees of one company.

    Parameters:
        infos: EmployeeWorkInformation rows of the employees to use.
        today: the date the scenarios are anchored to; defaults to today.

    Returns:
        dict with rows, attendance, publish_logs and skipped.
    """
    from base.models import EmployeeShift

    shifts = list(EmployeeShift.objects.entire().order_by("id"))
    if not shifts:
        return {"rows": 0, "attendance": 0, "publish_logs": 0, "skipped": []}
    return _CompanySeeder(infos, shifts, today or date.today()).run()


@transaction.atomic
def backfill_roster_scenarios(today: date | None = None) -> dict:
    """
    Seed the roster scenarios for every company.

    Superusers and the precise-payroll demo employees are left out, so the
    scenarios never disturb the admin's own schedule or the payroll
    reconciliation.

    Parameters:
        today: the date the scenarios are anchored to; defaults to today.

    Returns:
        dict with rows, attendance, publish_logs and skipped, summed over
        companies.
    """
    today = today or date.today()
    total = {"rows": 0, "attendance": 0, "publish_logs": 0, "skipped": []}
    if not (apps.is_installed("base") and apps.is_installed("employee")):
        return total

    from base.models import Company
    from employee.models import EmployeeWorkInformation

    for company in Company.objects.order_by("id"):
        infos = (
            EmployeeWorkInformation.objects.entire()
            .filter(
                company_id=company,
                employee_id__is_active=True,
                employee_id__employee_user_id__is_superuser=False,
                shift_id__isnull=False,
                department_id__isnull=False,
            )
            .exclude(employee_id__email__endswith=PRECISE_PAYROLL_DOMAIN)
            .select_related("employee_id")
            .order_by("employee_id")
        )
        outcome = seed_company_roster(infos, today)
        for key in ("rows", "attendance", "publish_logs"):
            total[key] += outcome[key]
        total["skipped"].extend(outcome["skipped"])

    logger.info("Roster scenarios seeded: %s", total)
    return total
