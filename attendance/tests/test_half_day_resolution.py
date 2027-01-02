"""
A regularised half day is half present and half absent.

The summary counted the present half and dropped the other, so the day came out
0.5 paid and 0.5 nowhere: paid days plus unpaid days fell short of the month and
the missing half was never taken off pay. A half day that came from the clock
already counted its other half as absent; this makes the regularised one agree.
"""

import datetime

from django.test import TestCase

from attendance.models import AttendanceConflictResolution
from attendance.views.summary import build_monthly_summary
from employee.models import Employee
from horilla.testkit import make_company, make_employee

WEDNESDAY = datetime.date(2026, 9, 2)


class HalfDayResolutionMixin:
    """setUp and _row(resolution) shared by the regularised-half-day test classes."""

    def setUp(self):
        company = make_company("Half Day Co")
        self.employee = make_employee(company=company, email="half@test.horilla")

    def _row(self, resolution):
        AttendanceConflictResolution.objects.filter(employee_id=self.employee).delete()
        AttendanceConflictResolution.objects.create(
            employee_id=self.employee, date=WEDNESDAY, resolution=resolution
        )
        rows, _total, _totals = build_monthly_summary(
            WEDNESDAY, WEDNESDAY, Employee.objects.filter(pk=self.employee.pk)
        )
        return rows[0]


class HalfDayLeaveNaturalMixin:
    """setUp and the leave / attendance / summary helpers for the half-day leave test classes."""

    def setUp(self):
        company = make_company("Natural Half Co")
        self.employee = make_employee(company=company, email="natural@test.horilla")

    def _leave(self, payment="paid", breakdown="second_half", name="Half Leave"):
        from leave.models import LeaveRequest, LeaveType

        leave_type = LeaveType.objects.create(name=name, payment=payment)
        # bulk_create: saving a half-day request fires a signal that overflows a column.
        return LeaveRequest.objects.bulk_create(
            [
                LeaveRequest(
                    employee_id=self.employee,
                    leave_type_id=leave_type,
                    start_date=WEDNESDAY,
                    end_date=WEDNESDAY,
                    start_date_breakdown=breakdown,
                    end_date_breakdown=breakdown,
                    requested_days=0.5,
                    description="Test",
                    status="approved",
                )
            ]
        )[0]

    def _attend(self, worked="04:00"):
        from attendance.models import Attendance
        from leave.models import LeaveRequest

        # Punch in the half that is not on leave, so it is not a clash.
        leave = LeaveRequest.objects.filter(employee_id=self.employee).first()
        if leave and leave.start_date_breakdown == "first_half":
            clock_in, clock_out = datetime.time(13, 0), datetime.time(18, 0)
        else:
            clock_in, clock_out = datetime.time(9, 0), datetime.time(13, 0)
        return Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=WEDNESDAY,
            attendance_clock_in_date=WEDNESDAY,
            attendance_clock_in=clock_in,
            attendance_clock_out_date=WEDNESDAY,
            attendance_clock_out=clock_out,
            attendance_worked_hour=worked,
            minimum_hour="08:00",
            attendance_validated=True,
        )

    def _row(self):
        rows, _total, _totals = build_monthly_summary(
            WEDNESDAY, WEDNESDAY, Employee.objects.filter(pk=self.employee.pk)
        )
        return rows[0]

    def _cell(self):
        from attendance.views.summary import _build_calendar_context

        context = _build_calendar_context(self.employee, WEDNESDAY, WEDNESDAY)
        cells = [
            c
            for m in context["months"]
            for w in m["weeks"]
            for c in w
            if c and c["status"] != "out_of_range"
        ]
        return cells[0]


class PopoverPanelMixin(HalfDayLeaveNaturalMixin):
    """Opens the day popover as an HR user."""

    def _panel(self):
        from django.urls import reverse

        from horilla.testkit import make_user

        if not getattr(self, "_hr_logged_in", False):
            user = make_user("hr-status", is_superuser=True)
            make_employee(
                company=self.employee.employee_work_info.company_id,
                email="hr@status.test",
                user=user,
            )
            self.client.force_login(user)
            self._hr_logged_in = True
        return self.client.get(
            reverse("attendance-monthly-summary-conflict-resolve"),
            {
                "employee_id": self.employee.pk,
                "date": WEDNESDAY.isoformat(),
                "from_date": WEDNESDAY.isoformat(),
                "to_date": WEDNESDAY.isoformat(),
            },
            HTTP_HX_REQUEST="true",
        ).content.decode()


