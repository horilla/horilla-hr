"""Who may punch from where: the same answer on the web and in the app."""

from django.urls import reverse

from attendance.models import AttendanceActivity, AttendanceGeneralSetting
from base.models import AllowedNetwork, EmployeePunchTreatment, PunchTreatment
from geofencing.tests.legacy_fixtures import INSIDE, OUTSIDE, fence, ip_rule
from horilla.tests.security.test_release_b3_time_requests import TimeCase

OFFICE_IP = "203.0.113.10"
OTHER_IP = "198.51.100.77"


class PunchCase(TimeCase):
    def switch(self, company, on):
        AttendanceGeneralSetting.objects.entire().update_or_create(
            company_id=company, defaults={"enable_check_in": on}
        )

    def clocks(self, persona, ip=OFFICE_IP, where=INSIDE):
        """The two ways to punch in and out: ``name, in, out``."""
        place = {"latitude": where[0], "longitude": where[1], "accuracy": 10}
        browser = self.client_as(persona)
        session = browser.session
        session["selected_company"] = str(self.company_a.pk)
        session.save()
        phone = self.api(persona)

        def web(name):
            return lambda: browser.post(
                reverse(name), place, REMOTE_ADDR=ip, **self.HTMX
            )

        def app(name):
            return lambda: phone.post(
                f"/api/attendance/{name}/", place, format="json", REMOTE_ADDR=ip
            )

        return (
            ("web", web("clock-in"), web("clock-out")),
            ("app", app("clock-in"), app("clock-out")),
        )

    def punches(self, person):
        return AttendanceActivity.objects.filter(employee_id=person)

    def let_in(self, ip, where=INSIDE):
        """Which channels record a check-in for the employee."""
        found = []
        for name, clock_in, _out in self.clocks("employee", ip, where):
            self.clear(self.employee)
            clock_in()
            if self.punches(self.employee).exists():
                found.append(name)
        return found


class SwitchTests(PunchCase):
    def test_nobody_punches_while_check_in_is_switched_off(self):
        for name, clock_in, clock_out in self.clocks("employee"):
            with self.subTest(name):
                self.clear(self.employee)
                self.switch(self.company_a, False)
                clock_in()
                self.assertFalse(self.punches(self.employee).exists())
                self.switch(self.company_a, True)
                clock_in()
                self.assertEqual(self.punches(self.employee).count(), 1)
                self.switch(self.company_a, False)
                clock_out()
                self.assertIsNone(self.punches(self.employee).get().clock_out)
                self.switch(self.company_a, True)
                clock_out()
                self.assertIsNotNone(self.punches(self.employee).get().clock_out)

    def test_the_app_gets_a_message_it_can_show(self):
        self.switch(self.company_a, False)
        answer = self.clocks("employee")[1][1]()
        self.assertEqual(answer.status_code, 400)
        self.assertIn("has not been enabled", str(answer.data["message"]))

    def test_the_switch_of_another_company_does_not_matter(self):
        self.switch(self.company_b, False)
        self.assertEqual(self.let_in(OFFICE_IP), ["web", "app"])

    def test_a_company_without_a_setting_follows_the_shared_one(self):
        AttendanceGeneralSetting.objects.entire().all().delete()
        self.assertEqual(self.let_in(OFFICE_IP), ["web", "app"])
        self.switch(None, False)
        self.assertEqual(self.let_in(OFFICE_IP), [])

    def test_all_companies_in_view_does_not_pass_over_the_own_company(self):
        self.switch(None, True)
        self.switch(self.company_a, False)
        browser = self.client_as("superuser")
        session = browser.session
        session["selected_company"] = "all"
        session.save()
        browser.post(reverse("clock-in"), **self.HTMX)
        self.assertFalse(self.punches(self.superuser).exists())


class NetworkTests(PunchCase):
    def network(self):
        AllowedNetwork.objects.create(
            company_id=self.company_a, label="Office", network="203.0.113.0/24"
        )

    def set_switch(self, persona, on, company=None):
        browser = self.client_as(persona)
        session = browser.session
        session["selected_company"] = company or str(self.company_a.pk)
        session.save()
        return browser.post(
            reverse("ip-restriction-mobile"),
            {"check_ip_on_mobile": "on"} if on else {},
        )

    def test_the_network_counts_on_every_channel(self):
        for rule in (self.network, lambda: ip_rule(self.company_a)):
            with self.subTest(str(rule)):
                AllowedNetwork.objects.all().delete()
                rule()
                self.assertEqual(self.let_in(OTHER_IP), [])
                self.assertEqual(self.let_in(OFFICE_IP), ["web", "app"])

    def test_the_app_gets_a_message_it_can_show(self):
        self.network()
        answer = self.clocks("employee", OTHER_IP)[1][1]()
        self.assertEqual(answer.status_code, 400)
        self.assertIn("network is not authorized", str(answer.data["message"]))

    def test_the_place_is_enough_when_any_restriction_is(self):
        self.network()
        fence(self.company_a)
        self.assertEqual(self.let_in(OTHER_IP, INSIDE), ["web", "app"])
        self.assertEqual(self.let_in(OTHER_IP, OUTSIDE), [])

    def test_a_treatment_without_the_network_keeps_the_app_open(self):
        self.network()
        EmployeePunchTreatment.objects.create(
            employee_id=self.employee, mode=PunchTreatment.LOCATION_ONLY
        )
        self.assertEqual(self.let_in(OTHER_IP), ["web", "app"])

    def test_the_company_switch_leaves_the_app_out(self):
        self.network()
        EmployeePunchTreatment.objects.create(
            employee_id=self.report, mode=PunchTreatment.NETWORK_ONLY
        )
        self.set_switch("hr_manager", False)
        self.assertEqual(self.let_in(OTHER_IP), ["app"])
        # also for an employee whose own treatment looks at the network
        self.clocks("report", OTHER_IP)[1][1]()
        self.assertTrue(self.punches(self.report).exists())
        self.set_switch("hr_manager", True)
        self.assertEqual(self.let_in(OTHER_IP), [])

    def test_a_saved_choice_is_kept(self):
        """A treatment that was saved with the network off for the app, before the update."""
        self.network()
        PunchTreatment.objects.create(
            company_id=self.company_a, check_ip_on_mobile=False
        )
        self.assertEqual(self.let_in(OTHER_IP), ["app"])

    def test_who_may_use_the_switch(self):
        self.network()
        for persona, company in (
            ("employee", None),
            ("payroll_manager", None),
            ("superuser", "all"),
        ):
            with self.subTest(persona):
                self.set_switch(persona, False, company)
                self.assertFalse(PunchTreatment.objects.entire().exists())
        self.client_as("hr_manager").get(reverse("ip-restriction-mobile"))
        self.assertFalse(PunchTreatment.objects.entire().exists())
        self.set_switch("hr_manager", False)
        self.assertEqual(PunchTreatment.objects.entire().count(), 1)
        self.set_switch("hr_manager", True)
        self.assertTrue(PunchTreatment.objects.entire().get().check_ip_on_mobile)

    def test_the_page_says_what_the_switch_does(self):
        browser = self.client_as("hr_manager")
        session = browser.session
        session["selected_company"] = str(self.company_a.pk)
        session.save()
        page = browser.get(reverse("ip-restriction-settings")).content.decode()
        self.assertIn('name="check_ip_on_mobile"', page)
        self.assertIn("work in the field", page)
