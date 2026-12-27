"""A candidate's mail log holds the mails sent to that candidate. The log knows
only an address, so mails that may be somebody else's stay out of it."""

from datetime import timedelta

from django.utils import timezone

from base.models import EmailLog
from horilla.tests.security.test_release_b2_recruit_candidates import RecruitCase
from recruitment.models import Candidate

SUBJECT = "Your interview on Monday"
OLD_SUBJECT = "Letter to an earlier owner"


class CandidateMailLogTests(RecruitCase):
    managers = ("recruiter", "stage_manager")

    def setUp(self):
        super().setUp()
        self.log(SUBJECT)
        self.stage = self.candidate.stage_id

    def log(self, subject, status="sent", **age):
        log = EmailLog.objects.create(
            subject=subject,
            from_email="hr@test.horilla",
            to=self.candidate.email.upper(),
            body="x",
            status=status,
        )
        if age:
            EmailLog.objects.filter(pk=log.pk).update(
                created_at=timezone.now() - timedelta(**age)
            )
        return log

    def tab(self, persona):
        response = self.get(persona, "candidate-mail-log-list", self.candidate.pk)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def board(self, persona):
        response = self.get(
            persona,
            "candidate-lists-cbv",
            self.stage.pk,
            self.recruitment.pk,
        )
        body = response.content.decode()
        self.assertIn(self.candidate.name, body)
        return body

    def assert_log(self, personas, subject, shown):
        check = self.assertIn if shown else self.assertNotIn
        for persona in personas:
            with self.subTest(persona=persona):
                check(subject, self.tab(persona))
                check(subject, self.board(persona))

    def test_the_managers_read_the_mails_to_their_candidate(self):
        self.assert_log((*self.managers, "hr_manager"), SUBJECT, True)

    def test_a_mail_from_before_the_candidate_is_not_theirs(self):
        EmailLog.objects.all().delete()
        self.log(OLD_SUBJECT, days=30)
        self.assert_log(self.managers, OLD_SUBJECT, False)
        self.assert_log(("hr_manager",), OLD_SUBJECT, True)

    def test_an_address_of_an_employee_shows_no_mail(self):
        self.employee.email = self.candidate.email.title()
        self.employee.save()
        self.assert_log(self.managers, SUBJECT, False)
        self.assert_log(("hr_manager",), SUBJECT, True)

    def test_the_work_address_of_an_employee_shows_no_mail(self):
        work_info = self.employee.employee_work_info
        work_info.email = self.candidate.email
        work_info.save()
        self.assert_log(self.managers, SUBJECT, False)
        self.assert_log(("hr_manager",), SUBJECT, True)

    def test_an_address_shared_with_a_candidate_of_others_shows_no_mail(self):
        Candidate.objects.filter(pk=self.second_candidate.pk).update(
            email=self.candidate.email, is_active=False
        )
        self.assert_log(self.managers, SUBJECT, False)
        self.assert_log(("hr_manager",), SUBJECT, True)

    def test_an_address_shared_between_own_candidates_still_shows_it(self):
        self.second.recruitment_managers.add(
            *self.recruitment.recruitment_managers.all()
        )
        Candidate.objects.filter(pk=self.second_candidate.pk).update(
            email=self.candidate.email
        )
        self.assert_log(("recruiter",), SUBJECT, True)

    def test_the_other_boards_follow_the_same_rule(self):
        """The property the onboarding list and the older boards print."""
        from horilla.horilla_middlewares import _thread_locals

        class Request:
            user = None

        for persona, shown in (("recruiter", False), ("hr_manager", True)):
            with self.subTest(persona=persona):
                self.employee.email = self.candidate.email
                self.employee.save()
                Request.user = self.client_as(persona).get("/").wsgi_request.user
                _thread_locals.request = Request
                try:
                    candidate = Candidate.objects.entire().get(pk=self.candidate.pk)
                    self.assertEqual(candidate.get_last_sent_mail is not None, shown)
                finally:
                    _thread_locals.request = None

    def test_a_posted_board_list_answers(self):
        response = self.post(
            "recruiter", "candidate-lists-cbv", self.stage.pk, self.recruitment.pk
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.candidate.name, response.content.decode())
        response = self.post(
            "manager_of_one", "candidate-lists-cbv", self.stage.pk, self.recruitment.pk
        )
        self.assertNotIn(self.candidate.name, response.content.decode())
