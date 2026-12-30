"""Payroll: periods of a run, texts of errors, and views that get unusual values."""

import datetime
import html
import json
from unittest.mock import patch

from django.test import SimpleTestCase
from django.urls import reverse

from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase
from payroll.methods import batch_run
from payroll.models.models import Payslip, Reimbursement
from payroll.models.payroll_batch import PayrollBatch, PayrollBatchLine
from payroll.tests.factories_payroll import make_active_contract

START, END = datetime.date(2026, 10, 1), datetime.date(2026, 10, 31)
JOINED = datetime.date(2026, 10, 15)
DETAIL = "relation secret_table at /srv/app/file.py"


class PayrollCase(SecurityProofCase):
    def setUp(self):
        _thread_locals.request = None
        for person in (self.employee, self.colleague):
            person.contract_set.all().delete()

    def post(self, name, data=None, *args):
        return self.client_as("superuser").post(
            reverse(name, args=args), data or {}, **self.HTMX
        )

    def slip(self, person):
        return Payslip.objects.entire().get(employee_id=person)


class GenerateTests(PayrollCase):
    def generate(self, *people):
        Payslip.objects.entire().all().delete()
        data = {
            "employee_id": [person.pk for person in people],
            "start_date": START,
            "end_date": END,
            "group_name": "October",
        }
        self.post("generate-payslip", data)

    def test_a_late_joiner_does_not_shorten_the_period_of_the_others(self):
        late, whole = sorted((self.employee, self.colleague), key=lambda one: one.pk)
        for order in ((late, whole), (whole, late)):
            Payslip.objects.entire().all().delete()
            joiner, other = order
            for person in order:
                person.contract_set.all().delete()
            make_active_contract(joiner, contract_start_date=JOINED)
            make_active_contract(other, contract_start_date=datetime.date(2026, 1, 1))
            self.generate(other)
            alone = self.slip(other)
            self.generate(joiner)
            joiner_alone = self.slip(joiner)
            self.generate(joiner, other)
            with self.subTest(joiner=str(joiner)):
                for person, single in ((other, alone), (joiner, joiner_alone)):
                    together = self.slip(person)
                    for field in ("start_date", "end_date", "basic_pay", "net_pay"):
                        self.assertEqual(
                            getattr(together, field), getattr(single, field), field
                        )
                self.assertEqual(alone.start_date, START)
                self.assertEqual(joiner_alone.start_date, JOINED)


class RunTests(PayrollCase):
    def setUp(self):
        super().setUp()
        for person in (self.employee, self.colleague):
            make_active_contract(person, contract_start_date=datetime.date(2026, 1, 1))

    def run_of(self, start, end, *people):
        batch = batch_run.create_batch(
            name=f"Run {start}", start_date=start, end_date=end, employees=people
        )
        return PayrollBatch.objects.get(pk=batch.pk)

    def finish(self, batch):
        while batch_run.generate_slice(batch):
            pass

    def test_of_two_runs_only_the_first_pays_a_person(self):
        middle = datetime.date(2026, 10, 15)
        for start, end in ((START, END), (middle, datetime.date(2026, 11, 14))):
            with self.subTest(start=start):
                Payslip.objects.entire().all().delete()
                first = self.run_of(START, END, self.employee)
                second = self.run_of(start, end, self.employee, self.colleague)
                self.finish(first)
                self.finish(second)
                slip = self.slip(self.employee)
                self.assertEqual(slip.payroll_batch, first)
                line = second.lines.get(employee_id=self.employee)
                self.assertEqual(line.status, PayrollBatchLine.SKIPPED)
                self.assertIn("Already has a payslip", line.message)
                self.assertEqual(self.slip(self.colleague).payroll_batch, second)

    def test_a_run_may_write_its_own_payslip_again(self):
        batch = self.run_of(START, END, self.employee)
        self.finish(batch)
        batch.lines.update(status=PayrollBatchLine.QUEUED)
        self.finish(batch)
        self.assertEqual(batch.lines.get().status, PayrollBatchLine.DONE)
        self.assertEqual(self.slip(self.employee).payroll_batch, batch)

    def test_the_result_of_a_run_names_no_inner_detail(self):
        batch = self.run_of(START, END, self.employee)
        with patch(
            "payroll.methods.payroll_run.payroll_calculation",
            side_effect=RuntimeError(DETAIL),
        ), self.assertLogs("payroll.methods.batch_run", "ERROR") as log:
            batch_run.generate_slice(batch)
        line = batch.lines.get()
        self.assertEqual(line.status, PayrollBatchLine.FAILED)
        self.assertTrue(line.message)
        self.assertNotIn("secret_table", line.message)
        self.assertIn("secret_table", "".join(log.output))

    def test_a_stopped_run_names_no_inner_detail(self):
        batch = self.run_of(START, END, self.employee)
        with patch.object(
            batch_run, "generate_slice", side_effect=RuntimeError(DETAIL)
        ), self.assertLogs("payroll.views.batch_views", "ERROR"):
            response = self.post("payroll-batch-generate", None, batch.pk)
        batch.refresh_from_db()
        self.assertTrue(batch.last_error)
        self.assertNotIn("secret_table", batch.last_error)
        self.assertNotContains(response, "secret_table")


