"""Attendance dashboards: whose day a person is shown.

A manager sees the people who report to them, an ordinary employee only
themselves, and the view permission shows all. Every refusal has a control.
"""

import datetime

from django.contrib.auth.models import Permission
from django.db.models import Sum
from rest_framework.test import APIClient

from attendance.models import Attendance, AttendanceLateComeEarlyOut, AttendanceOverTime
from base.models import DefaultExportPermission, Department
from base.tests.test_shift_resolver import make_row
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
        page = self.page("hr_manager", "/attendance/get-employee-shift/", employee_id=0)
        self.assertEqual(page.json(), {"shift_id": ""})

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

    def test_the_working_day_is_answered_for_people_in_scope_only(self):
        """
        The minimum hour is 00:00 on a day the employee does not work. For
        anybody outside the caller's scope the answer is the one without an
        employee.
        """
        day = TODAY - datetime.timedelta(days=7)
        for person in (self.report, self.colleague):
            make_row(person, day, is_off=True)

        def answer(persona, employee=None):
            params = {"shift_id": self.shift.pk, "attendance_date": day.isoformat()}
            if employee:
                params["employee_id"] = getattr(employee, "pk", employee)
            url = "/attendance/get-shift-based-fields/"
            values = self.page(persona, url, **params).json()
            url = "/attendance/update-fields-based-shift/"
            found = [values]
            for target in ("attendanceRequest", "attendanceUpdate", "bulk"):
                page = self.client_as(persona).get(
                    url, params, HTTP_HX_REQUEST="true", HTTP_HX_TARGET=target
                )
                self.assertEqual(page.status_code, 200)
                initial = page.context["form"].initial
                person = initial["employee_id"]
                if person is not None and target == "bulk":
                    person = set(person.values_list("pk", flat=True))
                found.append((initial["minimum_hour"], person))
            return found

        nobody = answer("employee")
        self.assertEqual(nobody[0]["minimum_hour"], "08:00")
        self.assertEqual(nobody[1:], [("08:00", None)] * 3)
        for persona, other in (
            ("employee", self.colleague),
            ("manager_of_one", self.colleague),
            ("employee", 99999999),
            ("hr_manager", 99999999),
        ):
            self.assertEqual(answer(persona, other), nobody, (persona, other))
        for persona, person in (
            ("colleague", self.colleague),
            ("manager_of_one", self.report),
            ("hr_manager", self.colleague),
        ):
            found = answer(persona, person)
            self.assertEqual(found[0]["minimum_hour"], "00:00", persona)
            self.assertEqual(found[1:3], [("00:00", person)] * 2, persona)
            self.assertEqual(found[3][1], {person.pk}, persona)

    def test_the_summary_filter_names_only_people_in_scope(self):
        def named(persona):
            page = self.client_as(persona).get(
                "/attendance/monthly-summary/",
                {"employee_id": [self.report.pk, self.colleague.pk]},
            )
            return set(page.context["selected_employees"])

        self.assertEqual(named("manager_of_one"), {self.report})
        self.assertEqual(named("hr_manager"), {self.report, self.colleague})

    def test_the_request_form_names_only_people_in_scope(self):
        def offered(persona):
            return set(
                self.page(persona, "/attendance/punch-fix-multiple/").context["people"]
            )

        self.assertEqual(offered("employee"), {self.employee})
        self.assertEqual(offered("manager_of_one"), {self.manager, self.report})
        self.assertLessEqual({self.report, self.colleague}, offered("hr_manager"))

        def opened(persona, employee):
            url = "/attendance/request-new-attendance/"
            return self.page(persona, url, employee=employee.pk).context["employee"]

        # somebody out of scope is not opened: the editor shows the own day instead
        self.assertEqual(opened("employee", self.colleague), self.employee)
        self.assertEqual(opened("manager_of_one", self.colleague), self.manager)
        self.assertEqual(opened("manager_of_one", self.report), self.report)
        self.assertEqual(opened("hr_manager", self.colleague), self.colleague)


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


class ExportSwitchTests(AttendanceCase):
    """With default export access switched off, an export needs its permission."""

    page_url = "/attendance/monthly-summary/"
    routes = {
        "/attendance/monthly-summary/export/": "export_attendance",
        "/attendance/work-record-export/": "export_workrecords",
    }

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.users["employee"].user_permissions.set(
            Permission.objects.filter(
                content_type__app_label="attendance",
                codename__in=["view_attendance", "view_workrecords"],
            )
        )

    def switch(self, on):
        DefaultExportPermission.objects.update(is_enabled=on)
        for company in (None, self.company_a):
            DefaultExportPermission.objects.update_or_create(
                company_id=company, defaults={"is_enabled": on}
            )

    def allow(self, *codenames):
        user = type(self.users["employee"]).objects.get(pk=self.users["employee"].pk)
        user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))

    def exports(self, url):
        page = self.client_as("employee").get(url, HTTP_REFERER=self.page_url)
        return "spreadsheet" in page["Content-Type"]

    def test_the_switch_and_the_permission_decide_about_both_exports(self):
        for url, codename in self.routes.items():
            with self.subTest(url=url):
                self.switch(on=True)
                self.assertTrue(self.exports(url))
                self.switch(on=False)
                self.assertFalse(self.exports(url))
                self.allow(codename)
                self.assertTrue(self.exports(url))

    def test_the_pages_offer_the_export_by_the_same_rule(self):
        pages = {
            self.page_url: ("export_attendance", b"/monthly-summary/export/"),
            "/attendance/work-records-change-month/": (
                "export_workrecords",
                b"/work-record-export/",
            ),
        }
        for url, (codename, link) in pages.items():
            with self.subTest(url=url):
                self.switch(on=True)
                self.assertIn(link, self.page("employee", url).content)
                self.switch(on=False)
                page = self.page("employee", url)
                self.assertEqual(page.status_code, 200)
                self.assertNotIn(link, page.content)
                self.allow(codename)
                self.assertIn(link, self.page("employee", url).content)
