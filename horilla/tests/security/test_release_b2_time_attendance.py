"""Attendance dashboards: whose day a person is shown.

A manager sees the people who report to them, an ordinary employee only
themselves, and the view permission shows all. Every refusal has a control.
"""

import datetime

from django.contrib.auth.models import Permission
from django.db.models import Sum
from rest_framework.test import APIClient

from attendance.models import (
    Attendance,
    AttendanceLateComeEarlyOut,
    AttendanceOverTime,
)
from base.models import Department
from employee.models import EmployeeWorkInformation
from horilla.testkit.factories import make_attendance, make_shift
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()


class AttendanceCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.department = Department.objects.create(department="Shared Dept")
        cls.department.company_id.add(cls.company_a)
        EmployeeWorkInformation.objects.filter(
            employee_id__in=[cls.report, cls.colleague, cls.employee]
        ).update(department_id=cls.department)
        cls.days = {}
        for person in (cls.report, cls.colleague):
            day = make_attendance(employee=person, attendance_date=TODAY)
            cls.days[person.pk] = day
            for kind in ("early_out", "late_come"):
                AttendanceLateComeEarlyOut(attendance_id=day, type=kind).save()

    def page(self, persona, url, **params):
        return self.client_as(persona).get(url, params, **self.HTMX)

    def api(self, persona, url):
        client = APIClient()
        client.force_authenticate(user=self.users[persona])
        return client.get(url)


class OnBreakTests(AttendanceCase):
    def people(self, persona, url, key):
        rows = self.page(persona, url).context[key]
        return {row.employee_id_id for row in rows}

    def check(self, url, key):
        report, colleague = self.report.pk, self.colleague.pk
        self.assertEqual(self.people("employee", url, key), set())
        self.assertEqual(self.people("colleague", url, key), {colleague})
        self.assertEqual(self.people("manager_of_one", url, key), {report})
        self.assertEqual(self.people("hr_manager", url, key), {report, colleague})

    def test_the_tile_lists_the_people_in_scope(self):
        self.check("/attendance/on-break-employees/", "on_break")

    def test_the_list_shows_the_people_in_scope(self):
        self.check("/attendance/dashboard-on-break/", "queryset")


class HoursAndIdsTests(AttendanceCase):
    def test_the_hours_chart_adds_up_the_people_in_scope(self):
        def worked(persona):
            data = self.page(persona, "/attendance/pending-hours/").json()["data"]
            return round(sum(data["datasets"][1]["data"]), 2)

        def expected(*people):
            total = AttendanceOverTime.objects.filter(employee_id__in=people)
            seconds = total.aggregate(total=Sum("hour_account_second"))["total"]
            return round((seconds or 0) / 3600, 2)

        self.assertGreater(expected(self.report), 0)
        self.assertEqual(worked("employee"), 0)
        self.assertEqual(worked("manager_of_one"), expected(self.report))
        self.assertEqual(worked("hr_manager"), expected(self.report, self.colleague))

    def test_the_ids_of_the_filter_are_in_scope(self):
        def ids(persona):
            url = "/attendance/employee-widget-filter/"
            return set(self.page(persona, url).json()["ids"])

        report, colleague = (
            self.days[person.pk].pk for person in (self.report, self.colleague)
        )
        self.assertEqual(ids("employee"), set())
        self.assertEqual(ids("manager_of_one"), {report})
        self.assertEqual(ids("hr_manager"), {report, colleague})


