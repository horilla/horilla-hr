"""A payslip that is paid, or in an approved or paid batch, is not changed or deleted."""

import datetime
import json

from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.urls import reverse

from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase
from payroll.methods.batch_run import generate_slice
from payroll.models.models import Allowance, Deduction, Payslip
from payroll.models.payroll_batch import PayrollBatch
from payroll.tests.factories_payroll import make_active_contract

START, END = datetime.date(2026, 10, 1), datetime.date(2026, 10, 31)


class PayslipCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for person in (cls.employee, cls.colleague):
            person.contract_set.all().delete()
            make_active_contract(person, contract_start_date=datetime.date(2026, 1, 1))

    def setUp(self):
        _thread_locals.request = None

    def batch(self, status="draft", **values):
        return PayrollBatch.objects.create(
            **{
                "batch_name": f"Run {status}",
                "period_start": START,
                "period_end": END,
                "status": status,
                "progress_state": PayrollBatch.DONE,
                "company_id": self.company_a,
                **values,
            }
        )

    def payslip(self, status="draft", batch=None, person=None):
        return Payslip.objects.create(
            employee_id=person or self.employee,
            start_date=START,
            end_date=END,
            status=status,
            basic_pay=1234,
            contract_wage=1234,
            gross_pay=1234,
            deduction=0,
            net_pay=1234,
            pay_head_data={"basic_pay": 1234, "gross_pay": 1234, "net_pay": 1234},
            payroll_batch=batch,
        )

    def closed(self):
        """The three kinds of payslips that nobody changes, one after the other."""
        for name, status, batch_status in (
            ("paid", "paid", None),
            ("approved batch", "confirmed", "approved"),
            ("paid batch", "paid", "paid"),
        ):
            batch = batch_status and self.batch(batch_status)
            payslip = self.payslip(status, batch or None)
            yield name, payslip
            Payslip._base_manager.all().delete()
            PayrollBatch._base_manager.all().delete()

    def state(self, payslip):
        return list(
            Payslip._base_manager.filter(pk=payslip.pk).values_list("status", "net_pay")
        )

    def post(self, name, data=None, args=(), query="", persona="payroll_manager"):
        return self.client_as(persona).post(
            reverse(name, args=args) + query, data or {}, **self.HTMX
        )

    def assertUntouched(self, payslip):
        self.assertEqual(self.state(payslip), [(payslip.status, payslip.net_pay)])


