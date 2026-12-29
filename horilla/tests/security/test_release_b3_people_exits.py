"""Resignation letters and candidate documents: who decides, and only once."""

import datetime
import json

from auditlog.models import LogEntry
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from horilla.testkit.factories import make_candidate, make_recruitment
from horilla.tests.security.base import SecurityProofCase
from offboarding.models import (
    Offboarding,
    OffboardingEmployee,
    OffboardingGeneralSetting,
    OffboardingStage,
    ResignationLetter,
)

TODAY = datetime.date.today()


class ExitsCase(SecurityProofCase):
    def grant(self, persona, *codenames):
        self.users[persona].user_permissions.add(
            *Permission.objects.filter(codename__in=codenames)
        )

    def web(self, persona, name, *args, **data):
        return self.client_as(persona).post(reverse(name, args=args), data, **self.HTMX)

    def api(self, persona, method, path, data=None):
        token = RefreshToken.for_user(self.users[persona]).access_token
        return getattr(self.client_as(None), method)(
            path,
            json.dumps(data or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def notes(self, record):
        return (
            LogEntry.objects.get_for_object(record)
            .filter(changes__has_key="Decision on the own request")
            .count()
        )


class ResignationLetterTests(ExitsCase):
    API = "/api/offboarding/resignation-letter/"

    def setUp(self):
        OffboardingGeneralSetting.objects.create(resignation_request=True)
        self.exit = Offboarding.objects.create(
            title="Exits", description="d", company_id=self.employee.get_company()
        )
        # A new process gets its first stages by itself.
        self.stages = list(
            OffboardingStage.objects.filter(offboarding_id=self.exit).order_by(
                "created_at"
            )
        )
        self.grant(
            "hr_manager",
            "change_resignationletter",
            "view_resignationletter",
            "add_resignationletter",
        )

    def letter(self, employee, status="requested"):
        ResignationLetter.objects.entire().filter(employee_id=employee).delete()
        letter = ResignationLetter.objects.create(
            employee_id=employee,
            title="Leaving",
            description="x",
            planned_to_leave_on=TODAY + datetime.timedelta(days=30),
        )
        ResignationLetter.objects.filter(pk=letter.pk).update(status=status)
        return letter

    def stored(self, letter):
        return ResignationLetter.objects.entire().get(pk=letter.pk).status

    def decide(self, persona, letter, status, **extra):
        data = {
            "letter_ids": [letter.pk],
            "status": status,
            "offboarding_id": self.exit.pk,
            "notice_period_starts": TODAY.isoformat(),
            "reject_reason": "No",
        }
        data.update(extra)
        return self.web(persona, "update-letter-status", **data)

    def by_api(self, persona, letter, status, **extra):
        return self.api(
            persona, "put", f"{self.API}{letter.pk}/", {"status": status, **extra}
        )

    def test_the_own_letter_is_not_decided(self):
        for label, send in (("page", self.decide), ("api", self.by_api)):
            for status in ("approved", "rejected"):
                with self.subTest(way=label, status=status):
                    letter = self.letter(self.hr)
                    send("hr_manager", letter, status)
                    self.assertEqual(self.stored(letter), "requested")
        self.assertFalse(OffboardingEmployee.objects.filter(employee_id=self.hr))

    def test_somebody_else_decides(self):
        for label, send in (("page", self.decide), ("api", self.by_api)):
            for status in ("approved", "rejected"):
                with self.subTest(way=label, status=status):
                    letter = self.letter(self.report)
                    send("hr_manager", letter, status)
                    self.assertEqual(self.stored(letter), status)

    def test_a_superuser_may_and_it_is_recorded(self):
        for label, send in (("page", self.decide), ("api", self.by_api)):
            with self.subTest(way=label):
                letter = self.letter(self.superuser)
                send("superuser", letter, "approved")
                self.assertEqual(self.stored(letter), "approved")
                self.assertEqual(self.notes(letter), 1)
        letter = self.letter(self.superuser, "cancellation_requested")
        self.web("superuser", "resignation-cancellation-decision", letter.pk, "approve")
        self.assertEqual(self.stored(letter), "cancelled")
        self.assertEqual(self.notes(letter), 1)

    def test_the_buttons_are_not_offered_for_the_own_letter(self):
        from django.contrib.sessions.backends.db import SessionStore
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        request = RequestFactory().get("/")
        request.session = SessionStore()
        request.session.create()
        request.user = type(self.users["hr_manager"]).objects.get(
            pk=self.users["hr_manager"].pk
        )
        for name in ("actions", "detail_actions"):
            for employee, offered in ((self.hr, False), (self.report, True)):
                for status, text in (
                    ("requested", "val('approved')"),
                    ("cancellation_requested", "decision-approve"),
                ):
                    with self.subTest(name=name, offered=offered, status=status):
                        letter = self.letter(employee, status)
                        letter.refresh_from_db()
                        html = render_to_string(
                            f"cbv/resignation/{name}.html",
                            {"instance": letter},
                            request=request,
                        )
                        self.assertEqual(text in html, offered)

    def test_a_second_approval_does_not_start_the_exit_again(self):
        letter = self.letter(self.report)
        self.decide("hr_manager", letter, "approved")
        row = OffboardingEmployee.objects.get(employee_id=self.report)
        self.assertEqual(row.stage_id, self.stages[0])
        OffboardingEmployee.objects.filter(pk=row.pk).update(stage_id=self.stages[1])
        self.decide("hr_manager", letter, "approved")
        row.refresh_from_db()
        self.assertEqual(row.stage_id, self.stages[1])

    def test_an_approval_without_a_process_changes_nothing(self):
        letter = self.letter(self.report)
        self.client_as("hr_manager").raise_request_exception = False
        self.decide("hr_manager", letter, "approved", offboarding_id="")
        self.assertEqual(self.stored(letter), "requested")

    def test_the_api_keeps_to_the_steps_of_the_page(self):
        for before, after in (
            ("rejected", "approved"),
            ("cancelled", "approved"),
            ("requested", "cancelled"),
            ("approved", "requested"),
        ):
            with self.subTest(before=before, after=after):
                letter = self.letter(self.report, before)
                self.by_api("hr_manager", letter, after)
                self.assertEqual(self.stored(letter), before)

    def test_the_api_keeps_the_employee_of_a_letter(self):
        letter = self.letter(self.report, "approved")
        ResignationLetter.objects.entire().filter(employee_id=self.hr).delete()
        self.api(
            "hr_manager",
            "put",
            f"{self.API}{letter.pk}/",
            {"employee_id_write": self.hr.pk},
        )
        letter.refresh_from_db()
        self.assertEqual(letter.employee_id, self.report)

    def test_a_new_letter_is_not_created_as_decided(self):
        body = {
            "title": "Leaving",
            "description": "x",
            "planned_to_leave_on": TODAY.isoformat(),
            "status": "approved",
        }
        self.api(
            "hr_manager", "post", self.API, {"employee_id_write": self.hr.pk, **body}
        )
        self.assertFalse(
            ResignationLetter.objects.entire().filter(
                employee_id=self.hr, status="approved"
            )
        )
        self.api(
            "hr_manager",
            "post",
            self.API,
            {"employee_id_write": self.report.pk, **body},
        )
        self.assertTrue(
            ResignationLetter.objects.entire().filter(
                employee_id=self.report, status="approved"
            )
        )

    def test_an_approved_own_letter_is_not_deleted(self):
        self.grant("hr_manager", "delete_resignationletter")
        for persona, employee in (("report", self.report), ("hr_manager", self.hr)):
            for before, kept in (
                ("requested", False),
                ("approved", True),
                ("cancellation_requested", True),
            ):
                with self.subTest(persona=persona, status=before):
                    letter = self.letter(employee, before)
                    self.web(
                        persona, "delete-resignation-request", letter_ids=[letter.pk]
                    )
                    self.assertEqual(
                        ResignationLetter.objects.entire()
                        .filter(pk=letter.pk)
                        .exists(),
                        kept,
                    )
        letter = self.letter(self.hr, "approved")
        self.api("hr_manager", "delete", f"{self.API}{letter.pk}/")
        self.assertEqual(self.stored(letter), "approved")
        letter = self.letter(self.report, "approved")
        self.api("hr_manager", "delete", f"{self.API}{letter.pk}/")
        self.assertFalse(
            ResignationLetter.objects.entire().filter(pk=letter.pk).exists()
        )


class CandidateDocumentTests(ExitsCase):
    API = "/api/recruitment/candidate-document/"

    def setUp(self):
        from recruitment.models import Candidate, CandidateDocument, Recruitment, Stage

        self.model = CandidateDocument
        recruitment = make_recruitment(company=self.employee.get_company())
        self.candidate = make_candidate(
            recruitment=recruitment,
            email="cand@example.com",
            stage=Stage.objects.filter(recruitment_id=recruitment).first(),
        )
        self.document = CandidateDocument.objects.create(
            title="Passport",
            candidate_id=self.candidate,
            document=SimpleUploadedFile("passport.pdf", b"abc"),
        )
        self.grant("hr_manager", "change_candidatedocument", "change_candidate")

    def became(self, employee):
        type(self.candidate).objects.filter(pk=self.candidate.pk).update(
            converted_employee_id=employee
        )

    def reset(self, status="requested"):
        self.model.objects.filter(pk=self.document.pk).update(status=status)

    def stored(self):
        return self.model.objects.entire().get(pk=self.document.pk).status

    def ways(self, persona):
        pk = self.document.pk
        return (
            (
                "approve",
                "approved",
                lambda: self.web(persona, "candidate-document-approve", pk),
            ),
            (
                "reject",
                "rejected",
                lambda: self.web(
                    persona, "candidate-document-reject", pk, reject_reason="No"
                ),
            ),
            (
                "api",
                "approved",
                lambda: self.api(
                    persona, "put", f"{self.API}{pk}/", {"status": "approved"}
                ),
            ),
        )

    def test_the_own_document_is_not_decided(self):
        self.became(self.hr)
        for label, _status, call in self.ways("hr_manager"):
            with self.subTest(way=label):
                self.reset()
                call()
                self.assertEqual(self.stored(), "requested")

    def test_somebody_else_decides(self):
        self.became(self.report)
        for label, status, call in self.ways("hr_manager"):
            with self.subTest(way=label):
                self.reset()
                call()
                self.assertEqual(self.stored(), status)

    def test_a_superuser_may_and_it_is_recorded(self):
        self.became(self.superuser)
        for index, (label, status, call) in enumerate(self.ways("superuser"), 1):
            with self.subTest(way=label):
                self.reset()
                call()
                self.assertEqual(self.stored(), status)
                self.assertEqual(self.notes(self.document), index)

    def test_a_decision_is_not_taken_twice(self):
        self.became(self.report)
        self.reset("approved")
        self.model.objects.filter(pk=self.document.pk).update(reject_reason="First")
        self.reset("rejected")
        self.web(
            "hr_manager",
            "candidate-document-reject",
            self.document.pk,
            reject_reason="Second",
        )
        self.document.refresh_from_db()
        self.assertEqual(self.document.reject_reason, "First")

    def test_a_change_of_the_own_approved_document_waits_again(self):
        second = make_candidate(
            recruitment=self.candidate.recruitment_id,
            email="other@example.com",
            stage=self.candidate.stage_id,
        )
        self.became(self.hr)
        self.model.objects.filter(pk=self.document.pk).update(candidate_id=second)
        self.reset("approved")
        path = f"{self.API}{self.document.pk}/"
        self.api("hr_manager", "put", path, {"title": "Passport 2"})
        self.assertEqual(self.stored(), "approved")
        self.api("hr_manager", "put", path, {"candidate_id_write": self.candidate.pk})
        self.assertEqual(self.stored(), "requested")

    def test_unknown_status_is_refused(self):
        self.api(
            "hr_manager",
            "put",
            f"{self.API}{self.document.pk}/",
            {"status": "made-up"},
        )
        self.assertEqual(self.stored(), "requested")
