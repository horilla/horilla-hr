"""Arrears and recoveries, loans, and the attendance shown beside a payslip."""

import datetime
import json

from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from attendance.models import Attendance
from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase, grant_app_permissions
from payroll.models.models import Allowance, LoanAccount, PayAdjustment, Payslip

DAY = datetime.date(2027, 2, 10)


class PayAdjustmentTests(SecurityProofCase):
    def setUp(self):
        _thread_locals.request = None

    def entry(self, person=None, **values):
        return PayAdjustment.objects.create(
            **{
                "employee_id": person or self.employee,
                "kind": "arrears",
                "title": "Owed",
                "amount": 100,
                "pay_date": DAY,
                **values,
            }
        )

    def form(self, person, **values):
        return {
            "employee_id": person.pk,
            "kind": "arrears",
            "title": "Owed",
            "amount": "100",
            "pay_date": DAY.isoformat(),
            "tax_treatment": "true",
            "status": "approved",
            "reason": "",
            **values,
        }

    def post(self, persona, name, data, args=()):
        return self.client_as(persona).post(reverse(name, args=args), data, **self.HTMX)

    def ways(self, persona, person):
        """Every page that confirms an entry; each gives the entry it worked on."""
        entry = self.entry(person)
        self.post(
            persona, "set-pay-adjustment-status", {"status": "approved"}, [entry.pk]
        )
        yield "list", entry
        entry = self.entry(person)
        self.post(persona, "update-pay-adjustment", self.form(person), [entry.pk])
        yield "form", entry
        entry = self.entry(person)
        client = self.client_as(persona)
        page = client.get(reverse("pay-adjustment-list-view"), **self.HTMX)
        path = page.context["bulk_path"].replace("get-", "post-", 1)
        data = {"instance_ids": json.dumps([entry.pk]), "status": "approved"}
        self.assertEqual(client.post(f"/{path}", data, **self.HTMX).status_code, 200)
        yield "bulk", entry
        self.post(persona, "create-pay-adjustment", self.form(person, title="New"))
        yield "new", PayAdjustment.objects.entire().filter(title="New").first()

    def lines(self, person):
        return Allowance.objects.entire().filter(specific_employees=person).count()

    def test_nobody_confirms_an_entry_for_themselves(self):
        for way, entry in self.ways("payroll_manager", self.payroll):
            with self.subTest(way=way):
                if entry is not None:
                    entry.refresh_from_db()
                    self.assertEqual(entry.status, "draft")
                self.assertEqual(self.lines(self.payroll), 0)

    def test_the_entry_of_another_person_is_confirmed(self):
        for count, (way, entry) in enumerate(
            self.ways("payroll_manager", self.employee), 1
        ):
            with self.subTest(way=way):
                entry.refresh_from_db()
                self.assertEqual(entry.status, "approved")
                self.assertEqual(entry.approved_by, self.payroll)
                self.assertEqual(self.lines(self.employee), count)

    def test_a_superuser_does_and_it_is_recorded(self):
        for way, entry in self.ways("superuser", self.superuser):
            with self.subTest(way=way):
                entry.refresh_from_db()
                self.assertEqual(entry.status, "approved")
                notes = LogEntry.objects.get_for_object(entry).filter(
                    changes__has_key="Decision on the own request"
                )
                self.assertEqual(notes.count(), 1)

    def test_two_copies_read_before_the_confirmation_pay_once(self):
        entry = self.entry()
        copies = [PayAdjustment.objects.get(pk=entry.pk) for _i in range(2)]
        copies[0].approve()
        with self.assertRaises(ValidationError):
            copies[1].approve()
        self.assertEqual(self.lines(self.employee), 1)
        copies = [PayAdjustment.objects.get(pk=entry.pk) for _i in range(2)]
        for copy in copies:
            copy.revert()
        self.assertEqual(self.lines(self.employee), 0)
        entry.refresh_from_db()
        self.assertEqual(entry.status, "draft")

    def test_a_copy_read_before_the_confirmation_is_not_deleted(self):
        entry = self.entry()
        copy = PayAdjustment.objects.get(pk=entry.pk)
        entry.approve()
        with self.assertRaises(ValidationError):
            copy.delete()
        self.assertTrue(PayAdjustment.objects.filter(pk=entry.pk).exists())


