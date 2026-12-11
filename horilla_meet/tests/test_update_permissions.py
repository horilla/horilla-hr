"""
Editing an existing Google Meet meeting or Google Cloud credential needs the change permission.

``update-gmeet/<pk>/`` and ``update-gmeet-credentials/<pk>/`` share a view with the create route and
were gated by the ``add_*`` permission alone, so a user who could only create could rewrite any
existing record. A meeting is also personal: only its owner may change it, and a save never moves it
to another employee.
"""

from datetime import timedelta

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from base.models import IntegrationApps
from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.company import CompanyFilterTestMixin
from horilla_meet.models import GoogleCloudCredential, GoogleMeeting

HX = {"HTTP_HX_REQUEST": "true"}


def _grant(user, *dotted):
    for perm in dotted:
        app_label, codename = perm.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )


class MeetUpdateAccessBase(TestCase):
    def setUp(self):
        self.client.raise_request_exception = False
        self.company = make_company("Meet Access Co")
        IntegrationApps.objects.create(
            app_label="horilla_meet", is_enabled=True, company=None
        )
        self.owner_user = make_user("meetowner")
        self.owner = make_employee(
            company=self.company, email="meetowner@test.horilla", user=self.owner_user
        )
        self.actor_user = make_user("meetactor")
        self.actor = make_employee(
            company=self.company, email="meetactor@test.horilla", user=self.actor_user
        )


class GoogleMeetingUpdateAccessTests(MeetUpdateAccessBase):
    def setUp(self):
        super().setUp()
        self.meeting = GoogleMeeting.objects.bulk_create(
            [
                GoogleMeeting(
                    employee_id=self.owner,
                    title="Original",
                    description="Original description",
                    start_time=timezone.now() + timedelta(days=1),
                    meet_url="https://meet.example/abc",
                    event_id="evt-1",
                    duration=30,
                    attendees=[],
                )
            ]
        )[0]
        self.url = reverse("update-gmeet", kwargs={"pk": self.meeting.pk})

    def _post(self, user):
        self.client.force_login(user)
        return self.client.post(
            self.url,
            {
                "title": "Hijacked",
                "description": "Changed",
                "start_time": (timezone.now() + timedelta(days=2)).strftime(
                    "%Y-%m-%dT%H:%M"
                ),
                "duration": 45,
                "attendees": ["meetowner@test.horilla"],
            },
            **HX,
        )

    def assertUntouched(self):
        self.meeting.refresh_from_db()
        self.assertEqual(self.meeting.title, "Original")
        self.assertEqual(self.meeting.description, "Original description")
        self.assertEqual(self.meeting.employee_id, self.owner)

    def test_add_only_user_cannot_edit_someone_elses_meeting(self):
        _grant(self.actor_user, "horilla_meet.add_googlemeeting")
        self._post(self.actor_user)
        self.assertUntouched()

    def test_change_permission_holder_can_edit_and_the_owner_is_kept(self):
        _grant(self.actor_user, "horilla_meet.change_googlemeeting")
        self._post(self.actor_user)
        self.meeting.refresh_from_db()
        self.assertEqual(self.meeting.title, "Hijacked")
        self.assertEqual(self.meeting.employee_id, self.owner)

    def test_add_only_user_cannot_open_the_edit_form(self):
        _grant(self.actor_user, "horilla_meet.add_googlemeeting")
        self.client.force_login(self.actor_user)
        response = self.client.get(self.url, **HX)
        self.assertNotIn("Original", response.content.decode())

    def test_owner_with_change_permission_can_edit_and_keeps_ownership(self):
        _grant(
            self.owner_user,
            "horilla_meet.add_googlemeeting",
            "horilla_meet.change_googlemeeting",
        )
        self._post(self.owner_user)
        self.meeting.refresh_from_db()
        self.assertEqual(self.meeting.title, "Hijacked")
        self.assertEqual(self.meeting.employee_id, self.owner)

    def test_owner_with_add_permission_only_cannot_edit(self):
        _grant(self.owner_user, "horilla_meet.add_googlemeeting")
        self._post(self.owner_user)
        self.assertUntouched()


