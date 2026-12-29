"""A record that other companies use is not deleted from one company."""

import datetime
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth.models import Permission
from django.urls import reverse

from attendance.models import GraceTime
from base.models import EmployeeShiftSchedule, JobRole, RotatingShift
from employee.models import EmployeeWorkInformation
from helpdesk.models import TicketType
from horilla.horilla_middlewares import _thread_locals, set_selected_company
from horilla.shared_records import is_guarded, is_shared_with_others
from horilla.testkit import clear_selected_company, factories
from horilla.tests.security.test_release_a_company_roles import CompanyRoleCase
from payroll.models.models import Allowance, Deduction, FilingStatus, LoanAccount
from payroll.models.payroll_batch import PayrollBatch, PayrollBatchLine

CONFIRM = {"action": "on", "revert": "on", "confirm": "on"}


class SharedRecordCase(CompanyRoleCase):
    """``adm`` holds every delete permission in company A and none in company B."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr_role.permissions.add(
            *Permission.objects.filter(codename__startswith="delete_")
        )
        cls.position = factories.make_job_position()
        cls.roles = {
            name: cls.job_role(name, companies)
            for name, companies in {
                "of A": [cls.company_a],
                "of A and B": [cls.company_a, cls.company_b],
                "of all": [],
            }.items()
        }
        EmployeeWorkInformation._base_manager.filter(employee_id=cls.other).update(
            job_role_id=cls.roles["of all"]
        )

    @classmethod
    def job_role(cls, name, companies):
        role = JobRole.objects.create(job_role=name, job_position_id=cls.position)
        role.company_id.set(companies)
        return role

    def generic(self, client, record, model=None):
        label = model or record._meta.label
        url = f"{reverse('generic-delete')}?model={label}&pk={record.pk}"
        shown = client.get(url, **self.HTMX)
        client.post(url, CONFIRM, **self.HTMX)
        return shown

    def assertKept(self, record):
        self.assertTrue(
            type(record)._base_manager.filter(pk=record.pk).exists(),
            f"{record} was deleted",
        )

    def assertGone(self, record):
        self.assertFalse(
            type(record)._base_manager.filter(pk=record.pk).exists(),
            f"{record} was kept",
        )


class DeleteDialogTests(SharedRecordCase):
    def test_a_shared_record_stays_with_the_rows_of_the_other_company(self):
        for selected in (self.company_a, "all"):
            for name in ("of A and B", "of all"):
                with self.subTest(selected=str(selected), role=name):
                    role = self.roles[name]
                    page = self.generic(self.selected(selected), role)
                    self.assertKept(role)
                    self.assertNotContains(page, "deleteConfirmationBody")
        self.assertTrue(
            EmployeeWorkInformation._base_manager.filter(
                employee_id=self.other
            ).exists()
        )

    def test_a_record_used_by_the_other_company_stays(self):
        """It belongs to A alone, but a person of B was given it."""
        EmployeeWorkInformation._base_manager.filter(employee_id=self.other).update(
            job_role_id=self.roles["of A"]
        )
        self.generic(self.selected(self.company_a), self.roles["of A"])
        self.assertKept(self.roles["of A"])
        self.assertTrue(
            EmployeeWorkInformation._base_manager.filter(
                employee_id=self.other
            ).exists()
        )

    def test_control_the_own_record_goes(self):
        for selected in (self.company_a, "all"):
            role = self.job_role("own", [self.company_a])
            self.generic(self.selected(selected), role)
            self.assertGone(role)

    def test_control_who_may_delete_in_both_companies_deletes_a_shared_one(self):
        self.assign(self.company_b, self.hr_role)
        for company in (self.company_a, "all"):
            for companies in ([], [self.company_a, self.company_b]):
                role = self.job_role("both", companies)
                self.generic(self.selected(company), role)
                self.assertGone(role)

    def test_control_a_superuser_deletes_a_shared_one(self):
        role = self.job_role("free", [])
        self.generic(self.selected(self.company_a, "superuser"), role)
        self.assertGone(role)


class OwnDeletePagesTests(SharedRecordCase):
    def records(self, company):
        """One record for each page: (route, record)."""
        leave_type = factories.make_leave_type(name="Shared leave")
        shift = factories.make_shift(name="Shared shift")
        ticket_type = TicketType.objects.create(
            title="Shared type", type="suggestion", prefix="SHR"
        )
        filing = FilingStatus.objects.create(filing_status="Shared status")
        grace = GraceTime.objects.create(
            allowed_time="00:10:00", allowed_time_in_secs=600
        )
        for record in (leave_type, ticket_type, filing):
            type(record)._base_manager.filter(pk=record.pk).update(company_id=company)
        for record in (shift, grace):
            record.company_id.set([company] if company else [])
        return [
            ("type-delete", leave_type),
            ("ticket-type-delete", ticket_type),
            ("filing-status-delete", filing),
            ("delete-grace-time", grace),
            ("employee-shift-schedule-delete", self.schedule(shift)),
            ("employee-shift-delete", shift),
        ]

    def schedule(self, shift):
        """A schedule names no company; it goes by its shift."""
        return EmployeeShiftSchedule._base_manager.filter(shift_id=shift).first()

    def test_a_record_of_all_companies_stays(self):
        client = self.selected(self.company_a)
        for route, record in self.records(None):
            with self.subTest(route=route):
                page = client.post(reverse(route, args=[record.pk]), **self.HTMX)
                self.assertLess(page.status_code, 500)
                self.assertKept(record)

    def test_control_the_own_record_goes(self):
        client = self.selected(self.company_a)
        for route, record in self.records(self.company_a):
            with self.subTest(route=route):
                if route == "employee-shift-delete":  # its schedules protect it
                    EmployeeShiftSchedule._base_manager.filter(shift_id=record).delete()
                client.post(reverse(route, args=[record.pk]), **self.HTMX)
                self.assertGone(record)

    def test_a_rotation_with_people_of_the_other_company_stays(self):
        from base.models import RotatingShiftAssign

        shift = factories.make_shift(name="Rotating")
        kept, gone = (
            RotatingShift.objects.create(name=name, shift1=shift, shift2=shift)
            for name in ("with B", "with A")
        )
        for rotation, person in ((kept, self.other), (gone, self.colleague)):
            RotatingShiftAssign.objects.create(
                employee_id=person,
                rotating_shift_id=rotation,
                based_on="after",
                rotate_after_day=7,
                start_date=datetime.date(2027, 1, 4),
            )
        client = self.selected(self.company_a)
        self.generic(client, kept)
        self.assertKept(kept)
        self.generic(client, gone)
        self.assertGone(gone)


class OutsideRequestTests(SharedRecordCase):
    def test_a_command_or_a_job_is_not_asked(self):
        role = self.job_role("job", [])
        JobRole.objects.get(pk=role.pk).delete()
        self.assertGone(role)

    def test_a_refused_delete_leaves_the_transaction_usable(self):
        """Pages answer a refusal inside their own transaction."""
        client = self.selected(self.company_a)
        role = self.roles["of all"]
        client.post(reverse("job-role-delete", args=[role.pk]), **self.HTMX)
        self.assertKept(role)


class EarlierVersionsTests(SharedRecordCase):
    def test_the_history_of_a_record_is_not_a_shared_record(self):
        """The history page drops double entries while it is read."""
        for model in apps.get_models(include_auto_created=True):
            if hasattr(model, "instance_type"):
                with self.subTest(model._meta.label):
                    self.assertFalse(is_guarded(model))


class RecordsForPeopleTests(SharedRecordCase):
    """Without a company a payout, an instalment or a payroll run belongs to the companies
    of the people the system made it for."""

    def pay(self, model, people, made=True):
        record = model.objects.create(title="Pay", is_fixed=True, amount=1)
        record.specific_employees.set(people)
        model._base_manager.filter(pk=record.pk).update(only_show_under_employee=made)
        return record

    def records(self, people, month=10):
        period = {
            "period_start": datetime.date(2026, month, 1),
            "period_end": datetime.date(2026, month, 28),
        }
        batch, paid = (
            PayrollBatch.objects.create(batch_name=name, **period)
            for name in ("Run", "Paid run")
        )
        for person in people:
            PayrollBatchLine.objects.create(payroll_batch=batch, employee_id=person)
            payslip = factories.make_payslip(
                employee=person,
                start_date=period["period_start"],
                end_date=period["period_end"],
                status="draft",
            )
            type(payslip)._base_manager.filter(pk=payslip.pk).update(payroll_batch=paid)
        return [self.pay(Allowance, people), self.pay(Deduction, people), batch, paid]

    def shared(self, record):
        self.assertIsNone(record.company_id)
        set_selected_company(self.company_a.pk)
        self.addCleanup(clear_selected_company)
        shared = is_shared_with_others(self.adm_user, record)
        clear_selected_company()
        return shared

    def test_a_record_for_people_of_the_own_company_is_not_shared(self):
        for record in self.records([self.colleague]):
            with self.subTest(record=record._meta.label):
                self.assertFalse(self.shared(record))

    def test_a_record_for_a_person_of_the_other_company_is_shared(self):
        for month, people in ((9, [self.other]), (10, [self.colleague, self.other])):
            for record in self.records(people, month):
                with self.subTest(record=record._meta.label, people=len(people)):
                    self.assertTrue(self.shared(record))

    def test_the_last_payslip_goes_and_the_run_of_two_companies_stays(self):
        _pay, _cut, _batch, paid = self.records([self.colleague])
        PayrollBatchLine.objects.create(payroll_batch=paid, employee_id=self.other)
        payslip = paid.payslips.first()
        self.selected(self.company_a).post(
            reverse("delete-payslip", args=[payslip.pk]), **self.HTMX
        )
        self.assertGone(payslip)
        self.assertKept(paid)

    def test_a_record_without_people_is_shared(self):
        for record in self.records([]):
            with self.subTest(record=record._meta.label):
                self.assertTrue(self.shared(record))

    def test_a_record_for_a_person_without_a_company_is_shared(self):
        EmployeeWorkInformation._base_manager.filter(employee_id=self.report).update(
            company_id=None
        )
        for record in self.records([self.colleague, self.report]):
            with self.subTest(record=record._meta.label):
                self.assertTrue(self.shared(record))

    def test_an_allowance_that_somebody_set_up_is_shared(self):
        """Its people can be changed on its page, so they do not decide."""
        for model in (Allowance, Deduction):
            with self.subTest(model=model.__name__):
                self.assertTrue(self.shared(self.pay(model, [self.colleague], False)))

    def test_a_payout_stays_with_the_person_of_the_other_company(self):
        """Without a loan or a claim only its people say whose it is."""
        request = SimpleNamespace(user=self.adm_user)
        for model in (Allowance, Deduction):
            for change in ("set", "clear"):
                with self.subTest(model=model.__name__, change=change):
                    record = self.pay(model, [self.other, self.colleague])
                    record.refresh_from_db()
                    set_selected_company(self.company_a.pk)
                    _thread_locals.request = request
                    try:
                        if change == "set":
                            record.specific_employees.set([self.report])
                        else:
                            record.specific_employees.clear()
                    finally:
                        _thread_locals.request = None
                        clear_selected_company()
                    people = set(
                        record.specific_employees.through._base_manager.filter(
                            **{f"{model._meta.model_name}_id": record.pk}
                        ).values_list("employee_id", flat=True)
                    )
                    kept = {self.other.pk}
                    if change == "set":
                        kept.add(self.report.pk)
                    self.assertEqual(people, kept)
                    self.assertTrue(self.shared(record))

    def test_a_loan_keeps_its_payout_for_the_person_who_has_it(self):
        loan = LoanAccount.objects.create(
            title="Loan",
            employee_id=self.other,
            loan_amount=100,
            installments=2,
            provided_date=datetime.date(2026, 9, 1),
            installment_start_date=datetime.date(2026, 10, 1),
        )
        loan.save()
        for record in (loan.allowance_id, loan.deduction_ids.first()):
            with self.subTest(record=record._meta.label):
                type(record)._base_manager.filter(pk=record.pk).update(company_id=None)
                record.refresh_from_db()
                record.specific_employees.set([self.colleague])
                self.assertTrue(self.shared(record))
