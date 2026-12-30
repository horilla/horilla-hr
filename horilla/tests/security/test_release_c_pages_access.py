"""
A row of the report access matrix narrows the permission of a report. The list of
accessibility features stays complete when profile editing is switched, and a view that
names no permission is not open to everybody.
"""

from django.contrib.auth.models import Group
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse

from accessibility.accessibility import ACCESSBILITY_FEATURE
from accessibility.models import DefaultAccessibility
from base.models import CompanyGroupAssignment
from employee.models import ProfileEditFeature
from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase
from report.models import ReportAccess


class ReportMatrixTests(SecurityProofCase):
    def status(self, persona, name="standard-report-data"):
        url = reverse(name, args=["payslip-register"])
        return self.client_as(persona).get(url + "?period_preset=all_time").status_code

    def test_a_row_for_everybody_does_not_replace_the_permission(self):
        self.assertEqual(self.status("employee"), 403)
        ReportAccess.objects.create(can_view=True, can_export=False)
        self.assertEqual(self.status("employee"), 403)

    def test_a_row_for_a_group_does_not_replace_the_permission(self):
        group = Group.objects.create(name="Report readers")
        CompanyGroupAssignment.objects.create(
            user=self.employee_user, company=self.company_a, group=group
        )
        CompanyGroupAssignment.sync_user_group_membership(self.employee_user, group)
        ReportAccess.objects.create(
            report_slug="payslip-register",
            group=group,
            can_view=True,
            can_export=True,
            can_subscribe=True,
        )
        self.assertEqual(self.status("employee"), 403)
        self.assertEqual(self.status("employee", "standard-report-export"), 403)

    def test_a_row_still_narrows(self):
        self.assertEqual(self.status("payroll_manager"), 200)
        rule = ReportAccess.objects.create(can_view=True, can_export=False)
        self.assertEqual(self.status("payroll_manager"), 200)
        self.assertEqual(self.status("payroll_manager", "standard-report-export"), 403)
        rule.can_view = False
        rule.save()
        self.assertEqual(self.status("payroll_manager"), 403)


class ProfileEditSwitchTests(SecurityProofCase):
    def setUp(self):
        self.addCleanup(
            ACCESSBILITY_FEATURE.__setitem__, slice(None), list(ACCESSBILITY_FEATURE)
        )

    def switch(self, persona="superuser", on=False):
        return self.client_as(persona).post(
            reverse("enable-profile-edit-feature"),
            {"enable_profile_edit": "on"} if on else {},
            **self.HTMX,
        )

    def page(self):
        response = self.client_as("superuser").get(reverse("user-accessibility"))
        self.assertEqual(response.status_code, 200)
        return [key for key, _label in response.context["accessibility"]]

    def test_switching_off_keeps_the_other_features(self):
        before = self.page()
        self.assertIn("birthday_view", before)
        for _ in range(3):
            self.assertEqual(self.switch().status_code, 200)
        self.assertEqual(self.page(), before)

    def test_the_feature_is_listed_only_while_it_is_on(self):
        before = self.page()
        self.switch(on=True)
        self.assertEqual(self.page(), before + ["profile_edit"])
        self.switch()
        self.assertEqual(self.page(), before)

    def test_a_change_by_another_process_is_seen(self):
        before = self.page()
        ProfileEditFeature.objects.create(is_enabled=True)
        self.assertEqual(self.page(), before + ["profile_edit"])
        ProfileEditFeature.objects.update(is_enabled=False)
        self.assertEqual(self.page(), before)

    def test_switching_on_twice_keeps_the_chosen_employees(self):
        self.switch(on=True)
        row = DefaultAccessibility.objects.get(feature="profile_edit")
        row.employees.add(self.employee)
        self.switch(on=True)
        row = DefaultAccessibility.objects.get(feature="profile_edit")
        self.assertEqual(list(row.employees.all()), [self.employee])

    def test_a_role_of_one_company_does_not_switch_it_for_all(self):
        from django.contrib.auth.models import Permission

        role = Group.objects.create(name="HR of one company")
        role.permissions.add(
            Permission.objects.get(
                content_type__app_label="employee", codename="change_employee"
            )
        )
        CompanyGroupAssignment.objects.create(
            user=self.employee_user, company=self.company_a, group=role
        )
        CompanyGroupAssignment.sync_user_group_membership(self.employee_user, role)
        self.switch("employee", on=True)
        self.assertFalse(ProfileEditFeature.objects.filter(is_enabled=True).exists())


class FeatureWithoutPermissionTests(SecurityProofCase):
    """The accessibility check of a view that names no permission."""

    def setUp(self):
        DefaultAccessibility.objects.create(
            feature="employee_view", filter={}, exclude_all=True
        )

    def request(self, user):
        request = RequestFactory().get("/")
        request.user = user
        request.session = self.client_as("employee").session
        request._messages = type("Messages", (), {"add": lambda *a, **k: None})()
        saved = getattr(_thread_locals, "request", None)
        _thread_locals.request = request
        self.addCleanup(setattr, _thread_locals, "request", saved)
        return request

    def opened(self, user, **options):
        from accessibility.cbv_decorators import enter_if_accessible as for_classes
        from accessibility.decorators import enter_if_accessible as for_functions

        request = self.request(user)

        @for_functions(feature="employee_view", **options)
        def view(request):
            return HttpResponse("opened")

        class View:
            @for_classes(feature="employee_view", **options)
            def get(self):
                return HttpResponse("opened")

        return [view(request).content == b"opened", View().get().content == b"opened"]

    def test_no_permission_named_is_not_open_to_everybody(self):
        self.assertEqual(self.opened(self.employee_user), [False, False])

    def test_a_named_permission_or_method_still_opens(self):
        options = {"perm": "employee.view_employee"}
        self.assertEqual(self.opened(self.hr_user, **options), [True, True])
        self.assertEqual(self.opened(self.employee_user, **options), [False, False])
        self.assertEqual(
            self.opened(self.employee_user, method=lambda request: True), [True, True]
        )

    def test_a_feature_that_is_open_still_opens(self):
        DefaultAccessibility.objects.all().delete()
        self.assertEqual(self.opened(self.employee_user), [True, True])