class ClosedPayslipTests(PayslipCase):
    def query(self, payslip):
        return f"?employee_id={payslip.employee_id.pk}&payslip_id={payslip.pk}"

    def bonus(self, payslip, **values):
        data = {
            "title": "Bonus",
            "date": START,
            "employee_id": payslip.employee_id.pk,
            "is_fixed": "on",
            "amount": 500,
        }
        return self.post("add-bonus", data, query=self.query(payslip), **values)

    def deduct(self, payslip, **values):
        data = {
            "title": "Cut",
            "one_time_date": START,
            "is_fixed": "on",
            "amount": 50,
        }
        return self.post(
            "add-payslip-deduction", data, query=self.query(payslip), **values
        )

    def lines(self):
        return (
            Allowance.objects.entire().filter(title="Bonus").count(),
            Deduction.objects.entire().filter(title="Cut").count(),
        )

    def test_a_bonus_or_a_deduction_does_not_replace_it(self):
        for name, payslip in self.closed():
            with self.subTest(payslip=name):
                self.bonus(payslip)
                self.deduct(payslip)
                self.assertUntouched(payslip)
                self.assertEqual(self.lines(), (0, 0))

    def test_a_bonus_and_a_deduction_make_an_open_payslip_anew(self):
        payslip = self.payslip("confirmed")
        self.bonus(payslip)
        first = Payslip.objects.entire().get()
        self.assertEqual((first.status, first.net_pay), ("draft", 30500.0))
        self.deduct(first)
        second = Payslip.objects.entire().get()
        self.assertEqual((second.status, second.net_pay), ("draft", 30450.0))
        self.assertEqual(self.lines(), (1, 1))

    def test_without_the_permission_to_make_payslips_nothing_is_lost(self):
        self.payroll_user.user_permissions.remove(
            Permission.objects.get(codename="add_payslip")
        )
        payslip = self.payslip()
        self.bonus(payslip)
        self.deduct(payslip)
        self.assertUntouched(payslip)
        self.assertEqual(self.lines(), (0, 0))

    def test_a_payslip_that_cannot_be_worked_out_stays(self):
        payslip = self.payslip()
        payslip.employee_id.contract_set.update(contract_status="expired")
        self.deduct(payslip)
        self.assertUntouched(payslip)
        self.assertEqual(self.lines(), (0, 0))

    def test_generating_payslips_leaves_it(self):
        for name, payslip in self.closed():
            with self.subTest(payslip=name):
                data = {
                    "employee_id": [payslip.employee_id.pk, self.colleague.pk],
                    "start_date": START,
                    "end_date": END,
                    "group_name": "Again",
                }
                self.post("generate-payslip", data)
                self.assertUntouched(payslip)
                other = Payslip.objects.entire().get(employee_id=self.colleague)
                self.assertEqual(other.status, "draft")

    def test_generating_payslips_makes_an_open_one_anew(self):
        payslip = self.payslip("review_ongoing")
        data = {
            "employee_id": [payslip.employee_id.pk],
            "start_date": START,
            "end_date": END,
            "group_name": "Again",
        }
        self.post("generate-payslip", data)
        payslip.refresh_from_db()
        self.assertEqual(payslip.status, "draft")
        self.assertNotEqual(payslip.net_pay, 1234)

    def test_a_batch_run_leaves_it_and_names_the_person(self):
        paid = self.payslip("paid")
        batch = self.batch(progress_state=PayrollBatch.PENDING)
        for person in (self.employee, self.colleague):
            batch.lines.create(employee_id=person)
        while generate_slice(batch):
            pass
        self.assertUntouched(paid)
        lines = {line.employee_id_id: line for line in batch.lines.all()}
        self.assertEqual(lines[self.employee.pk].status, "failed")
        self.assertIn("paid payslip", lines[self.employee.pk].message)
        self.assertEqual(lines[self.colleague.pk].status, "done")

    def test_the_admin_site_shows_it_only(self):
        client = self.client_as("superuser")
        for name, payslip in self.closed():
            with self.subTest(payslip=name):
                for action in ("change", "delete"):
                    url = reverse(f"admin:payroll_payslip_{action}", args=[payslip.pk])
                    answer = client.post(url, {"post": "yes", "status": "draft"})
                    self.assertEqual(answer.status_code, 403)
                self.assertUntouched(payslip)
        payslip = self.payslip()
        url = reverse("admin:payroll_payslip_delete", args=[payslip.pk])
        client.post(url, {"post": "yes"})
        self.assertEqual(self.state(payslip), [])

    def test_deleting_one_or_many_leaves_it(self):
        for name, payslip in self.closed():
            with self.subTest(payslip=name):
                waiting = self.payslip(person=self.colleague)
                self.post("delete-payslip", args=[payslip.pk])
                ids = json.dumps([payslip.pk, str(payslip.pk), waiting.pk])
                self.post("payslip-bulk-delete", {"ids": ids})
                self.assertUntouched(payslip)
                self.assertEqual(self.state(waiting), [])

    def test_the_model_refuses_too(self):
        for name, payslip in self.closed():
            with self.subTest(payslip=name):
                with self.assertRaises(ValidationError):
                    payslip.delete()
                waiting = self.payslip(person=self.colleague)
                Payslip.objects.entire().delete()
                self.assertUntouched(payslip)
                self.assertEqual(self.state(waiting), [])

    def test_a_copy_read_before_the_payment_does_not_delete_it(self):
        payslip = self.payslip()
        copy = Payslip.objects.entire().get(pk=payslip.pk)
        Payslip._base_manager.filter(pk=payslip.pk).update(status="paid")
        with self.assertRaises(ValidationError):
            copy.delete()
        self.assertEqual(self.state(payslip), [("paid", 1234)])

    def test_the_components_are_not_edited(self):
        for name, payslip in self.closed():
            with self.subTest(payslip=name):
                args = [payslip.pk]
                data = {"amount:basic": "99999"}
                self.post("edit-payslip-components", data, args=args)
                self.assertUntouched(payslip)
                page = self.client_as("payroll_manager").get(
                    reverse("edit-payslip-components", args=args), **self.HTMX
                )
                self.assertNotIn(b'name="remove"', page.content)
                self.assertIn("HX-Redirect", page)
        payslip = self.payslip()
        self.client_as("payroll_manager").post(
            reverse("edit-payslip-components", args=[payslip.pk]),
            {"amount:basic": "99999"},
        )
        self.assertEqual(self.state(payslip), [("draft", 99999.0)])