class PresenceTests(AttendanceCase):
    def people(self, persona, url):
        page = self.page(persona, url)
        rows = (page.context or {}).get("queryset")
        return None if rows is None else {row.pk for row in rows}

    def test_who_is_not_in_yet(self):
        url = "/attendance/not-in-yet/"
        Attendance.objects.filter(employee_id=self.report).update(
            attendance_date=TODAY - datetime.timedelta(days=1)
        )
        self.assertEqual(self.people("manager_of_one", url), {self.report.pk})
        self.assertIsNone(self.people("employee", url))
        everybody = self.people("hr_manager", url)
        self.assertIn(self.report.pk, everybody)
        self.assertIn(self.employee.pk, everybody)

    def test_who_is_still_in(self):
        url = "/attendance/not-out-yet/"
        Attendance.objects.update(
            attendance_clock_out=None, attendance_clock_out_date=None
        )
        self.assertEqual(self.people("manager_of_one", url), {self.report.pk})
        self.assertIsNone(self.people("employee", url))
        self.assertEqual(
            self.people("hr_manager", url), {self.report.pk, self.colleague.pk}
        )

    def test_a_manager_with_the_attendance_permission_sees_everybody(self):
        self.manager_user.user_permissions.set(
            Permission.objects.filter(codename="view_attendance")
        )
        seen = self.people("manager_of_one", "/attendance/not-in-yet/")
        self.assertIn(self.employee.pk, seen)

    def test_the_api_counts_the_people_it_lists(self):
        url = "/api/attendance/offline-employees/count/"
        Attendance.objects.filter(employee_id=self.report).update(
            attendance_date=TODAY - datetime.timedelta(days=1)
        )
        self.assertEqual(self.api("employee", url).status_code, 403)
        self.assertEqual(self.api("manager_of_one", url).json(), {"count": 1})
        self.assertGreater(self.api("hr_manager", url).json()["count"], 1)


class TodayAttendanceApiTests(AttendanceCase):
    def test_the_share_is_of_the_people_in_scope(self):
        def share(persona, prefix="/api/"):
            response = self.api(persona, f"{prefix}attendance/today-attendance/")
            self.assertEqual(response.status_code, 200, persona)
            return float(response.json()["marked_attendances_ratio"])

        self.assertEqual(share("employee"), 0)
        self.assertEqual(share("colleague"), 100)
        # the manager did not come in, the one report did
        self.assertEqual(share("manager_of_one"), 50)
        self.assertEqual(share("manager_of_one", "/api/v1/"), 50)
        self.assertLess(0, share("hr_manager"))
        self.assertLess(share("hr_manager"), 50)


class ShiftHelperTests(AttendanceCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift = make_shift("Night Watch")
        EmployeeWorkInformation.objects.filter(
            employee_id__in=[cls.report, cls.colleague]
        ).update(shift_id=cls.shift)

    def test_the_shift_of_an_employee_is_given_in_scope_only(self):
        def shift(persona, employee):
            url = "/attendance/get-employee-shift/"
            return self.page(persona, url, employee_id=employee.pk).json()["shift_id"]

        self.assertEqual(shift("employee", self.colleague), "")
        self.assertEqual(shift("manager_of_one", self.colleague), "")
        self.assertEqual(shift("colleague", self.colleague), self.shift.pk)
        self.assertEqual(shift("manager_of_one", self.report), self.shift.pk)
        self.assertEqual(shift("hr_manager", self.colleague), self.shift.pk)

    def test_the_form_fragments_offer_the_people_in_scope(self):
        def offered(persona, url):
            page = self.page(persona, url)
            field = page.context["form"].fields["employee_id"]
            return set(field.queryset.values_list("pk", flat=True))

        for url in (
            "/attendance/update-fields-based-shift/",
            "/attendance/update-worked-hour-field/",
        ):
            self.assertEqual(offered("employee", url), {self.employee.pk}, url)
            self.assertEqual(
                offered("manager_of_one", url), {self.manager.pk, self.report.pk}, url
            )
            self.assertIn(self.colleague.pk, offered("hr_manager", url), url)

    def test_the_request_form_names_only_people_in_scope(self):
        url = "/attendance/request-new-attendance/"

        def offered(persona, employee):
            page = self.page(persona, url, emp_id=employee.pk)
            field = page.context["form"].fields["employee_id"]
            return set(field.queryset.values_list("pk", flat=True))

        self.assertNotIn(self.colleague.pk, offered("employee", self.colleague))
        self.assertNotIn(self.colleague.pk, offered("manager_of_one", self.colleague))
        self.assertEqual(offered("manager_of_one", self.report), {self.report.pk})
        self.assertEqual(offered("hr_manager", self.colleague), {self.colleague.pk})


class AttendanceRulePageTests(AttendanceCase):
    url = "/attendance/attendance-rule-view/"

    def test_the_settings_page_opens_for_those_who_have_it_in_the_menu(self):
        def opened(persona):
            page = self.client_as(persona).get(self.url)
            return b"attendance_general_setting" in page.content or bool(
                (page.context or {}).get("attendance_general_settings")
            )

        self.assertFalse(opened("employee"))
        self.assertFalse(opened("manager_of_one"))
        self.assertTrue(opened("hr_manager"))
