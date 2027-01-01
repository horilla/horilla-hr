"""The choices of a form or a filter are those of the user's company, also the ones it is shown again with."""

from django.contrib.auth.models import Group, Permission
from django.urls import reverse

from base.models import BiometricAttendance, CompanyGroupAssignment
from biometric.models import BiometricDevices
from horilla.tests.security.base import SecurityProofCase

HTMX = {"HTTP_HX_REQUEST": "true"}


class CompanyChoicesTests(SecurityProofCase):
    def setUp(self):
        BiometricAttendance.objects.update_or_create(
            company_id=None, defaults={"is_installed": True}
        )
        self.ours = self.device("Our Door", self.company_a)
        self.theirs = self.device("Their Door", self.company_b)
        group = Group.objects.create(name="Device desk")
        group.permissions.set(
            Permission.objects.filter(
                codename__in=[
                    "view_biometricdevices",
                    "change_biometricdevices",
                    "view_attendanceactivity",
                ]
            )
        )
        CompanyGroupAssignment.objects.create(
            user=self.employee_user, company=self.company_a, group=group
        )

    def device(self, name, company):
        return BiometricDevices.objects.create(
            name=name,
            machine_type="zk",
            machine_ip="10.0.0.5",
            port=4370,
            company_id=company,
        )

    def test_the_fetch_form_does_not_name_people_of_another_company(self):
        page = self.client_as("employee").post(
            reverse("biometric-device-fetch-range", args=[self.ours.pk]),
            {"start_date": "", "employees": [self.colleague.pk, self.other.pk]},
            **HTMX,
        )
        self.assertContains(page, self.colleague.get_full_name())
        self.assertNotContains(page, self.other.get_full_name())

    def test_the_punch_log_filter_lists_the_devices_of_the_own_company(self):
        page = self.client_as("employee").get(reverse("punch-log-nav-view"), **HTMX)
        self.assertContains(page, "Our Door")
        self.assertNotContains(page, "Their Door")