class GoogleCloudCredentialUpdateAccessTests(MeetUpdateAccessBase):
    def setUp(self):
        super().setUp()
        self.credential = GoogleCloudCredential.objects.create(
            project_id="original-project",
            client_id="cid",
            client_secret="csecret",
            redirect_uris="https://a.example/",
            company_id=self.company,
        )
        self.url = reverse(
            "update-gmeet-credentials", kwargs={"pk": self.credential.pk}
        )

    def _post(self, user):
        self.client.force_login(user)
        return self.client.post(
            self.url,
            {
                "project_id": "changed-project",
                "client_id": "cid",
                "client_secret": "csecret",
                "redirect_uris": "https://a.example/",
                "company_id": self.company.pk,
            },
            **HX,
        )

    def test_add_only_user_cannot_edit_an_existing_credential(self):
        _grant(self.actor_user, "horilla_meet.add_googlecloudcredential")
        self._post(self.actor_user)
        self.credential.refresh_from_db()
        self.assertEqual(self.credential.project_id, "original-project")

    def test_add_only_user_cannot_open_the_edit_form(self):
        _grant(self.actor_user, "horilla_meet.add_googlecloudcredential")
        self.client.force_login(self.actor_user)
        response = self.client.get(self.url, **HX)
        self.assertNotIn("original-project", response.content.decode())

    def test_change_permission_allows_the_edit(self):
        _grant(
            self.actor_user,
            "horilla_meet.add_googlecloudcredential",
            "horilla_meet.change_googlecloudcredential",
        )
        self._post(self.actor_user)
        self.credential.refresh_from_db()
        self.assertEqual(self.credential.project_id, "changed-project")

    def test_change_only_user_cannot_create_a_credential(self):
        _grant(self.actor_user, "horilla_meet.change_googlecloudcredential")
        self.client.force_login(self.actor_user)
        before = GoogleCloudCredential.objects.count()
        self.client.post(
            reverse("create-gmeet-credentials"),
            {
                "project_id": "new-project",
                "client_id": "x",
                "client_secret": "y",
                "redirect_uris": "https://b.example/",
                "company_id": self.company.pk,
            },
            **HX,
        )
        self.assertEqual(GoogleCloudCredential.objects.count(), before)


class GoogleMeetingCompanyScopeTests(CompanyFilterTestMixin, TestCase):
    def setUp(self):
        self.company_a = make_company("Scope Co A")
        self.company_b = make_company("Scope Co B")
        self.employee_a = make_employee(
            company=self.company_a, email="scopea@test.horilla"
        )
        self.employee_b = make_employee(
            company=self.company_b, email="scopeb@test.horilla"
        )
        rows = [
            GoogleMeeting(
                employee_id=employee,
                title=title,
                description="d",
                start_time=timezone.now() + timedelta(days=1),
                meet_url="https://meet.example/abc",
                event_id=title,
                duration=30,
                attendees=[],
            )
            for employee, title in (
                (self.employee_a, "meeting-a"),
                (self.employee_b, "meeting-b"),
            )
        ]
        GoogleMeeting.objects.bulk_create(rows)

    def test_the_selected_company_limits_the_meetings(self):
        self.set_company_context(self.company_a.pk)
        self.assertEqual(
            list(GoogleMeeting.objects.values_list("title", flat=True)), ["meeting-a"]
        )

    def test_entire_still_reaches_every_company(self):
        self.set_company_context(self.company_a.pk)
        self.assertEqual(GoogleMeeting.objects.entire().count(), 2)


class GoogleMeetDeleteAccessTests(MeetUpdateAccessBase):
    def setUp(self):
        super().setUp()
        self.meeting = GoogleMeeting.objects.bulk_create(
            [
                GoogleMeeting(
                    employee_id=self.owner,
                    title="Keep me",
                    description="Original description",
                    start_time=timezone.now() + timedelta(days=1),
                    meet_url="https://meet.example/abc",
                    event_id=None,
                    duration=30,
                    attendees=[],
                )
            ]
        )[0]
        self.url = reverse("delete-google-meet", kwargs={"id": self.meeting.pk})
        self.credential = GoogleCloudCredential.objects.create(
            client_id="cid",
            client_secret="csecret",
            redirect_uris="https://a.example/",
            company_id=self.company,
        )

    def test_a_user_without_delete_permission_cannot_delete_a_meeting(self):
        self.client.force_login(self.actor_user)
        self.client.post(self.url, **HX)
        self.assertTrue(GoogleMeeting.objects.filter(pk=self.meeting.pk).exists())

    def test_the_owner_with_delete_permission_can_delete(self):
        _grant(self.owner_user, "horilla_meet.delete_googlemeeting")
        self.client.force_login(self.owner_user)
        self.client.post(self.url, **HX)
        self.assertFalse(GoogleMeeting.objects.filter(pk=self.meeting.pk).exists())

    def test_the_credential_delete_permission_is_the_real_codename(self):
        _grant(self.actor_user, "horilla_meet.delete_googlecloudcredential")
        self.client.force_login(self.actor_user)
        self.client.post(
            reverse(
                "delete-gmeet-credentials", kwargs={"obj_id": self.credential.pk}
            ),
            **HX,
        )
        self.assertFalse(
            GoogleCloudCredential.objects.filter(pk=self.credential.pk).exists()
        )

    def test_the_credential_delete_needs_the_permission(self):
        self.client.force_login(self.actor_user)
        self.client.post(
            reverse(
                "delete-gmeet-credentials", kwargs={"obj_id": self.credential.pk}
            ),
            **HX,
        )
        self.assertTrue(
            GoogleCloudCredential.objects.filter(pk=self.credential.pk).exists()
        )
