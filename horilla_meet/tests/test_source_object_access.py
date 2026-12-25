"""
``create-interview-google-meeting`` and ``create-pms-google-meeting`` copy an interview or a PMS
meeting into a ``GoogleMeeting``. They accept a caller-supplied id, so each must allow only a user
tied to the source record (interviewer or ``change_interviewschedule`` holder, manager or
``change_meetings`` holder), regardless of any Google Meet permission, and must never touch an
existing linked meeting on a rejected request.
"""

from datetime import date, time, timedelta
from unittest import mock

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from base.models import IntegrationApps
from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import make_candidate, make_recruitment
from horilla_meet.models import GoogleMeeting, InterviewMeetingLink, PmsMeetingLink
from pms.models import Meetings
from recruitment.models import InterviewSchedule


def _grant(user, *dotted):
    """
    Grant permissions to a user.

    Parameters:
        user (HorillaUser): The user receiving the permissions.
        *dotted (str): Permissions in ``app_label.codename`` form.

    Returns:
        None
    """
    for perm in dotted:
        app_label, codename = perm.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )


class SourceAccessBase(TestCase):
    def setUp(self):
        self.client.raise_request_exception = False
        event = {"id": "evt-mock", "hangoutLink": "https://meet.example/mock"}
        for target in ("create_calendar_event", "update_calendar_event"):
            patcher = mock.patch(f"horilla_meet.signals.{target}", return_value=event)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.company = make_company("Meet Source Co")
        IntegrationApps.objects.create(
            app_label="horilla_meet", is_enabled=True, company=None
        )
        self.owner_user = make_user("sourceowner")
        self.owner = make_employee(
            company=self.company, email="sourceowner@test.horilla", user=self.owner_user
        )
        self.outsider_user = make_user("outsider")
        self.outsider = make_employee(
            company=self.company, email="outsider@test.horilla", user=self.outsider_user
        )
        self.related_user = make_user("related")
        self.related = make_employee(
            company=self.company, email="related@test.horilla", user=self.related_user
        )

    def _existing_meeting(self, title="Original"):
        """
        Create a Google meeting owned by the source owner, bypassing the save signal.

        Parameters:
            title (str): Title of the meeting.

        Returns:
            GoogleMeeting: The created meeting.
        """
        return GoogleMeeting.objects.bulk_create(
            [
                GoogleMeeting(
                    employee_id=self.owner,
                    title=title,
                    description="Original description",
                    start_time=timezone.now() + timedelta(days=1),
                    meet_url="https://meet.example/abc",
                    event_id=f"evt-{title}",
                    duration=30,
                    attendees=[],
                )
            ]
        )[0]

    def _get(self, url_name, user, obj_id):
        """
        Call an endpoint as a user.

        Parameters:
            url_name (str): Name of the URL to reverse.
            user (HorillaUser): The user to log in as.
            obj_id (int | str): Value sent as the ``id`` query parameter.

        Returns:
            HttpResponse: The endpoint response.
        """
        self.client.force_login(user)
        return self.client.post(reverse(url_name), {"id": obj_id})


