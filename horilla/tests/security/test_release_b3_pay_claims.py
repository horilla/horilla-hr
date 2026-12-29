"""Claims (expenses, leave days and bonus points paid out): who decides, once, on what."""

import datetime
import json

from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from employee.models import BonusPoint
from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase
from leave.models import AvailableLeave, LeaveType
from payroll.models.models import (
    Allowance,
    Payslip,
    Reimbursement,
    ReimbursementMultipleAttachment,
)
from whatsapp.utils import bonus_point_create

DAY = datetime.date(2026, 11, 10)
KINDS = ("reimbursement", "leave_encashment", "bonus_encashment")


class ClaimCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.leave_type = LeaveType.objects.create(
            name="Encashable", total_days=20, is_encashable=True
        )
        cls.people = (cls.employee, cls.payroll, cls.superuser)
        for person in cls.people:
            AvailableLeave.objects.create(
                employee_id=person,
                leave_type_id=cls.leave_type,
                available_days=10,
                carryforward_days=4,
            )
            BonusPoint.objects.filter(employee_id=person).update(points=100)

    def setUp(self):
        _thread_locals.request = None

    def claim(self, kind="reimbursement", person=None, **values):
        details = {
            "reimbursement": {"amount": 70},
            "leave_encashment": {
                "leave_type_id": self.leave_type,
                "ad_to_encash": 3,
                "cfd_to_encash": 1,
            },
            "bonus_encashment": {"bonus_to_encash": 40},
        }[kind]
        _thread_locals.request = None
        return Reimbursement.objects.create(
            **{
                "title": f"Claim {kind}",
                "type": kind,
                "employee_id": person or self.employee,
                "allowance_on": DAY,
                "attachment": SimpleUploadedFile("bill.pdf", b"bill"),
                **details,
                **values,
            }
        )

    def decide(self, persona, claims, status, **data):
        claims = claims if isinstance(claims, (list, tuple)) else [claims]
        return self.client_as(persona).post(
            reverse("approve-reimbursements"),
            {"ids": [claim.pk for claim in claims], "status": status, **data},
            **self.HTMX,
        )

    def api(self, persona, method, path, data=None):
        token = RefreshToken.for_user(self.users[persona]).access_token
        return getattr(self.client_as(None), method)(
            f"/api/payroll/{path}",
            data=json.dumps(data or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def status(self, claim):
        return Reimbursement.objects.entire().get(pk=claim.pk).status

    def exists(self, claim):
        return Reimbursement.objects.entire().filter(pk=claim.pk).exists()

    def payouts(self, person=None):
        return Allowance.objects.entire().filter(
            specific_employees=person or self.employee, title__startswith="Claim"
        )

    def balance(self, person=None):
        """Available days, carried forward days and points."""
        person = person or self.employee
        leave = AvailableLeave.objects.entire().get(employee_id=person)
        points = BonusPoint.objects.entire().get(employee_id=person).points
        return leave.available_days, leave.carryforward_days, points


class DecisionTests(ClaimCase):
    TAKEN = {
        "reimbursement": (10, 4, 100),
        "leave_encashment": (7, 3, 100),
        "bonus_encashment": (10, 4, 60),
    }

    def test_an_approval_pays_out_and_a_rejection_takes_it_back_once(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                claim = self.claim(kind)
                self.decide("payroll_manager", claim, "approved")
                self.assertEqual(self.status(claim), "approved")
                self.assertEqual(self.payouts().count(), 1)
                self.assertEqual(self.balance(), self.TAKEN[kind])
                for _time in range(2):
                    self.decide("payroll_manager", claim, "canceled")
                    self.assertEqual(self.status(claim), "rejected")
                    self.assertEqual(self.payouts().count(), 0)
                    self.assertEqual(self.balance(), (10, 4, 100))

    def test_the_api_takes_the_payout_back_too(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                claim = self.claim(kind)
                url = f"reimbusement-approve-reject/{claim.pk}"
                answer = self.api(
                    "payroll_manager", "post", url, {"status": "approved"}
                )
                self.assertEqual(answer.status_code, 200)
                self.assertEqual(self.balance(), self.TAKEN[kind])
                answer = self.api(
                    "payroll_manager", "post", url, {"status": "rejected"}
                )
                self.assertEqual(answer.status_code, 200)
                self.assertEqual(self.payouts().count(), 0)
                self.assertEqual(self.balance(), (10, 4, 100))

    def test_a_decided_claim_is_not_decided_again(self):
        claim = self.claim("bonus_encashment")
        url = f"reimbusement-approve-reject/{claim.pk}"
        self.decide("payroll_manager", claim, "approved")
        for status in ("approved", "requested"):
            answer = self.api("payroll_manager", "post", url, {"status": status})
            self.assertEqual(answer.status_code, 400)
            self.decide("payroll_manager", claim, status)
            self.assertEqual(self.status(claim), "approved")
        self.assertEqual((self.payouts().count(), self.balance()[2]), (1, 60))
        self.decide("payroll_manager", claim, "rejected")
        self.decide("payroll_manager", claim, "approved")
        answer = self.api("payroll_manager", "post", url, {"status": "approved"})
        self.assertEqual(answer.status_code, 400)
        self.assertEqual(self.status(claim), "rejected")
        self.assertEqual((self.payouts().count(), self.balance()[2]), (0, 100))

    def test_a_payout_on_a_payslip_is_not_taken_back(self):
        claim = self.claim("bonus_encashment")
        self.decide("payroll_manager", claim, "approved")
        payslip = Payslip.objects.create(
            employee_id=self.employee,
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2026, 11, 30),
            pay_head_data={"allowances": [{"allowance_id": self.payouts().get().pk}]},
        )
        self.decide("payroll_manager", claim, "rejected")
        self.assertEqual(self.status(claim), "approved")
        self.assertEqual((self.payouts().count(), self.balance()[2]), (1, 60))
        payslip.delete()
        self.decide("payroll_manager", claim, "rejected")
        self.assertEqual(self.status(claim), "rejected")

    def test_an_unknown_status_is_refused(self):
        claim = self.claim()
        self.decide("payroll_manager", claim, "settled")
        self.assertEqual(self.status(claim), "requested")

    def test_two_copies_read_before_the_decision_pay_once(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                claim = self.claim(kind)
                copies = [Reimbursement.objects.get(pk=claim.pk) for _i in range(2)]
                for copy in copies:
                    copy.status = "approved"
                    copy.save()
                self.assertEqual(self.payouts().count(), 1)
                self.assertEqual(self.balance(), self.TAKEN[kind])
                copies = [Reimbursement.objects.get(pk=claim.pk) for _i in range(2)]
                for copy in copies:
                    copy.status = "rejected"
                    copy.save()
                self.assertEqual(self.payouts().count(), 0)
                self.assertEqual(self.balance(), (10, 4, 100))

    def test_a_copy_read_before_the_approval_does_not_reopen_the_claim(self):
        claim = self.claim()
        copy = Reimbursement.objects.get(pk=claim.pk)
        self.decide("payroll_manager", claim, "approved")
        copy.amount = 9000
        with self.assertRaises(ValidationError):
            copy.save()
        self.assertEqual(self.status(claim), "approved")

    def test_the_balance_is_checked_at_the_approval(self):
        first, second = (
            self.claim("bonus_encashment", bonus_to_encash=80) for _i in range(2)
        )
        self.decide("payroll_manager", first, "approved")
        self.decide("payroll_manager", second, "approved")
        self.assertEqual(self.status(second), "requested")
        self.assertEqual((self.payouts().count(), self.balance()[2]), (1, 20))
        days = self.claim("leave_encashment", ad_to_encash=11)
        self.decide("payroll_manager", days, "approved")
        self.assertEqual(self.status(days), "requested")

    def test_a_negative_claim_is_not_approved(self):
        for kind, values in (
            ("reimbursement", {"amount": -900}),
            ("bonus_encashment", {"bonus_to_encash": -500}),
        ):
            with self.subTest(kind=kind):
                claim = self.claim(kind, **values)
                self.decide("payroll_manager", claim, "approved")
                self.assertEqual(self.status(claim), "requested")
                self.assertEqual(self.balance(), (10, 4, 100))

    def test_the_amount_of_an_encashment(self):
        """The amount given with the approval counts; without one the claim keeps its own."""
        for sent, expected in (({}, 40), ({"amount": "25"}, 25)):
            claim = self.claim("bonus_encashment")
            self.decide("payroll_manager", claim, "approved", **sent)
            claim.refresh_from_db()
            self.assertEqual((claim.amount, claim.status), (expected, "approved"))
            self.assertEqual(claim.allowance_id.amount, expected)
        claim = self.claim("bonus_encashment", bonus_to_encash=1)
        for wrong in ("abc", "1e999", "[1]"):
            self.decide("payroll_manager", claim, "approved", amount=wrong)
            self.assertEqual(self.status(claim), "requested")


class HalfDayTests(ClaimCase):
    """What an encashment of leave pays is what it takes from the balance."""

    def test_halves_and_whole_days_pay_what_they_take(self):
        for days in (0.5, 1):
            with self.subTest(days=days):
                claim = self.claim(
                    "leave_encashment", ad_to_encash=days, cfd_to_encash=0
                )
                self.decide("payroll_manager", claim, "approved")
                self.assertEqual(self.payouts().get().amount, days)
                self.assertEqual(self.balance(), (10 - days, 4, 100))
                self.decide("payroll_manager", claim, "rejected")

    def test_the_amount_follows_the_rounded_days(self):
        claim = self.claim("leave_encashment", ad_to_encash=0.74, cfd_to_encash=0.24)
        self.assertEqual((claim.ad_to_encash, claim.cfd_to_encash), (0.5, 0))
        self.assertEqual(claim.amount, 0.5)

    def test_a_claim_without_a_quantity_is_not_paid_but_can_be_rejected(self):
        for kind, stored in (
            ("leave_encashment", {"ad_to_encash": 0.24, "cfd_to_encash": 0}),
            ("leave_encashment", {"ad_to_encash": 0, "cfd_to_encash": 0}),
            ("bonus_encashment", {"bonus_to_encash": 0}),
        ):
            for amount in ("", "500"):
                with self.subTest(kind=kind, stored=stored, amount=amount):
                    claim = self.claim(kind)
                    Reimbursement.objects.filter(pk=claim.pk).update(
                        amount=0.24, **stored
                    )
                    self.decide("payroll_manager", claim, "approved", amount=amount)
                    self.assertEqual(self.status(claim), "requested")
                    self.assertEqual(self.payouts().count(), 0)
                    self.assertEqual(self.balance(), (10, 4, 100))
                    self.decide("payroll_manager", claim, "rejected")
                    self.assertEqual(self.status(claim), "rejected")
                    self.assertEqual(self.balance(), (10, 4, 100))


class OwnClaimTests(ClaimCase):
    def notes(self, claim):
        return LogEntry.objects.get_for_object(claim).filter(
            changes__has_key="Decision on the own request"
        )

    def test_the_permission_does_not_approve_the_own_claim(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                own = self.claim(kind, self.payroll)
                other = self.claim()
                self.decide("payroll_manager", [own, other], "approved")
                self.assertEqual(self.status(own), "requested")
                self.assertEqual(self.payouts(self.payroll).count(), 0)
                self.assertEqual(self.status(other), "approved")

    def test_a_superuser_approves_the_own_claim_and_it_is_recorded(self):
        own, other = self.claim(person=self.superuser), self.claim()
        self.decide("superuser", [own, other], "approved")
        self.assertEqual((self.status(own), self.status(other)), ("approved",) * 2)
        self.assertEqual((self.notes(own).count(), self.notes(other).count()), (1, 0))

    def test_the_own_claim_can_be_taken_back(self):
        own = self.claim(person=self.payroll)
        self.decide("payroll_manager", own, "canceled")
        self.assertEqual(self.status(own), "rejected")

    def test_the_approve_button_is_not_offered_on_the_own_claim(self):
        own, other = self.claim(person=self.payroll), self.claim()
        client = self.client_as("payroll_manager")
        for claim, offered in ((own, False), (other, True)):
            page = client.get(
                reverse("detail-view-reimbursement", args=[claim.pk]), **self.HTMX
            ).content.decode()
            self.assertEqual("status=approved" in page, offered)
        page = client.get(reverse("list-reimbursement"), **self.HTMX).content.decode()
        for claim, offered in ((own, False), (other, True)):
            button = f"#requestCard{claim.pk} [name=status]').val('approved')"
            self.assertEqual(button in page, offered)

    def test_a_person_without_the_permission_decides_nothing(self):
        claim = self.claim()
        for persona in ("employee", "colleague", "manager_of_one", "hr_manager"):
            self.decide(persona, claim, "approved")
            self.assertEqual(self.status(claim), "requested")


class DeleteTests(ClaimCase):
    def delete(self, *claims):
        query = "&".join(f"ids={claim.pk}" for claim in claims)
        return self.client_as("payroll_manager").post(
            reverse("delete-reimbursement") + f"?{query}", **self.HTMX
        )

    def test_an_approved_claim_stays_and_an_open_one_goes(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                approved, waiting = self.claim(kind), self.claim()
                self.decide("payroll_manager", approved, "approved")
                before = self.balance()
                self.delete(approved, waiting)
                self.assertTrue(self.exists(approved))
                self.assertFalse(self.exists(waiting))
                url = f"reimbusement/{approved.pk}"
                answer = self.api("payroll_manager", "delete", url)
                self.assertEqual(answer.status_code, 400)
                self.assertEqual((self.payouts().count(), self.balance()), (1, before))
                self.decide("payroll_manager", approved, "rejected")
                answer = self.api("payroll_manager", "delete", url)
                self.assertEqual(answer.status_code, 200)
                self.assertFalse(self.exists(approved))
                self.assertEqual(self.balance(), (10, 4, 100))

    def test_a_payout_left_by_an_earlier_rejection_goes_with_the_claim(self):
        claim = self.claim("leave_encashment")
        self.decide("payroll_manager", claim, "approved")
        Reimbursement.objects.filter(pk=claim.pk).update(status="rejected")
        self.delete(claim)
        self.assertFalse(self.exists(claim))
        self.assertEqual(self.payouts().count(), 0)
        self.assertEqual(self.balance(), (10, 4, 100))

    def test_a_payout_left_by_an_earlier_rejection_stays_until_then(self):
        claim = self.claim("leave_encashment")
        self.decide("payroll_manager", claim, "approved")
        Reimbursement.objects.filter(pk=claim.pk).update(status="rejected")
        for status in ("rejected", "approved"):
            self.decide("payroll_manager", claim, status)
            self.assertEqual(self.status(claim), "rejected")
        Reimbursement.objects.get(pk=claim.pk).save()
        self.assertEqual((self.payouts().count(), self.balance()), (1, (7, 3, 100)))
        claim.refresh_from_db()
        Payslip.objects.create(
            employee_id=self.employee,
            start_date=DAY.replace(day=1),
            end_date=DAY.replace(day=30),
            pay_head_data={"allowances": [{"allowance_id": claim.allowance_id_id}]},
        )
        self.delete(claim)
        self.assertTrue(self.exists(claim))
        self.assertEqual((self.payouts().count(), self.balance()), (1, (7, 3, 100)))


class ReceiptTests(ClaimCase):
    """The receipts of a claim stay as they were when it was decided."""

    def receipt(self, claim):
        receipt = ReimbursementMultipleAttachment.objects.create(
            attachment=SimpleUploadedFile("receipt.pdf", b"receipt")
        )
        claim.other_attachments.add(receipt)
        return receipt

    def remove(self, persona, claim, receipt):
        url = reverse("delete-attachments", args=[claim.pk])
        self.client_as(persona).post(f"{url}?ids={receipt.pk}")
        return not ReimbursementMultipleAttachment.objects.filter(
            pk=receipt.pk
        ).exists()

    def offered(self, persona, claim):
        page = self.client_as(persona).get(
            reverse("reimbursement-attachments", args=[claim.pk]), **self.HTMX
        )
        self.assertContains(page, "receipt")
        return reverse("delete-attachments", args=[claim.pk]) in page.content.decode()

    def test_the_owner_removes_a_receipt_while_the_claim_waits(self):
        claim = self.claim()
        receipt = self.receipt(claim)
        self.assertTrue(self.offered("employee", claim))
        self.assertTrue(self.remove("employee", claim, receipt))

    def test_the_receipts_of_a_decided_claim_stay(self):
        for status in ("approved", "rejected"):
            with self.subTest(status=status):
                claim = self.claim(person=self.report)
                receipt = self.receipt(claim)
                self.decide("payroll_manager", claim, status)
                self.assertEqual(self.status(claim), status)
                self.assertFalse(self.offered("report", claim))
                for persona in ("report", "manager_of_one"):
                    self.assertFalse(self.remove(persona, claim, receipt))
                # A holder of the delete permission still can.
                self.assertTrue(self.offered("payroll_manager", claim))
                self.assertTrue(self.remove("payroll_manager", claim, receipt))


class QuantityTests(ClaimCase):
    """The amounts of a claim are checked for everybody, with the owner's own balance."""

    def data(self, kind, **values):
        return {
            "title": "Claim form",
            "type": kind,
            "allowance_on": "2026-11-10",
            "description": "text",
            **values,
        }

    def send(self, persona, kind, pk=None, **values):
        """Post the form of the page and the older one; the claims that were made."""
        data = self.data(kind, **values)
        client = self.client_as(persona)
        if pk:
            pages = [
                reverse("reimbursement-update", args=[pk]),
                reverse("create-reimbursement") + f"?instance_id={pk}",
            ]
        else:
            pages = [
                reverse("reimbursement-create") + f"?type={kind}",
                reverse("create-reimbursement"),
            ]
        known = set(Reimbursement.objects.entire().values_list("pk", flat=True))
        for page in pages:
            files = (
                {"attachment": SimpleUploadedFile("bill.pdf", b"%PDF-1.4 bill")}
                if kind == "reimbursement"
                else {}
            )
            answer = client.post(page, {**data, **files}, **self.HTMX)
            self.assertEqual(answer.status_code, 200)
        return Reimbursement.objects.entire().exclude(pk__in=known).count()

    WRONG = (
        ("reimbursement", {"amount": "-900"}),
        ("bonus_encashment", {"bonus_to_encash": "-500"}),
        ("bonus_encashment", {"bonus_to_encash": "0"}),
        ("bonus_encashment", {"bonus_to_encash": "101"}),
        ("leave_encashment", {"ad_to_encash": "-5", "cfd_to_encash": "0"}),
        ("leave_encashment", {"ad_to_encash": "11", "cfd_to_encash": "0"}),
        ("leave_encashment", {"ad_to_encash": "1", "cfd_to_encash": "5"}),
        ("leave_encashment", {"ad_to_encash": "0.24", "cfd_to_encash": "0"}),
        ("leave_encashment", {"ad_to_encash": "0.74", "cfd_to_encash": "0"}),
        ("leave_encashment", {"ad_to_encash": "1", "cfd_to_encash": "0.74"}),
        ("leave_encashment", {"ad_to_encash": "0", "cfd_to_encash": "0"}),
        ("bonus_encashment", {"bonus_to_encash": "12.5"}),
    )
    RIGHT = (
        ("reimbursement", {"amount": "900"}),
        ("bonus_encashment", {"bonus_to_encash": "50"}),
        ("leave_encashment", {"ad_to_encash": "2", "cfd_to_encash": "1"}),
        ("leave_encashment", {"ad_to_encash": "0.5", "cfd_to_encash": "0"}),
        ("leave_encashment", {"ad_to_encash": "0", "cfd_to_encash": "0.5"}),
    )

    def with_type(self, kind, values):
        if kind == "leave_encashment":
            return {**values, "leave_type_id": self.leave_type.pk}
        return values

    def test_the_own_claim_of_an_employee(self):
        for kind, values in self.WRONG:
            with self.subTest(kind=kind, values=values):
                values = self.with_type(kind, values)
                self.assertEqual(self.send("employee", kind, **values), 0)
        for kind, values in self.RIGHT:
            with self.subTest(kind=kind, values=values):
                values = self.with_type(kind, values)
                self.assertEqual(self.send("employee", kind, **values), 2)
        self.assertFalse(
            Reimbursement.objects.entire().exclude(employee_id=self.employee).exists()
        )

    def test_a_claim_filed_by_payroll_for_somebody(self):
        for kind, values in self.WRONG:
            with self.subTest(kind=kind, values=values):
                values = self.with_type(kind, values)
                made = self.send(
                    "payroll_manager", kind, employee_id=self.employee.pk, **values
                )
                self.assertEqual(made, 0)

    def test_the_balance_is_the_one_of_the_owner(self):
        """Naming a person with more points does not help."""
        BonusPoint.objects.filter(employee_id=self.colleague).update(points=5000)
        values = {"bonus_to_encash": "3000", "employee_id": self.colleague.pk}
        self.assertEqual(self.send("employee", "bonus_encashment", **values), 0)

    def test_a_claim_from_a_message_is_checked_the_same(self):
        for points, expected in (("-500", 0), ("101", 0), ("50", 1)):
            answer = {
                "title": "Message",
                "allowance_on": "2026-11-10",
                "bonus_point": points,
                "description": "text",
            }
            with self.subTest(points=points):
                bonus_point_create(self.employee, answer)
                made = Reimbursement.objects.entire().filter(title="Message")
                self.assertEqual(made.count(), expected)

    def test_an_edit_is_checked_with_the_new_values(self):
        for kind, values in self.WRONG:
            with self.subTest(kind=kind, values=values):
                claim = self.claim(kind)
                before = (claim.amount, claim.bonus_to_encash, claim.ad_to_encash)
                self.send("employee", kind, claim.pk, **self.with_type(kind, values))
                claim.refresh_from_db()
                self.assertEqual(
                    (claim.amount, claim.bonus_to_encash, claim.ad_to_encash), before
                )
        claim = self.claim("bonus_encashment")
        self.send("employee", "bonus_encashment", claim.pk, bonus_to_encash="60")
        claim.refresh_from_db()
        self.assertEqual((claim.bonus_to_encash, claim.amount), (60, 60))

    def test_an_edit_keeps_the_kind_of_the_claim(self):
        claim = self.claim("bonus_encashment")
        self.send("employee", "reimbursement", claim.pk, amount="5000")
        claim.refresh_from_db()
        self.assertEqual((claim.type, claim.amount), ("bonus_encashment", 40))

    def test_a_decided_claim_is_not_edited(self):
        claim = self.claim("bonus_encashment")
        self.decide("payroll_manager", claim, "approved")
        self.send(
            "payroll_manager",
            "bonus_encashment",
            claim.pk,
            bonus_to_encash="1",
            title="Changed",
        )
        url = f"reimbusement/{claim.pk}"
        answer = self.api("payroll_manager", "put", url, self.api_data(claim))
        self.assertEqual(answer.status_code, 400)
        claim.refresh_from_db()
        self.assertEqual(claim.title, "Claim bonus_encashment")

    def api_data(self, claim=None, kind="bonus_encashment", **values):
        return {
            **self.data(kind, title="Changed"),
            "employee_id": self.employee.pk,
            "badge_id": "-",
            "employee_full_name": "-",
            **values,
        }

    def test_the_api_checks_the_same(self):
        for kind, values in self.WRONG:
            with self.subTest(kind=kind, values=values):
                data = self.api_data(kind=kind, **self.with_type(kind, values))
                answer = self.api("employee", "post", "reimbusement/", data)
                self.assertEqual(answer.status_code, 400)
                if kind == "reimbursement":
                    continue
                claim = self.claim(kind)
                url = f"reimbusement/{claim.pk}"
                answer = self.api("payroll_manager", "put", url, data)
                self.assertEqual(answer.status_code, 400)
        self.assertFalse(Reimbursement.objects.filter(title="Changed").exists())
        for kind, values in self.RIGHT[1:]:
            data = self.api_data(kind=kind, **self.with_type(kind, values))
            answer = self.api("employee", "post", "reimbusement/", data)
            self.assertEqual(answer.status_code, 200)
            claim = self.claim(kind)
            url = f"reimbusement/{claim.pk}"
            answer = self.api("payroll_manager", "put", url, data)
            self.assertEqual(answer.status_code, 200)
