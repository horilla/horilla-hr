"""
The Application Tracking setting decides whether candidates may sign in.

A company with no setting, or with it switched off, has the portal closed.
"""

from django.core import mail
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from horilla.testkit import make_employee, make_user
from horilla.testkit.factories import make_candidate, make_company, make_recruitment
from recruitment.models import RecruitmentGeneralSetting

PASSWORD = "Right-Pass-123"


@override_settings(HORILLA_TRUSTED_PROXIES=[])
class ApplicationTrackingSettingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.company = make_company("Track Co")
        self.recruitment = make_recruitment(company=self.company)
        self.candidate = make_candidate(
            recruitment=self.recruitment, email="tracked@test.horilla"
        )
        self.candidate.issue_portal_password(PASSWORD)
        self.login_url = reverse("candidate-login")

    def _set(self, company, enabled):
        return RecruitmentGeneralSetting.objects.update_or_create(
            company_id=company, defaults={"candidate_self_tracking": enabled}
        )[0]

    def _login(self, client=None):
        return (client or self.client).post(
            self.login_url, {"email": "tracked@test.horilla", "password": PASSWORD}
        )

    def test_default_without_a_setting_is_off(self):
        self.assertFalse(self.candidate.self_tracking_enabled())
        self.assertFalse(self.candidate.has_portal_access)

    def test_login_is_refused_without_a_setting(self):
        response = self._login()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("candidate_id", self.client.session)
        self.assertContains(
            response, "access to application tracking has been disabled"
        )

    def test_login_is_refused_when_switched_off(self):
        self._set(self.company, False)
        response = self._login()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("candidate_id", self.client.session)

    def test_login_works_when_switched_on(self):
        self._set(self.company, True)
        response = self._login()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.session["candidate_id"], self.candidate.pk)

    def test_another_companys_setting_does_not_apply(self):
        self._set(make_company("Other Co"), True)
        self.assertFalse(self.candidate.self_tracking_enabled())
        self.assertEqual(self._login().status_code, 200)

    def test_signed_in_candidate_is_cut_off_when_switched_off(self):
        setting = self._set(self.company, True)
        self._login()
        setting.candidate_self_tracking = False
        setting.save()
        response = self.client.get(reverse("candidate-self-status-tracking"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("disabled=1", response.url)
        self.assertNotIn("candidate_id", self.client.session)

    def test_switching_back_on_restores_access(self):
        setting = self._set(self.company, False)
        self.assertEqual(self._login().status_code, 200)
        setting.candidate_self_tracking = True
        setting.save()
        self.assertEqual(self._login().status_code, 302)


class SendInvitationSettingTests(TestCase):
    def setUp(self):
        self.company = make_company("Invite Co")
        self.admin = make_user("invite_admin", is_superuser=True)
        make_employee(
            company=self.company, email="invite_admin@test.horilla", user=self.admin
        )
        self.client = Client()
        self.client.force_login(self.admin)
        self.candidate = make_candidate(
            recruitment=make_recruitment(company=self.company),
            email="invitee@test.horilla",
        )
        self.url = reverse("candidate-send-invitation", args=[self.candidate.pk])

    def test_no_invitation_when_off(self):
        self.client.post(self.url)
        self.assertEqual(len(mail.outbox), 0)
        self.candidate.refresh_from_db()
        self.assertFalse(self.candidate.portal_password)

    def test_invitation_sent_when_on(self):
        RecruitmentGeneralSetting.objects.create(
            company_id=self.company, candidate_self_tracking=True
        )
        self.client.post(self.url)
        self.assertEqual(len(mail.outbox), 1)
        self.candidate.refresh_from_db()
        self.assertTrue(self.candidate.portal_password)