class PreviewTextTests(SimpleTestCase):
    def note(self, error):
        from types import SimpleNamespace

        from payroll.views import salary_structure_preview as preview

        component = SimpleNamespace(is_fixed=False, based_on="basic_pay")

        def fails(**_values):
            raise error

        with patch.dict(
            "payroll.methods.payslip_calc.calculation_mapping", {"basic_pay": fails}
        ), patch.object(preview, "_strategy_kwargs", return_value={}):
            return preview._amount_for(component, {}, {}, 1, 1, 0)[1]

    def test_only_a_text_written_for_people_is_shown(self):
        from payroll.methods.component_formula import ComponentFormulaError

        self.assertNotIn("secret_table", self.note(RuntimeError(DETAIL)))
        self.assertEqual(
            self.note(ComponentFormulaError("HRA is not known.")), "HRA is not known."
        )


class LibraryLinkTests(SecurityProofCase):
    def test_the_page_to_return_to_is_one_of_the_known_ones(self):
        value = 'x" data-added="1'
        for name, usual in (
            ("allowances-nav-view", "allowance"),
            ("deduction-view-nav", "deduction"),
        ):
            with self.subTest(name=name):
                get = self.client_as("superuser").get
                text = get(reverse(name), {"from": value}, **self.HTMX).content.decode()
                self.assertNotIn('" data-added', html.unescape(text))
                self.assertIn(f"?from={usual}", text)
                text = get(reverse(name), {"from": "settings"}, **self.HTMX)
                self.assertContains(text, "?from=settings")


class ReimbursementViewTests(PayrollCase):
    def setUp(self):
        super().setUp()
        self.claim = Reimbursement.objects.create(
            title="Taxi",
            type="reimbursement",
            employee_id=self.employee,
            allowance_on=START,
            amount=10,
        )

    def test_a_claim_opens_with_and_without_the_list_it_came_from(self):
        address = reverse("reimbursement-individual-view", args=[self.claim.pk])
        for value in (None, json.dumps([self.claim.pk]), "", "no list", "7", '["x"]'):
            with self.subTest(value=value):
                data = {} if value is None else {"instances_ids": value}
                response = self.client_as("superuser").get(address, data, **self.HTMX)
                self.assertContains(response, "Taxi")

    def test_an_id_that_is_no_number_removes_no_file(self):
        address = reverse("delete-reimbursement-comment-file")
        response = self.client_as("superuser").post(f"{address}?ids=abc", **self.HTMX)
        self.assertLess(response.status_code, 500)