class HalfDayResolutionTests(HalfDayResolutionMixin, TestCase):
    def test_a_half_day_is_half_present_and_half_paid_leave(self):
        row = self._row("half_present")
        self.assertEqual(row["present"], 0.5)
        self.assertEqual(row["paid_leave"], 0.5)
        self.assertEqual(row["absent"], 0)

    def test_a_full_day_has_nothing_absent(self):
        row = self._row("full_present")
        self.assertEqual(row["present"], 1.0)
        self.assertEqual(row["absent"], 0.0)


class HalfAbsentResolutionTests(HalfDayResolutionMixin, TestCase):
    """Half Absent: half the day absent, half present -- its own status, the same arithmetic."""

    def test_half_absent_is_half_present_and_half_absent(self):
        row = self._row("half_absent")
        self.assertEqual(row["present"], 0.5)
        self.assertEqual(row["absent"], 0.5)

    def test_it_is_a_choice_on_the_resolution_and_is_accepted_by_the_resolve_view(self):
        from django.urls import reverse

        from horilla.testkit import make_user

        user = make_user("hr-half", is_superuser=True)
        make_employee(
            company=self.employee.employee_work_info.company_id,
            email="hr@half.test",
            user=user,
        )
        self.client.force_login(user)
        response = self.client.post(
            reverse("attendance-monthly-summary-conflict-resolve"),
            {
                "employee_id": self.employee.pk,
                "date": WEDNESDAY.isoformat(),
                "from_date": WEDNESDAY.isoformat(),
                "to_date": WEDNESDAY.isoformat(),
                "resolution": "half_absent",
                "conflict_type": "",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        saved = AttendanceConflictResolution.objects.get(
            employee_id=self.employee, date=WEDNESDAY
        )
        self.assertEqual(saved.resolution, "half_absent")
        self.assertIn(
            "Half Absent", response.content.decode()
        )  # the calendar's legend / summary


class SplitDayTests(HalfDayResolutionMixin, TestCase):
    """A day cut in two: each half is present, absent, paid leave or unpaid leave."""

    def test_the_halves_are_parsed_and_anything_else_is_refused(self):
        from attendance.views.summary import parse_split

        self.assertEqual(parse_split("split:P+A"), ("P", "A"))
        self.assertEqual(parse_split("split:UL+PL"), ("UL", "PL"))
        for bad in ("split:P", "split:P+X", "split:P+A+A", "half_present", "", None):
            self.assertIsNone(parse_split(bad))

    def test_each_half_counts_half_a_day_in_its_own_bucket(self):
        for res, expected in {
            "split:P+A": {"present": 0.5, "absent": 0.5},
            "split:PL+A": {"paid_leave": 0.5, "absent": 0.5},
            "split:P+UL": {"present": 0.5, "unpaid_leave": 0.5},
            "split:PL+PL": {"paid_leave": 1.0},
        }.items():
            row = self._row(res)
            for bucket in ("present", "absent", "paid_leave", "unpaid_leave"):
                self.assertEqual(row[bucket], expected.get(bucket, 0.0), (res, bucket))

    def test_the_resolve_view_saves_a_valid_split_and_refuses_a_bad_one(self):
        from django.urls import reverse

        from horilla.testkit import make_user

        user = make_user("hr-split", is_superuser=True)
        make_employee(
            company=self.employee.employee_work_info.company_id,
            email="hr@split.test",
            user=user,
        )
        self.client.force_login(user)
        url = reverse("attendance-monthly-summary-conflict-resolve")

        def post(resolution):
            return self.client.post(
                url,
                {
                    "employee_id": self.employee.pk,
                    "date": WEDNESDAY.isoformat(),
                    "from_date": WEDNESDAY.isoformat(),
                    "to_date": WEDNESDAY.isoformat(),
                    "resolution": resolution,
                    "conflict_type": "",
                },
                HTTP_HX_REQUEST="true",
            )

        post("split:X+Q")
        self.assertFalse(
            AttendanceConflictResolution.objects.filter(
                employee_id=self.employee, date=WEDNESDAY
            ).exists()
        )
        post("split:P+UL")
        saved = AttendanceConflictResolution.objects.get(
            employee_id=self.employee, date=WEDNESDAY
        )
        self.assertEqual(saved.resolution, "split:P+UL")

    def test_a_split_with_a_present_half_counts_as_a_worked_day_for_payroll_overtime(
        self,
    ):
        """On a holiday, hours worked are holiday overtime, unless HR regularised the day as
        worked. A split with a present half is regularised as worked, in both payroll paths.
        """
        from attendance.models import Attendance
        from base.models import Holidays
        from payroll.methods.methods import hourly_computation
        from payroll.methods.payslip_calc import _classify_approved_overtime_seconds

        company = self.employee.employee_work_info.company_id
        Holidays.objects.create(
            name="Split Day Holiday",
            start_date=WEDNESDAY,
            end_date=WEDNESDAY,
            is_specific=False,
            company_id=company,
        )
        attendance = Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=WEDNESDAY,
            attendance_clock_in_date=WEDNESDAY,
            attendance_clock_in=datetime.time(9, 0),
            attendance_clock_out_date=WEDNESDAY,
            attendance_clock_out=datetime.time(18, 0),
            attendance_worked_hour="08:00",
            minimum_hour="00:00",
            attendance_validated=True,
        )
        Attendance.objects.filter(pk=attendance.pk).update(
            at_work_second=8 * 3600,
            overtime_second=3600,
            attendance_overtime_approve=True,
        )

        def paid_as(resolution):
            AttendanceConflictResolution.objects.filter(
                employee_id=self.employee
            ).delete()
            if resolution:
                AttendanceConflictResolution.objects.create(
                    employee_id=self.employee, date=WEDNESDAY, resolution=resolution
                )
            hourly = hourly_computation(self.employee, 3600, WEDNESDAY, WEDNESDAY)
            regular_ot, _week_off_ot, holiday_ot = _classify_approved_overtime_seconds(
                self.employee, WEDNESDAY, WEDNESDAY
            )
            return (
                hourly["regular_seconds"],
                hourly["ot_holiday_seconds"],
                regular_ot,
                holiday_ot,
            )

        holiday_only = (0, 8 * 3600, 0, 8 * 3600)  # all of it is holiday overtime
        worked_day = (7 * 3600, 0, 3600, 0)  # a normal day: 7h regular + 1h overtime
        self.assertEqual(paid_as(None), holiday_only)
        for resolution in ("split:A+P", "split:P+A", "split:PL+P", "split:P+UL"):
            with self.subTest(resolution=resolution):
                self.assertEqual(paid_as(resolution), worked_day)
        for resolution in ("split:A+UL", "split:PL+A", "split:PL+PL"):
            with self.subTest(resolution=resolution):
                self.assertEqual(paid_as(resolution), holiday_only)


class HalfDayLeaveNaturalTests(HalfDayLeaveNaturalMixin, TestCase):
    """Half-day leave with no regularisation: the rest of the day follows the attendance."""

    def test_half_leave_without_attendance_is_half_leave_and_half_absent(self):
        self._leave()
        row = self._row()
        self.assertEqual(
            (row["paid_leave"], row["present"], row["absent"]), (0.5, 0, 0.5)
        )

    def test_unpaid_half_leave_without_attendance_is_half_unpaid_and_half_absent(self):
        self._leave(payment="unpaid")
        row = self._row()
        self.assertEqual(
            (row["unpaid_leave"], row["present"], row["absent"]), (0.5, 0, 0.5)
        )

    def test_half_leave_with_attendance_is_half_leave_and_half_present_and_no_clash(
        self,
    ):
        self._leave()
        self._attend("04:00")  # the other half, worked: a full 8h would clash
        row = self._row()
        self.assertEqual(
            (row["paid_leave"], row["present"], row["absent"]), (0.5, 0.5, 0)
        )
        self.assertEqual(row["conflict_days"], 0)

    def test_half_leave_with_hours_too_short_leaves_the_other_half_absent(self):
        self._leave()
        self._attend("01:00")
        row = self._row()
        self.assertEqual(
            (row["paid_leave"], row["present"], row["absent"]), (0.5, 0, 0.5)
        )
        self.assertEqual(row["conflict_days"], 0)

    def test_half_paid_plus_half_unpaid_fills_the_day(self):
        self._leave(breakdown="first_half", name="Paid One")
        self._leave(payment="unpaid", breakdown="second_half", name="Unpaid One")
        row = self._row()
        self.assertEqual(
            (row["paid_leave"], row["unpaid_leave"], row["absent"]), (0.5, 0.5, 0)
        )

    def test_a_half_day_of_attendance_is_half_present_and_half_short_and_unpaid(self):
        self._attend("04:00")
        row = self._row()
        self.assertEqual(
            (row["present"], row["paid_leave"], row["absent"]), (0.5, 0, 0.5)
        )

    def test_calendar_shows_present_half_when_attendance_is_found(self):
        self._leave(breakdown="first_half")
        self._attend("04:00")  # the other half, worked: a full 8h would clash
        cell = self._cell()
        self.assertEqual(cell["status"], "split")
        self.assertEqual(cell["split_style"], "--h1:#93c5fd;--h2:#86efac")
        self.assertFalse(cell["is_conflict"])


class CalendarStripTests(HalfDayLeaveNaturalMixin, TestCase):
    """The strip above the calendar counts the halves too."""

    def _strip(self):
        from attendance.views.summary import _build_calendar_context

        return _build_calendar_context(self.employee, WEDNESDAY, WEDNESDAY)[
            "cal_summary"
        ]

    def test_split_day_halves_go_to_their_own_tiles(self):
        AttendanceConflictResolution.objects.create(
            employee_id=self.employee, date=WEDNESDAY, resolution="split:P+UL"
        )
        strip = self._strip()
        self.assertEqual(
            (strip["unpaid_leave"], strip["paid_leave"], strip["absent"]), (0.5, 0, 0)
        )

    def test_half_absent_is_half_present_and_half_absent_and_half_day_half_paid_leave(
        self,
    ):
        for resolution, bucket in (
            ("half_absent", "absent"),
            ("half_present", "paid_leave"),
        ):
            AttendanceConflictResolution.objects.filter(
                employee_id=self.employee
            ).delete()
            AttendanceConflictResolution.objects.create(
                employee_id=self.employee, date=WEDNESDAY, resolution=resolution
            )
            strip = self._strip()
            self.assertEqual((strip["present"], strip[bucket]), (0.5, 0.5))

    def test_the_chips_add_up_to_the_days(self):
        AttendanceConflictResolution.objects.create(
            employee_id=self.employee, date=WEDNESDAY, resolution="split:P+PL"
        )
        strip = self._strip()
        self.assertEqual(
            strip["present"]
            + strip["paid_leave"]
            + strip["unpaid_leave"]
            + strip["absent"],
            1,
        )

    def test_half_leave_without_attendance_counts_leave_and_absent_halves(self):
        self._leave()
        strip = self._strip()
        self.assertEqual((strip["paid_leave"], strip["absent"]), (0.5, 0.5))


class ShortHalfTests(HalfDayLeaveNaturalMixin, TestCase):
    """Half the shift or more, not all of it: half present and half short hours, as it happened."""

    def test_the_strip_counts_a_present_half_and_a_short_half(self):
        from attendance.views.summary import _build_calendar_context

        self._attend("04:30")
        strip = _build_calendar_context(self.employee, WEDNESDAY, WEDNESDAY)[
            "cal_summary"
        ]
        self.assertEqual(
            (strip["present"], strip["absent"], strip["paid_leave"]), (0.5, 0.5, 0)
        )

    def test_under_half_the_shift_is_still_a_short_day(self):
        self._attend("01:00")
        self.assertEqual(self._cell()["status"], "short")

    def test_an_existing_partial_hours_resolution_still_counts_as_before(self):
        self._attend("04:00")
        AttendanceConflictResolution.objects.create(
            employee_id=self.employee, date=WEDNESDAY, resolution="partial_hours"
        )
        row = self._row()
        # Present in proportion to the hours worked: 4h of an 8h day.
        self.assertEqual((row["present"], row["absent"]), (0.5, 0.5))


class StatusChoiceDefaultTests(PopoverPanelMixin, TestCase):
    """The status choice opens on what the day actually is."""

    def test_a_worked_day_opens_on_full_present(self):
        self._attend("08:00")
        self.assertIn('data-initial="full_present"', self._panel())

    def test_a_day_with_nothing_opens_on_absent(self):
        self.assertIn('data-initial="absent"', self._panel())

    def test_a_short_day_opens_on_absent(self):
        self._attend("01:00")
        self.assertIn('data-initial="absent"', self._panel())

    def test_a_clock_half_day_opens_on_a_split_of_present_and_unpaid(self):
        self._attend("04:30")
        html = self._panel()
        self.assertIn('data-initial="split"', html)
        self.assertIn('data-initial-a="P" data-initial-b="A"', html)

    def test_half_leave_opens_on_the_split_it_makes(self):
        self._leave(breakdown="second_half")
        html = self._panel()
        self.assertIn('data-initial="split"', html)
        self.assertIn('data-initial-a="A" data-initial-b="PL"', html)

    def test_a_saved_override_wins(self):
        self._attend("08:00")
        AttendanceConflictResolution.objects.create(
            employee_id=self.employee, date=WEDNESDAY, resolution="paid_leave"
        )
        self.assertIn('data-initial="paid_leave"', self._panel())

    def test_an_old_half_day_opens_as_present_plus_paid_leave(self):
        AttendanceConflictResolution.objects.create(
            employee_id=self.employee, date=WEDNESDAY, resolution="half_present"
        )
        html = self._panel()
        self.assertIn('data-initial="split"', html)
        self.assertIn('data-initial-a="P" data-initial-b="PL"', html)

    def test_an_old_half_absent_opens_as_present_plus_absent(self):
        AttendanceConflictResolution.objects.create(
            employee_id=self.employee, date=WEDNESDAY, resolution="half_absent"
        )
        html = self._panel()
        self.assertIn('data-initial="split"', html)
        self.assertIn('data-initial-a="P" data-initial-b="A"', html)


class DayHoursSaveTests(PopoverPanelMixin, TestCase):
    """Hours are always editable in the popover and saved by its one Save button."""

    def _hours(self, raw):
        from django.urls import reverse

        self._panel()  # logs the HR user in
        return self.client.post(
            reverse("attendance-monthly-summary-daily-hours-edit"),
            {
                "employee_id": self.employee.pk,
                "date": WEDNESDAY.isoformat(),
                "from_date": WEDNESDAY.isoformat(),
                "to_date": WEDNESDAY.isoformat(),
                "hours": raw,
                "computed_sec": "0",
                "panel": "1",
            },
            HTTP_HX_REQUEST="true",
        )

    def test_hours_up_to_24_are_saved(self):
        from attendance.models import AttendanceDailyHours

        for raw, seconds in (("8:30", 30600), ("16:00", 57600), ("24:00", 86400)):
            response = self._hours(raw)
            self.assertEqual(response.status_code, 200, raw)
            saved = AttendanceDailyHours.objects.get(
                employee_id=self.employee, date=WEDNESDAY
            )
            self.assertEqual(saved.hours_second, seconds)

    def test_more_than_24_hours_is_refused_and_nothing_is_saved(self):
        from attendance.models import AttendanceDailyHours

        for raw in ("24:01", "25:00", "30"):
            response = self._hours(raw)
            self.assertEqual(response.status_code, 400, raw)
            self.assertIn("24 hours", response.content.decode())
        self.assertFalse(
            AttendanceDailyHours.objects.filter(employee_id=self.employee).exists()
        )

    def test_unreadable_hours_are_refused(self):
        for raw in ("abc", "8:75", ""):
            self.assertEqual(self._hours(raw).status_code, 400, raw)


class UpcomingHalfLeaveTests(HalfDayLeaveNaturalMixin, TestCase):
    """A half-day leave still ahead counts its leave half; the rest is upcoming."""

    def setUp(self):
        super().setUp()
        day = datetime.date.today() + datetime.timedelta(days=3)
        while day.weekday() != 2:
            day += datetime.timedelta(days=1)
        self.day = day

    def _future_leave(self):
        from leave.models import LeaveRequest, LeaveType

        leave_type = LeaveType.objects.create(name="Future Half", payment="paid")
        LeaveRequest.objects.bulk_create(
            [
                LeaveRequest(
                    employee_id=self.employee,
                    leave_type_id=leave_type,
                    start_date=self.day,
                    end_date=self.day,
                    start_date_breakdown="second_half",
                    end_date_breakdown="second_half",
                    requested_days=0.5,
                    description="Test",
                    status="approved",
                )
            ]
        )

    def _strip(self, end=None):
        from attendance.views.summary import _build_calendar_context

        return _build_calendar_context(self.employee, self.day, end or self.day)[
            "cal_summary"
        ]

    def test_the_leave_half_counts_as_leave_and_the_rest_as_upcoming(self):
        self._future_leave()
        strip = self._strip()
        self.assertEqual(
            (strip["paid_leave"], strip["upcoming"], strip["absent"]), (0.5, 0.5, 0)
        )
