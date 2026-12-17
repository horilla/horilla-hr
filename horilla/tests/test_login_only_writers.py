"""Views that change data must check more than a login.

Each of these was reachable by any signed-in employee: create or edit a loan,
set any payslip's status, claim any helpdesk ticket, edit anyone's leave request,
and edit performance objectives. Every test names an attacker (a plain employee
with no permissions) and a control (someone who may), so a test cannot pass only
because a form happened to be invalid.
"""

import json
from datetime import date, timedelta

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from helpdesk.models import Ticket, TicketType
from horilla.testkit import (
    clear_selected_company,
    make_company,
    make_employee,
    make_user,
)
from horilla.testkit.factories import make_leave_request, make_leave_type, make_payslip
from leave.models import LeaveRequest
from payroll.models.models import LoanAccount, Payslip
from pms.models import EmployeeObjective, Objective

HX = {"HTTP_HX_REQUEST": "true"}


def grant(user, *codenames):
    for codename in codenames:
        app_label, code = codename.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=code)
        )


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Writers Co")
        cls.attacker_user = make_user("wr_attacker")
        cls.attacker = make_employee(
            company=cls.company, email="wr_a@test.horilla", user=cls.attacker_user
        )
        cls.victim_user = make_user("wr_victim")
        cls.victim = make_employee(
            company=cls.company, email="wr_v@test.horilla", user=cls.victim_user
        )
        cls.hr_user = make_user("wr_hr")
        cls.hr = make_employee(
            company=cls.company, email="wr_h@test.horilla", user=cls.hr_user
        )

    def setUp(self):
        clear_selected_company()

    def as_user(self, user):
        self.client.force_login(user)
        return self.client


class LoanTests(Base):
    def test_a_plain_employee_cannot_open_the_loan_form(self):
        response = self.as_user(self.attacker_user).get(reverse("create-loan"), **HX)
        self.assertTemplateNotUsed(response, "payroll/loan/form.html")

    def test_a_plain_employee_cannot_create_a_loan(self):
        start = date.today()
        data = {
            "title": "Free money",
            "employee_id": self.attacker.pk,
            "type": "loan",
            "loan_amount": 100000,
            "provided_date": start,
            "installments": 1,
            "installment_start_date": start,
            "description": "x",
        }
        self.as_user(self.attacker_user).post(reverse("create-loan"), data, **HX)
        self.assertFalse(LoanAccount.objects.filter(title="Free money").exists())
        # the control: the same request from HR works, so the form data is valid
        grant(self.hr_user, "payroll.add_loanaccount")
        self.as_user(self.hr_user).post(reverse("create-loan"), data, **HX)
        self.assertTrue(LoanAccount.objects.filter(title="Free money").exists())

    def test_hr_with_the_permission_gets_the_form(self):
        grant(self.hr_user, "payroll.add_loanaccount")
        response = self.as_user(self.hr_user).get(reverse("create-loan"), **HX)
        self.assertTemplateUsed(response, "payroll/loan/form.html")

    def test_editing_needs_the_change_permission(self):
        loan = LoanAccount.objects.create(
            title="Original",
            employee_id=self.victim,
            loan_amount=10,
            provided_date=date.today(),
            installments=1,
            installment_start_date=date.today(),
        )
        grant(self.hr_user, "payroll.add_loanaccount")  # add is not change
        url = reverse("create-loan") + f"?instance_id={loan.pk}"
        for user, expect_form in (
            (self.attacker_user, False),
            (self.hr_user, False),
        ):
            response = self.as_user(user).get(url, **HX)
            self.assertEqual(
                "payroll/loan/form.html" in [t.name for t in response.templates],
                expect_form,
            )
        grant(self.hr_user, "payroll.change_loanaccount")
        response = self.as_user(self.hr_user).get(url, **HX)
        self.assertTemplateUsed(response, "payroll/loan/form.html")


class PayslipStatusTests(Base):
    def _slip(self):
        return make_payslip(
            employee=self.victim,
            start_date=date.today() - timedelta(days=30),
            end_date=date.today(),
            status="draft",
        )

    def _post(self, user, slip, status):
        return self.as_user(user).post(
            reverse("payslip-status-update-no-id"),
            {"ids": json.dumps([slip.pk]), "status": status},
            **HX,
        )

    def test_a_plain_employee_cannot_set_a_payslip_status(self):
        slip = self._slip()
        self._post(self.attacker_user, slip, "paid")
        self.assertEqual(Payslip.objects.get(pk=slip.pk).status, "draft")

    def test_someone_with_the_permission_can(self):
        slip = self._slip()
        grant(self.hr_user, "payroll.change_payslip")
        self._post(self.hr_user, slip, "confirmed")
        self.assertEqual(Payslip.objects.get(pk=slip.pk).status, "confirmed")


class TicketClaimTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import Department

        cls.dept = Department.objects.create(department="Support")
        cls.other_dept = Department.objects.create(department="Elsewhere")
        cls.attacker.employee_work_info.department_id = cls.other_dept
        cls.attacker.employee_work_info.save()
        cls.hr.employee_work_info.department_id = cls.dept
        cls.hr.employee_work_info.save()
        kind = TicketType.objects.create(title="IT", type="suggestion", prefix="IT")
        cls.ticket = Ticket.objects.create(
            title="Printer",
            employee_id=cls.victim,
            ticket_type=kind,
            description="broken",
            assigning_type="department",
            raised_on=str(cls.dept.pk),
        )

    def test_an_employee_the_ticket_was_not_raised_on_cannot_claim_it(self):
        self.as_user(self.attacker_user).get(
            reverse("claim-ticket", kwargs={"id": self.ticket.pk})
        )
        self.assertFalse(self.ticket.assigned_to.filter(pk=self.attacker.pk).exists())

    def test_an_employee_in_the_department_it_was_raised_on_can(self):
        self.as_user(self.hr_user).post(
            reverse("claim-ticket", kwargs={"id": self.ticket.pk})
        )
        self.assertTrue(self.ticket.assigned_to.filter(pk=self.hr.pk).exists())


class LeaveRequestEditTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.leave_type = make_leave_type("Casual", 10)
        start = date.today() + timedelta(days=10)
        cls.pending = make_leave_request(
            employee=cls.victim,
            leave_type=cls.leave_type,
            start_date=start,
            end_date=start,
            status="requested",
        )
        cls.approved = make_leave_request(
            employee=cls.victim,
            leave_type=cls.leave_type,
            start_date=start + timedelta(days=5),
            end_date=start + timedelta(days=5),
            status="approved",
        )

    def _get(self, user, request):
        return self.as_user(user).get(
            reverse("user-request-update", kwargs={"pk": request.pk}), **HX
        )

    def test_another_employee_cannot_open_or_change_the_request(self):
        response = self._get(self.attacker_user, self.pending)
        self.assertNotIn(b"<form", response.content)
        self.as_user(self.attacker_user).post(
            reverse("user-request-update", kwargs={"pk": self.pending.pk}),
            {"description": "tampered", "employee_id": self.victim.pk},
            **HX,
        )
        self.assertEqual(
            LeaveRequest.objects.get(pk=self.pending.pk).description, "Test leave"
        )

    def test_the_owner_can_open_a_pending_request(self):
        response = self._get(self.victim_user, self.pending)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<form", response.content)

    def test_even_the_owner_cannot_reopen_an_approved_request(self):
        response = self._get(self.victim_user, self.approved)
        self.assertNotIn(b"<form", response.content)


class ObjectiveTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.manager_user = make_user("wr_manager")
        cls.manager = make_employee(
            company=cls.company, email="wr_m@test.horilla", user=cls.manager_user
        )
        cls.objective = Objective.objects.create(title="Grow", description="x")
        cls.objective.managers.add(cls.manager)
        today = date.today()
        cls.emp_objective = EmployeeObjective.objects.create(
            objective_id=cls.objective,
            employee_id=cls.victim,
            start_date=today,
            end_date=today + timedelta(days=30),
        )

    def _has_form(self, user, name, **kwargs):
        response = self.as_user(user).get(reverse(name, kwargs=kwargs), **HX)
        return response.status_code == 200 and b"<form" in response.content

    def test_a_plain_employee_gets_none_of_the_objective_forms(self):
        for name, kwargs in [
            ("objective-update", {"pk": self.objective.pk}),
            ("objective-creation", {}),
            ("add-assignees", {"pk": self.objective.pk}),
            ("update-employee-objective", {"pk": self.emp_objective.pk}),
            ("create-employee-objective", {}),
        ]:
            with self.subTest(view=name):
                self.assertFalse(self._has_form(self.attacker_user, name, **kwargs))

    def test_an_objective_manager_can_change_their_own_objective(self):
        for name, kwargs in [
            ("objective-update", {"pk": self.objective.pk}),
            ("add-assignees", {"pk": self.objective.pk}),
            ("update-employee-objective", {"pk": self.emp_objective.pk}),
        ]:
            with self.subTest(view=name):
                self.assertTrue(self._has_form(self.manager_user, name, **kwargs))

    def test_a_manager_of_one_objective_cannot_change_another(self):
        other = Objective.objects.create(title="Other", description="x")
        self.assertFalse(
            self._has_form(self.manager_user, "objective-update", pk=other.pk)
        )
        self.assertFalse(
            self._has_form(self.manager_user, "add-assignees", pk=other.pk)
        )

    def test_the_permission_holder_can_create_and_change(self):
        grant(
            self.hr_user,
            "pms.add_objective",
            "pms.change_objective",
            "pms.add_employeeobjective",
            "pms.change_employeeobjective",
        )
        for name, kwargs in [
            ("objective-creation", {}),
            ("objective-update", {"pk": self.objective.pk}),
            ("add-assignees", {"pk": self.objective.pk}),
            ("create-employee-objective", {}),
            ("update-employee-objective", {"pk": self.emp_objective.pk}),
        ]:
            with self.subTest(view=name):
                self.assertTrue(self._has_form(self.hr_user, name, **kwargs))