class InterviewGoogleMeetingAccessTests(SourceAccessBase):
    url_name = "create-interview-google-meeting"

    def setUp(self):
        super().setUp()
        recruitment = make_recruitment(company=self.company)
        candidate = make_candidate(
            recruitment=recruitment, email="candidate@test.horilla"
        )
        self.interview = InterviewSchedule.objects.create(
            candidate_id=candidate,
            interview_date=date.today() + timedelta(days=3),
            interview_time=time(10, 0),
            description="RESTRICTED-INTERVIEW-TEST",
        )
        self.interview.employee_id.add(self.owner)

    def test_unrelated_user_without_permissions_is_rejected(self):
        response = self._get(self.url_name, self.outsider_user, self.interview.pk)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(GoogleMeeting.objects.exists())
        self.assertFalse(InterviewMeetingLink.objects.exists())

    def test_rejected_request_leaves_linked_meeting_untouched(self):
        meeting = self._existing_meeting()
        InterviewMeetingLink.objects.create(interview=self.interview, meeting=meeting)
        response = self._get(self.url_name, self.outsider_user, self.interview.pk)
        self.assertEqual(response.status_code, 403)
        meeting.refresh_from_db()
        self.assertEqual(meeting.title, "Original")
        self.assertEqual(meeting.description, "Original description")

    def test_interviewer_can_create_without_meet_permission(self):
        response = self._get(self.url_name, self.owner_user, self.interview.pk)
        self.assertEqual(response.status_code, 200)
        link = InterviewMeetingLink.objects.get(interview=self.interview)
        self.assertEqual(link.meeting.description, "RESTRICTED-INTERVIEW-TEST")

    def test_change_interviewschedule_holder_can_create(self):
        _grant(self.related_user, "recruitment.change_interviewschedule")
        response = self._get(self.url_name, self.related_user, self.interview.pk)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(InterviewMeetingLink.objects.filter(interview=self.interview))

    def test_meet_permission_alone_is_rejected(self):
        for perm in (
            "horilla_meet.add_googlemeeting",
            "horilla_meet.change_googlemeeting",
        ):
            with self.subTest(perm=perm):
                user = make_user(f"meet_{perm.split('.')[1]}")
                make_employee(
                    company=self.company,
                    email=f"{user.username}@test.horilla",
                    user=user,
                )
                _grant(user, perm)
                response = self._get(self.url_name, user, self.interview.pk)
                self.assertEqual(response.status_code, 403)
                self.assertFalse(GoogleMeeting.objects.exists())
                self.assertFalse(InterviewMeetingLink.objects.exists())

    def test_invalid_id_returns_400(self):
        for bad in ("", "abc", "1; drop"):
            with self.subTest(bad=bad):
                response = self._get(self.url_name, self.owner_user, bad)
                self.assertEqual(response.status_code, 400)

    def test_missing_interview_returns_404(self):
        response = self._get(self.url_name, self.owner_user, self.interview.pk + 9999)
        self.assertEqual(response.status_code, 404)

    def test_error_response_hides_exception_text(self):
        with mock.patch(
            "horilla_meet.views._update_or_create_meeting",
            side_effect=RuntimeError("secret-internal-detail"),
        ):
            response = self._get(self.url_name, self.owner_user, self.interview.pk)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("secret-internal-detail", response.content.decode())

    def test_the_meeting_is_saved_without_a_row_lock(self):
        """``update_or_create`` runs SELECT ... FOR UPDATE, which PostgreSQL refuses on this
        manager (a 500 for every legitimate request there). SQLite ignores the lock, so this
        guards it on every database."""
        with mock.patch(
            "horilla_meet.views.GoogleMeeting.objects.update_or_create",
            side_effect=AssertionError("update_or_create takes a row lock"),
        ):
            response = self._get(self.url_name, self.owner_user, self.interview.pk)
        self.assertEqual(response.status_code, 200)


class PmsGoogleMeetingAccessTests(SourceAccessBase):
    url_name = "create-pms-google-meeting"

    def setUp(self):
        super().setUp()
        self.pms_meeting = Meetings.objects.create(
            title="RESTRICTED-PMS-TEST",
            date=timezone.now() + timedelta(days=2),
            company_id=self.company,
        )
        self.pms_meeting.employee_id.add(self.outsider)
        self.pms_meeting.manager.add(self.owner)

    def test_non_manager_without_permissions_is_rejected(self):
        response = self._get(self.url_name, self.outsider_user, self.pms_meeting.pk)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(GoogleMeeting.objects.exists())
        self.assertFalse(PmsMeetingLink.objects.exists())

    def test_rejected_request_leaves_linked_meeting_untouched(self):
        meeting = self._existing_meeting()
        PmsMeetingLink.objects.create(meeting=self.pms_meeting, google_meeting=meeting)
        response = self._get(self.url_name, self.outsider_user, self.pms_meeting.pk)
        self.assertEqual(response.status_code, 403)
        meeting.refresh_from_db()
        self.assertEqual(meeting.title, "Original")

    def test_manager_can_create_without_meet_permission(self):
        response = self._get(self.url_name, self.owner_user, self.pms_meeting.pk)
        self.assertEqual(response.status_code, 200)
        link = PmsMeetingLink.objects.get(meeting=self.pms_meeting)
        self.assertEqual(link.google_meeting.title, "RESTRICTED-PMS-TEST")

    def test_change_meetings_holder_can_create(self):
        _grant(self.related_user, "pms.change_meetings")
        response = self._get(self.url_name, self.related_user, self.pms_meeting.pk)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(PmsMeetingLink.objects.filter(meeting=self.pms_meeting))

    def test_meet_permission_alone_is_rejected(self):
        for perm in (
            "horilla_meet.add_googlemeeting",
            "horilla_meet.change_googlemeeting",
        ):
            with self.subTest(perm=perm):
                user = make_user(f"pmsmeet_{perm.split('.')[1]}")
                make_employee(
                    company=self.company,
                    email=f"{user.username}@test.horilla",
                    user=user,
                )
                _grant(user, perm)
                response = self._get(self.url_name, user, self.pms_meeting.pk)
                self.assertEqual(response.status_code, 403)
                self.assertFalse(GoogleMeeting.objects.exists())
                self.assertFalse(PmsMeetingLink.objects.exists())

    def test_invalid_id_returns_400(self):
        for bad in ("", "abc"):
            with self.subTest(bad=bad):
                response = self._get(self.url_name, self.owner_user, bad)
                self.assertEqual(response.status_code, 400)

    def test_missing_meeting_returns_404(self):
        response = self._get(self.url_name, self.owner_user, self.pms_meeting.pk + 9999)
        self.assertEqual(response.status_code, 404)