class LoanTests(SecurityProofCase):
    def setUp(self):
        _thread_locals.request = None

    def loan(self, **values):
        return LoanAccount.objects.create(
            **{
                "title": "Loan",
                "employee_id": self.employee,
                "loan_amount": 1000,
                "installments": 4,
                "provided_date": datetime.date(2026, 9, 1),
                "installment_start_date": datetime.date(2026, 10, 1),
                **values,
            }
        )

    def api_delete(self, loan):
        token = RefreshToken.for_user(self.payroll_user).access_token
        return self.client_as(None).delete(
            f"/api/payroll/loan-account/{loan.pk}",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def exists(self, loan):
        return LoanAccount.objects.entire().filter(pk=loan.pk).exists()

    def test_a_loan_with_a_paid_instalment_is_not_deleted(self):
        loan = self.loan()
        loan.save()
        self.assertEqual(loan.deduction_ids.count(), 4)
        payslip = Payslip.objects.create(
            employee_id=self.employee,
            start_date=datetime.date(2026, 10, 1),
            end_date=datetime.date(2026, 10, 31),
            pay_head_data={},
        )
        payslip.installment_ids.add(loan.deduction_ids.first())
        self.assertEqual(self.api_delete(loan).status_code, 400)
        self.assertTrue(self.exists(loan))
        self.assertEqual(loan.deduction_ids.count(), 4)
        self.assertEqual(payslip.installment_ids.count(), 1)

    def test_a_settled_loan_is_not_deleted_and_an_open_one_is(self):
        settled = self.loan(settled=True)
        self.assertEqual(self.api_delete(settled).status_code, 400)
        self.assertTrue(self.exists(settled))
        loan = self.loan()
        payout = loan.allowance_id
        self.assertEqual(self.api_delete(loan).status_code, 200)
        self.assertFalse(self.exists(loan))
        self.assertFalse(Allowance.objects.entire().filter(pk=payout.pk).exists())


class PayslipAttendanceTests(SecurityProofCase):
    """The attendance that waits for a decision, decided from the payslip page."""

    def setUp(self):
        _thread_locals.request = None
        grant_app_permissions(self.payroll_user, ["attendance"])

    def attendance(self, person):
        row = Attendance.objects.create(
            employee_id=person,
            attendance_date=datetime.date(2026, 10, 5),
            attendance_clock_in_date=datetime.date(2026, 10, 5),
            attendance_clock_in=datetime.time(9),
            attendance_clock_out_date=datetime.date(2026, 10, 5),
            attendance_clock_out=datetime.time(19),
            attendance_worked_hour="10:00",
            minimum_hour="08:00",
        )
        Attendance.objects.filter(pk=row.pk).update(
            attendance_validated=False, attendance_overtime_approve=False
        )
        return row

    def send(self, persona, row, action):
        self.client_as(persona).post(
            reverse("payslip-pending-attendance-action"),
            {"attendance_id": row.pk, "action": action},
            **self.HTMX,
        )
        row.refresh_from_db()
        return row.attendance_validated, row.attendance_overtime_approve

    def test_the_own_attendance_waits_for_somebody_else(self):
        row = self.attendance(self.payroll)
        for action in ("validate", "approve_ot"):
            self.assertEqual(self.send("payroll_manager", row, action), (False, False))

    def test_the_attendance_of_another_person_is_decided(self):
        row = self.attendance(self.employee)
        self.assertEqual(self.send("payroll_manager", row, "validate"), (True, False))
        self.assertEqual(self.send("payroll_manager", row, "approve_ot"), (True, True))

    def test_a_superuser_does_and_it_is_recorded(self):
        row = self.attendance(self.superuser)
        self.assertEqual(self.send("superuser", row, "validate"), (True, False))
        notes = LogEntry.objects.get_for_object(row).filter(
            changes__has_key="Decision on the own request"
        )
        self.assertEqual(notes.count(), 1)