class BatchTests(PayslipCase):
    def set_status(self, batch, status):
        self.post("payroll-batch-set-status", {"status": status}, args=[batch.pk])
        batch.refresh_from_db()

    def exists(self, batch):
        return PayrollBatch._base_manager.filter(pk=batch.pk).exists()

    def test_a_batch_with_a_closed_payslip_is_not_deleted(self):
        for batch_status, status in (
            ("draft", "paid"),
            ("approved", "confirmed"),
            ("approved", "paid"),
            ("paid", "paid"),
        ):
            with self.subTest(batch=batch_status, payslip=status):
                batch = self.batch(batch_status)
                payslip = self.payslip(status, batch)
                waiting = self.payslip("draft", batch, self.colleague)
                self.post("payroll-batch-delete", args=[batch.pk])
                self.assertTrue(self.exists(batch))
                self.assertUntouched(payslip)
                self.assertUntouched(waiting)
                Payslip._base_manager.all().delete()

    def test_an_open_batch_is_deleted_with_its_payslips(self):
        for status in ("draft", "review", "cancelled"):
            batch = self.batch(status)
            payslip = self.payslip("draft", batch)
            self.post("payroll-batch-delete", args=[batch.pk])
            self.assertFalse(self.exists(batch))
            self.assertEqual(self.state(payslip), [])

    def test_the_delete_dialog_leaves_a_closed_batch(self):
        yes = {"action": "on", "revert": "on", "confirm": "on"}
        for status, stays in (("approved", True), ("paid", True), ("draft", False)):
            with self.subTest(status=status):
                batch = self.batch(status)
                payslip = self.payslip("confirmed", batch)
                query = f"?pk={batch.pk}&model=payroll.PayrollBatch"
                self.post("generic-delete", yes, query=query)
                self.assertEqual(self.exists(batch), stays)
                payslip.refresh_from_db()
                self.assertEqual(payslip.payroll_batch_id == batch.pk, stays)
                Payslip._base_manager.all().delete()

    def test_the_payment_of_a_single_payslip_survives_the_batch(self):
        """Cancelling or reopening the batch does not turn a paid payslip into a draft."""
        for wanted in ("cancelled", "review", "approved"):
            with self.subTest(wanted=wanted):
                batch = self.batch()
                paid = self.payslip("paid", batch)
                other = self.payslip("confirmed", batch, self.colleague)
                self.set_status(batch, wanted)
                self.assertEqual(batch.status, wanted)
                self.assertUntouched(paid)
                expected = {
                    "cancelled": "draft",
                    "review": "review_ongoing",
                    "approved": "confirmed",
                }[wanted]
                self.assertEqual(self.state(other), [(expected, 1234)])
            Payslip._base_manager.all().delete()

    def test_the_payment_of_a_batch_is_undone_in_one_step(self):
        batch = self.batch("approved")
        payslip = self.payslip("confirmed", batch)
        self.set_status(batch, "paid")
        self.assertEqual(self.state(payslip), [("paid", 1234)])
        self.set_status(batch, "draft")
        self.assertEqual(batch.status, "paid")
        self.set_status(batch, "approved")
        self.assertEqual(self.state(payslip), [("confirmed", 1234)])


