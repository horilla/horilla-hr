"""
The attendees field offers candidates to people who may read them.
"""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from horilla.testkit.factories import make_candidate, make_recruitment
from horilla_meet.models import GoogleMeeting
from horilla_meet.tests.test_update_permissions import (
    HX,
    MeetUpdateAccessBase,
    _grant,
)


class CandidateChoiceTests(MeetUpdateAccessBase):
    MAIL = "secret.candidate@example.test"

    def setUp(self):
        super().setUp()
        self.recruitment = make_recruitment(company=self.company)
        self.candidate = make_candidate(
            recruitment=self.recruitment, name="SECRETNAME", email=self.MAIL
        )
        self.meeting = GoogleMeeting.objects.bulk_create(
            [
                GoogleMeeting(
                    employee_id=self.owner,
                    title="Interview",
                    description="x",
                    start_time=timezone.now() + timedelta(days=1),
                    meet_url="https://meet.example/abc",
                    event_id="evt-1",
                    duration=30,
                    attendees=["meetowner@test.horilla"],
                )
            ]
        )[0]
        self.urls = (
            reverse("create-gmeet"),
            reverse("update-gmeet", args=[self.meeting.pk]),
        )
        _grant(
            self.actor_user,
            "horilla_meet.add_googlemeeting",
            "horilla_meet.change_googlemeeting",
        )

    def page(self, url):
        self.client.force_login(self.actor_user)
        response = self.client.get(url, **HX)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("meetowner@test.horilla", body)
        return body

    def save(self, *attendees):
        self.client.force_login(self.actor_user)
        self.client.post(
            self.urls[1],
            {
                "title": "Interview",
                "description": "x",
                "start_time": (timezone.now() + timedelta(days=2)).strftime(
                    "%Y-%m-%dT%H:%M"
                ),
                "duration": 45,
                "attendees": attendees,
            },
            **HX,
        )
        self.meeting.refresh_from_db()
        return self.meeting.attendees

    def test_candidates_are_not_offered_without_access_to_them(self):
        for url in self.urls:
            with self.subTest(url=url):
                body = self.page(url)
                self.assertNotIn(self.MAIL, body)
                self.assertNotIn("SECRETNAME", body)
        self.assertNotIn(self.MAIL, self.save(self.MAIL))

    def test_the_view_permission_offers_them(self):
        _grant(self.actor_user, "recruitment.view_candidate")
        for url in self.urls:
            with self.subTest(url=url):
                self.assertIn(self.MAIL, self.page(url))
        self.assertEqual(self.save(self.MAIL), [self.MAIL])

    def test_the_recruitment_manager_is_offered_their_candidates(self):
        self.recruitment.recruitment_managers.add(self.actor)
        for url in self.urls:
            with self.subTest(url=url):
                self.assertIn(self.MAIL, self.page(url))

    def test_an_attendee_already_invited_is_kept(self):
        GoogleMeeting.objects.filter(pk=self.meeting.pk).update(attendees=[self.MAIL])
        self.assertEqual(
            self.save(self.MAIL, "meetowner@test.horilla"),
            [self.MAIL, "meetowner@test.horilla"],
        )
