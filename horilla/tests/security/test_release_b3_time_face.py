"""Face registration: a request is decided once, and nobody eases the check for oneself."""

from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from facedetection import services
from facedetection.models import (
    EmployeeFacePolicy,
    FaceDetection,
    FaceEvent,
    FaceRegistrationRequest,
)
from facedetection.services import FaceError
from horilla.tests.security.base import grant_app_permissions
from horilla.tests.security.test_release_b3_time_requests import TimeCase


class RegistrationTests(TimeCase):
    def setUp(self):
        FaceDetection.objects.create(
            company_id=self.company_a,
            start=True,
            require_authorization=True,
            authorization_method="request",
        )
        # The people who are told are another test's subject.
        patcher = patch.object(services, "_notify_employee")
        self.told = patcher.start()
        self.addCleanup(patcher.stop)

    def waiting(self, person, status=FaceRegistrationRequest.REQUESTED):
        return FaceRegistrationRequest.objects.create(
            employee_id=person, method=FaceDetection.REQUEST, status=status
        )

    def test_two_copies_of_a_request_are_decided_once(self):
        for second in (True, False):
            with self.subTest(second=second):
                row = self.waiting(self.report)
                self.told.reset_mock()
                copies = [
                    FaceRegistrationRequest.objects.get(pk=row.pk) for _n in range(2)
                ]
                services.decide_request(self.manager, copies[0], not second)
                with self.assertRaises(FaceError):
                    services.decide_request(self.manager, copies[1], second)
                row.refresh_from_db()
                self.assertEqual(row.status, "rejected" if second else "approved")
                self.assertEqual(self.told.call_count, 1)

    def test_a_held_scan_is_handled_once(self):
        row = self.waiting(self.report, FaceRegistrationRequest.SCANNED)
        copies = [FaceRegistrationRequest.objects.get(pk=row.pk) for _n in range(2)]
        FaceEvent.objects.all().delete()
        services.decide_scan(self.manager, copies[0], False, channel="")
        with self.assertRaises(FaceError):
            services.decide_scan(self.manager, copies[1], False, channel="")
        self.assertEqual(FaceEvent.objects.filter(action="rejected").count(), 1)

    def test_nobody_decides_on_the_own_request(self):
        row = self.waiting(self.hr)
        with self.assertRaises(FaceError):
            services.decide_request(self.hr, row, True)
        services.decide_request(self.superuser, row, True)
        row.refresh_from_db()
        self.assertEqual(row.status, "approved")


class OwnCheckTests(TimeCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        grant_app_permissions(cls.hr_user, ("facedetection",))

    def act(self, persona, name, person, **data):
        browser = self.client_as(persona)
        session = browser.session
        session["selected_company"] = str(self.company_a.pk)
        session.save()
        return browser.post(reverse(name, args=[person.pk]), data)

    def passes(self, person):
        return EmployeeFacePolicy.objects.filter(
            employee_id=person, bypass_until__gt=timezone.now()
        ).exists()

    def test_the_own_check_is_not_eased(self):
        for persona, person, saved in (
            ("hr_manager", self.hr, False),
            ("hr_manager", self.report, True),
            ("superuser", self.superuser, True),
        ):
            with self.subTest(persona, person=str(person)):
                self.act(persona, "face-employee-action", person, action="bypass")
                self.assertEqual(self.passes(person), saved)
                self.act(
                    persona,
                    "face-employee-set",
                    person,
                    face_mode=EmployeeFacePolicy.SKIP,
                )
                self.assertEqual(
                    EmployeeFacePolicy.objects.filter(employee_id=person)
                    .exclude(face_mode="inherit")
                    .exists(),
                    saved,
                )
        self.assertEqual(len(self.own_notes(self.superuser)), 2)