class StatusTests(PayslipCase):
    def routes(self, payslip, status):
        """The four places that set a status, one after the other."""
        ids = json.dumps([str(payslip.pk)])
        yield "one", lambda: self.post(
            "payslip-status-update", {"status": status}, args=[payslip.pk]
        )
        yield "selected", lambda: self.post(
            "payslip-status-update-no-id", {"ids": ids, "status": status}
        )
        for text in (ids, f"[{payslip.pk}]"):
            data = {"instance_ids": text, "status": status}
            yield f"bulk update {text}", lambda data=data: self.bulk(data)

    def bulk(self, data):
        client = self.client_as("payroll_manager")
        page = client.get(reverse("payslip-list"), **self.HTMX)
        path = page.context["bulk_path"].replace("get-", "post-", 1)
        self.assertEqual(client.post(f"/{path}", data, **self.HTMX).status_code, 200)

    def test_a_payslip_of_a_closed_batch_moves_with_the_batch_only(self):
        for batch_status, status in (("approved", "confirmed"), ("paid", "paid")):
            payslip = self.payslip(status, self.batch(batch_status))
            for wanted in ("draft", "review_ongoing", "confirmed", "paid"):
                for route, send in self.routes(payslip, wanted):
                    with self.subTest(route=route, wanted=wanted):
                        send()
                        self.assertUntouched(payslip)
            Payslip._base_manager.all().delete()

    def test_an_unknown_status_is_refused(self):
        payslip = self.payslip()
        for route, send in self.routes(payslip, "nonsense"):
            with self.subTest(route=route):
                Payslip._base_manager.filter(pk=payslip.pk).update(status="draft")
                send()
                self.assertUntouched(payslip)
        for route, send in self.routes(payslip, ""):
            with self.subTest(route=route, status="none"):
                Payslip._base_manager.filter(pk=payslip.pk).update(status="draft")
                send()
                self.assertUntouched(payslip)

    def test_a_paid_payslip_goes_back_one_step_only(self):
        payslip = self.payslip("paid")
        for wanted in ("draft", "review_ongoing"):
            for route, send in self.routes(payslip, wanted):
                with self.subTest(route=route, wanted=wanted):
                    send()
                    self.assertUntouched(payslip)
                    Payslip._base_manager.filter(pk=payslip.pk).update(status="paid")
        for route, send in self.routes(payslip, "confirmed"):
            with self.subTest(route=route, wanted="confirmed"):
                send()
                self.assertEqual(self.state(payslip), [("confirmed", 1234)])
                Payslip._base_manager.filter(pk=payslip.pk).update(status="paid")

    def test_an_open_payslip_moves(self):
        payslip = self.payslip()
        for wanted in ("confirmed", "review_ongoing", "draft"):
            for route, send in self.routes(payslip, wanted):
                with self.subTest(route=route, wanted=wanted):
                    send()
                    self.assertEqual(self.state(payslip), [(wanted, 1234)])
                    Payslip._base_manager.filter(pk=payslip.pk).update(status="draft")

    def test_a_new_payslip_is_a_draft(self):
        self.payroll_user.user_permissions.remove(
            Permission.objects.get(codename="change_payslip")
        )
        data = {
            "employee_id": self.employee.pk,
            "start_date": START,
            "end_date": END,
        }
        for status in ("paid", "nonsense"):
            self.post("create-payslip", data, query=f"?status={status}")
            payslip = Payslip.objects.entire().get()
            self.assertEqual((payslip.status, payslip.net_pay), ("draft", 30000.0))
            payslip.delete()

    def test_the_status_of_a_contract_is_one_of_the_list(self):
        contract = self.employee.contract_set.get()
        ids = json.dumps([contract.pk])
        for status, expected in (("nonsense", "active"), ("expired", "expired")):
            self.post("bulk-update-contract-status", {"ids": ids, "status": status})
            contract.refresh_from_db()
            self.assertEqual(contract.contract_status, expected)
