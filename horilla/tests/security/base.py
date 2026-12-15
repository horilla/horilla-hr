"""Proof harness for the 2026-12 security review.

Every ``exploit_<id>`` test asserts the SECURE behaviour. On unfixed code the
test FAILS, and that failure is the proof that the finding is real. After the
fix lands the same test passes and stays as a regression test.

Personas (all created once per test class):

* ``anonymous``              no session
* ``employee``               ordinary employee, company A, no permissions
* ``colleague``              another ordinary employee, company A (the victim)
* ``manager_of_one``         company A, reporting manager of exactly ``report``
* ``report``                 the one employee managed by ``manager_of_one``
* ``hr_manager``             company A, holds the stock HR group permissions
* ``payroll_manager``        company A, holds payroll permissions only
* ``superuser``              company A, is_superuser
* ``other_company_employee`` ordinary employee of company B
"""

from __future__ import annotations

from django.contrib.auth.models import Permission
from django.test import Client, TestCase

from employee.models import EmployeeWorkInformation
from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.company import clear_selected_company

PASSWORD = "pass"

HR_APPS = (
    "employee",
    "base",
    "leave",
    "attendance",
    "recruitment",
    "onboarding",
    "offboarding",
    "pms",
    "asset",
    "helpdesk",
    "project",
)
PAYROLL_APPS = ("payroll",)


def grant_app_permissions(user, app_labels):
    perms = Permission.objects.filter(content_type__app_label__in=app_labels)
    user.user_permissions.add(*perms)


class SecurityProofCase(TestCase):
    """Base class. Name tests after the finding, e.g. ``test_exploit_C4``."""

    HTMX = {"HTTP_HX_REQUEST": "true"}

    @classmethod
    def setUpTestData(cls):
        # The default history-tracking row is seeded after migrations and is
        # missing on some databases; without it the history feed is empty.
        from horilla_audit.models import HistoryTrackingFields

        HistoryTrackingFields.seed_default_row()
        cls.company_a = make_company("Company A")
        cls.company_b = make_company("Company B")

        def person(username, company, **kw):
            user = make_user(username, password=PASSWORD, **kw)
            emp = make_employee(
                company=company,
                email=f"{username}@test.horilla",
                first_name=username.replace("_", " ").title(),
                last_name="Proof",
                user=user,
            )
            return user, emp

        cls.employee_user, cls.employee = person("employee", cls.company_a)
        cls.colleague_user, cls.colleague = person("colleague", cls.company_a)
        cls.report_user, cls.report = person("report", cls.company_a)
        cls.manager_user, cls.manager = person("manager_of_one", cls.company_a)
        cls.hr_user, cls.hr = person("hr_manager", cls.company_a)
        cls.payroll_user, cls.payroll = person("payroll_manager", cls.company_a)
        cls.super_user, cls.superuser = person(
            "superuser", cls.company_a, is_superuser=True
        )
        cls.other_user, cls.other = person("other_company_employee", cls.company_b)

        EmployeeWorkInformation.objects.filter(employee_id=cls.report).update(
            reporting_manager_id=cls.manager
        )
        # The factory cached the work-info row before the update above.
        cls.report = type(cls.report).objects.get(pk=cls.report.pk)

        grant_app_permissions(cls.hr_user, HR_APPS)
        grant_app_permissions(cls.payroll_user, PAYROLL_APPS)

        cls.users = {
            "employee": cls.employee_user,
            "colleague": cls.colleague_user,
            "report": cls.report_user,
            "manager_of_one": cls.manager_user,
            "hr_manager": cls.hr_user,
            "payroll_manager": cls.payroll_user,
            "superuser": cls.super_user,
            "other_company_employee": cls.other_user,
        }

    def tearDown(self):
        clear_selected_company()
        super().tearDown()

    def client_as(self, persona):
        """A client signed in as ``persona``; None or 'anonymous' = no session."""
        client = Client(raise_request_exception=False)
        if persona and persona != "anonymous":
            client.force_login(self.users[persona])
        return client

    def assertDenied(self, response, msg=None):
        """The request must not have been honoured (401/403/404, login redirect,
        or a 200 page carrying the 'not allowed' notice). A 500 is NOT a denial."""
        status = response.status_code
        if status in (401, 403, 404):
            return
        if status in (301, 302) and "login" in (response.get("Location") or ""):
            return
        body = response.content.decode(errors="ignore").lower()
        markers = (
            "you don't have permission",
            "you do not have permission",
            "not allowed",
            "no permission",
            "permission denied",
            "access denied",
            "unauthorized",
            "you cannot",
            "you can't",
        )
        if status == 200 and any(m in body for m in markers):
            return
        self.fail(
            msg
            or f"request was not denied: status {status}, "
            f"location={response.get('Location')!r}"
        )

    def assertNotLeaked(self, response, *needles):
        body = response.content.decode(errors="ignore")
        for needle in needles:
            self.assertNotIn(str(needle), body, f"response leaks {needle!r}")
