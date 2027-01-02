"""Face policy, registration authorization and punch verification, with a fake engine."""

import shutil
import tempfile
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from base.models import PunchTreatment
from employee.models import EmployeeWorkInformation
from facedetection import services
from facedetection.engine import set_engine
from facedetection.models import (
    EmployeeFaceDetection,
    EmployeeFacePolicy,
    FaceChallenge,
    FaceDetection,
    FaceEvent,
    FaceRegistrationRequest,
)
from facedetection.services import FaceError
from facedetection.tests.fakes import FakeEngine, photo
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA)
class FaceTestBase(TestCase):
    """A company with an admin, a manager and two employees, one of them reporting to the manager."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        set_selected_company(None)
        set_engine(FakeEngine())
        self.addCleanup(set_engine, None)
        self.company = make_company("Face Co")
        self.admin = make_employee(
            company=self.company,
            email="admin@test.horilla",
            user=make_user("face_admin", is_superuser=True),
        )
        self.manager = make_employee(
            company=self.company, email="mgr@test.horilla", user=make_user("face_mgr")
        )
        self.alice = make_employee(
            company=self.company, email="alice@test.horilla", user=make_user("alice")
        )
        self.bob = make_employee(
            company=self.company, email="bob@test.horilla", user=make_user("bob")
        )
        EmployeeWorkInformation.objects.filter(employee_id=self.alice).update(
            reporting_manager_id=self.manager
        )
        self.alice = self.fresh(self.alice)
        self.policy = FaceDetection.objects.create(company_id=self.company, start=True)

    def fresh(self, employee):
        from employee.models import Employee

        return Employee.objects.select_related("employee_work_info").get(pk=employee.pk)

    def set_policy(self, **fields):
        for name, value in fields.items():
            setattr(self.policy, name, value)
        self.policy.save()

    def challenge(self, employee, purpose):
        return services.issue_challenge(employee, purpose).token

    def enrol(self, employee, person=None, grant=None):
        person = person or employee.email.split("@")[0]
        return services.register(
            employee,
            photo(person),
            photo(person, yaw=0.4),
            self.challenge(employee, FaceChallenge.REGISTER),
            grant_token=grant,
        )


class PolicyTests(FaceTestBase):
    def test_nothing_is_required_when_detection_is_off(self):
        self.set_policy(start=False)
        self.assertFalse(services.face_required_for(self.fresh(self.alice)))

    def test_employee_is_required_by_default_and_web_is_never_face_checked(self):
        self.assertTrue(services.face_required_for(self.fresh(self.alice)))
        self.assertFalse(
            services.face_required_for(self.fresh(self.alice), services.WEB)
        )

    def test_admins_and_managers_are_exempt_until_the_company_says_otherwise(self):
        self.assertFalse(services.face_required_for(self.fresh(self.admin)))
        self.assertFalse(services.face_required_for(self.fresh(self.manager)))
        self.set_policy(verify_privileged=True)
        self.assertTrue(services.face_required_for(self.fresh(self.admin)))
        self.assertTrue(services.face_required_for(self.fresh(self.manager)))

    def test_employee_setting_beats_treatment_beats_company(self):
        PunchTreatment.objects.create(company_id=self.company, face_mode="skip")
        self.assertFalse(services.face_required_for(self.fresh(self.bob)))
        EmployeeFacePolicy.objects.create(employee_id=self.bob, face_mode="required")
        self.assertTrue(services.face_required_for(self.fresh(self.bob)))

    def test_a_scoped_treatment_can_require_face_for_a_manager(self):
        PunchTreatment.objects.create(company_id=self.company, face_mode="required")
        self.assertTrue(services.face_required_for(self.fresh(self.manager)))

    def test_bypass_switches_face_off_until_it_expires(self):
        services.grant_bypass(self.admin, self.alice, hours=2)
        self.assertFalse(services.face_required_for(self.fresh(self.alice)))
        EmployeeFacePolicy.objects.filter(employee_id=self.alice).update(
            bypass_until=timezone.now() - timedelta(minutes=1)
        )
        self.assertTrue(services.face_required_for(self.fresh(self.alice)))

    def test_web_is_blocked_only_when_the_company_says_so_and_face_applies(self):
        self.set_policy(block_web_checkin=False)
        self.assertFalse(services.web_checkin_blocked(self.fresh(self.alice)))
        self.set_policy(block_web_checkin=True)
        self.assertTrue(services.web_checkin_blocked(self.fresh(self.alice)))
        self.assertFalse(
            services.web_checkin_blocked(self.fresh(self.admin))
        )  # exempt from face, so not blocked

    def test_explicit_web_setting_wins_both_ways(self):
        self.set_policy(block_web_checkin=True)
        EmployeeFacePolicy.objects.create(employee_id=self.alice, web_checkin="allow")
        self.assertFalse(services.web_checkin_blocked(self.fresh(self.alice)))
        self.set_policy(block_web_checkin=False)
        EmployeeFacePolicy.objects.create(employee_id=self.bob, web_checkin="block")
        self.assertTrue(services.web_checkin_blocked(self.fresh(self.bob)))

    def test_bypass_also_frees_the_web(self):
        self.set_policy(block_web_checkin=True)
        services.grant_bypass(self.admin, self.alice)
        self.assertFalse(services.web_checkin_blocked(self.fresh(self.alice)))


class RegistrationTests(FaceTestBase):
    def test_self_registration_when_authorization_is_off(self):
        face = self.enrol(self.alice)
        self.assertTrue(face.embedding)
        self.assertEqual(services.registration_status(self.alice), services.REGISTERED)
        self.assertEqual(
            FaceEvent.objects.filter(
                employee_id=self.alice, action="registered"
            ).count(),
            1,
        )

    def test_template_is_sealed_and_never_the_raw_vector(self):
        face = self.enrol(self.alice)
        self.assertNotIn(b"alice", bytes(face.embedding))
        self.assertEqual(len(services.crypto.unseal(face.embedding)), 128)

    def test_registration_needs_a_challenge_used_once(self):
        token = self.challenge(self.alice, FaceChallenge.REGISTER)
        services.register(self.alice, photo("alice"), photo("alice", yaw=0.4), token)
        with self.assertRaises(FaceError) as caught:
            services.register(
                self.alice, photo("alice"), photo("alice", yaw=0.4), token
            )
        self.assertEqual(caught.exception.code, "challenge_invalid")

    def test_a_still_photo_fails_liveness(self):
        with self.assertRaises(FaceError) as caught:
            services.register(
                self.alice,
                photo("alice"),
                photo("alice"),
                self.challenge(self.alice, FaceChallenge.REGISTER),
            )
        self.assertEqual(caught.exception.code, "face_liveness_failed")
        self.assertEqual(services.registration_status(self.alice), services.FAILED)

    def test_the_turned_photo_must_be_the_same_person(self):
        with self.assertRaises(FaceError) as caught:
            services.register(
                self.alice,
                photo("alice"),
                photo("bob", yaw=0.4),
                self.challenge(self.alice, FaceChallenge.REGISTER),
            )
        self.assertEqual(caught.exception.code, "face_liveness_failed")

    def test_three_photos_straight_then_each_side_register(self):
        face = services.register(
            self.alice,
            photo("alice"),
            photo("alice", yaw=0.4),
            self.challenge(self.alice, FaceChallenge.REGISTER),
            turned_other=photo("alice", yaw=-0.4),
        )
        self.assertTrue(face.embedding)
        self.assertEqual(services.registration_status(self.alice), services.REGISTERED)

    def test_both_turns_to_the_same_side_are_refused(self):
        with self.assertRaises(FaceError) as caught:
            services.register(
                self.alice,
                photo("alice"),
                photo("alice", yaw=0.4),
                self.challenge(self.alice, FaceChallenge.REGISTER),
                turned_other=photo("alice", yaw=0.5),
            )
        self.assertEqual(caught.exception.code, "face_liveness_failed")

    def test_a_half_hearted_second_turn_is_refused(self):
        with self.assertRaises(FaceError) as caught:
            services.register(
                self.alice,
                photo("alice"),
                photo("alice", yaw=0.4),
                self.challenge(self.alice, FaceChallenge.REGISTER),
                turned_other=photo("alice", yaw=-0.05),
            )
        self.assertEqual(caught.exception.code, "face_liveness_failed")

    def test_the_third_photo_must_be_the_same_person(self):
        with self.assertRaises(FaceError) as caught:
            services.register(
                self.alice,
                photo("alice"),
                photo("alice", yaw=0.4),
                self.challenge(self.alice, FaceChallenge.REGISTER),
                turned_other=photo("bob", yaw=-0.4),
            )
        self.assertEqual(caught.exception.code, "face_liveness_failed")

    def test_photo_quality_is_checked(self):
        for bad, code in (
            (photo("alice", faces=0), "face_not_found"),
            (photo("alice", faces=2), "face_multiple"),
            (photo("alice", width=30), "face_too_small"),
            (photo("alice", sharp=2), "face_blurry"),
        ):
            with self.subTest(code=code), self.assertRaises(FaceError) as caught:
                services.register(
                    self.alice,
                    bad,
                    photo("alice", yaw=0.4),
                    self.challenge(self.alice, FaceChallenge.REGISTER),
                )
            self.assertEqual(caught.exception.code, code)

    def test_one_face_cannot_belong_to_two_employees(self):
        self.enrol(self.alice, person="shared")
        with self.assertRaises(FaceError) as caught:
            self.enrol(self.bob, person="shared")
        self.assertEqual(caught.exception.code, "face_duplicate")

    def test_registering_again_replaces_the_template_when_allowed(self):
        self.enrol(self.alice)
        self.enrol(self.alice, person="alice")
        self.assertEqual(
            EmployeeFaceDetection.objects.filter(employee_id=self.alice).count(), 1
        )

    def test_registration_is_refused_when_detection_is_off(self):
        self.set_policy(start=False)
        with self.assertRaises(FaceError) as caught:
            self.enrol(self.alice)
        self.assertEqual(caught.exception.code, "disabled")


class AuthorizationTests(FaceTestBase):
    def setUp(self):
        super().setUp()
        self.set_policy(require_authorization=True)

    def refused(self, employee, grant=None):
        with self.assertRaises(FaceError) as caught:
            self.enrol(employee, grant=grant)
        return caught.exception.code

    def test_an_employee_cannot_register_alone(self):
        self.assertEqual(self.refused(self.alice), "authorization_required")
        self.assertFalse(EmployeeFaceDetection.objects.exists())

    def test_assisted_grant_lets_one_registration_through(self):
        token = services.issue_grant(self.manager, self.alice)
        face = self.enrol(self.alice, grant=token)
        self.assertEqual(face.authorized_by, self.manager)
        self.assertEqual(FaceRegistrationRequest.objects.get().status, "used")
        # the same grant cannot be replayed to replace the face
        self.assertEqual(
            self.refused(self.alice, grant=token), "authorization_required"
        )

    def test_grant_expires(self):
        token = services.issue_grant(self.manager, self.alice)
        FaceRegistrationRequest.objects.update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(
            self.refused(self.alice, grant=token), "authorization_required"
        )

    def test_grant_is_bound_to_its_employee(self):
        token = services.issue_grant(self.admin, self.alice)
        self.assertEqual(self.refused(self.bob, grant=token), "authorization_required")

    def test_only_the_reporting_manager_or_an_admin_can_authorize(self):
        with self.assertRaises(FaceError):
            services.issue_grant(self.manager, self.bob)  # not bob's manager
        with self.assertRaises(FaceError):
            services.issue_grant(self.alice, self.alice)  # never yourself
        self.assertTrue(services.issue_grant(self.admin, self.bob))

    def test_approval_request_flow(self):
        self.set_policy(authorization_method="request")
        request = services.request_registration(self.alice)
        self.assertEqual(services.registration_status(self.alice), services.REQUESTED)
        self.assertEqual(self.refused(self.alice), "authorization_required")
        with self.assertRaises(FaceError):
            services.decide_request(
                self.bob, request, True
            )  # a colleague cannot approve
        services.decide_request(self.manager, request, True)
        self.assertEqual(services.registration_status(self.alice), services.IN_PROGRESS)
        face = self.enrol(self.alice)
        self.assertEqual(face.authorized_by, self.manager)
        self.assertEqual(services.registration_status(self.alice), services.REGISTERED)

    def test_rejected_request_does_not_open_registration(self):
        self.set_policy(authorization_method="request")
        request = services.request_registration(self.alice)
        services.decide_request(self.admin, request, False)
        self.assertEqual(self.refused(self.alice), "authorization_required")

    def test_pending_requests_are_scoped_to_what_the_approver_manages(self):
        self.set_policy(authorization_method="request")
        services.request_registration(self.alice)
        services.request_registration(self.bob)
        self.assertEqual(
            [r.employee_id for r in services.pending_requests_for(self.manager)],
            [self.alice],
        )
        self.assertEqual(services.pending_requests_for(self.admin).count(), 2)

    def test_first_admin_can_enrol_without_authorization_once(self):
        self.enrol(self.admin)
        self.assertEqual(services.registration_status(self.admin), services.REGISTERED)
        self.assertEqual(
            self.refused(self.admin), "authorization_required"
        )  # replacing needs another admin

    def test_nobody_can_replace_their_face_alone(self):
        services.issue_grant(self.admin, self.alice)
        token = services.issue_grant(self.admin, self.alice)
        self.enrol(self.alice, grant=token)
        self.assertEqual(self.refused(self.alice), "authorization_required")


class RequestNoticeTests(FaceTestBase):
    """Who is told that a registration waits: the people who can decide it, and nobody else."""

    def setUp(self):
        super().setUp()
        self.set_policy(
            require_authorization=True, authorization_method=FaceDetection.REQUEST
        )

    def told(self):
        from notifications.models import Notification

        return sorted(
            Notification.objects.filter(verb=services.REQUEST_VERB).values_list(
                "recipient__username", flat=True
            )
        )

    def person(self, name, company=None, **user):
        return make_employee(
            company=company or self.company,
            email=f"{name}@test.horilla",
            user=make_user(name, **user),
        )

    def test_the_manager_and_the_admin_are_told_once(self):
        with self.assertNoLogs("facedetection.services", level="ERROR"):
            services.request_registration(self.alice)
            services.request_registration(self.alice)
        self.assertEqual(self.told(), ["face_admin", "face_mgr"])

    def test_a_scan_sent_for_approval_tells_them_too(self):
        with self.assertNoLogs("facedetection.services", level="ERROR"):
            services.register(
                self.alice,
                photo("alice"),
                photo("alice", yaw=0.4),
                self.challenge(self.alice, FaceChallenge.REGISTER),
                hold=True,
            )
        self.assertEqual(self.told(), ["face_admin", "face_mgr"])

    def test_the_notice_names_the_employee_and_opens_the_page(self):
        from django.urls import reverse

        from notifications.models import Notification

        services.request_registration(self.alice)
        notice = Notification.objects.get(recipient=self.manager.employee_user_id)
        self.assertEqual(notice.actor, self.alice.employee_user_id)
        self.assertEqual(notice.data["verb_params"], {"employee": str(self.alice)})
        self.assertEqual(notice.data["redirect"], reverse("face-registrations"))

    def test_someone_holding_the_face_permission_is_told(self):
        from django.contrib.auth.models import Permission

        helper = self.person("face_helper")
        helper.employee_user_id.user_permissions.add(
            Permission.objects.get(
                codename="change_facedetection",
                content_type__app_label="facedetection",
            )
        )
        services.request_registration(self.bob)
        self.assertEqual(self.told(), ["face_admin", "face_helper"])

    def test_admins_who_do_not_see_the_request_are_not_told(self):
        self.person("other_admin", make_company("Other Face Co"), is_superuser=True)
        gone = self.person("gone_admin", is_superuser=True)
        type(gone.employee_user_id).objects.filter(pk=gone.employee_user_id_id).update(
            is_active=False
        )
        services.request_registration(self.bob)
        self.assertEqual(self.told(), ["face_admin"])

    def test_an_admin_is_not_told_about_their_own_request(self):
        services.request_registration(self.admin)
        self.assertEqual(self.told(), [])


class VerifyTests(FaceTestBase):
    def setUp(self):
        super().setUp()
        self.enrol(self.alice)

    def attempt(self, person="alice", turned_yaw=0.4):
        return services.verify_punch(
            self.alice,
            photo(person),
            photo(person, yaw=turned_yaw),
            self.challenge(self.alice, FaceChallenge.PUNCH),
        )

    def test_the_registered_person_passes_and_is_logged(self):
        self.assertGreater(self.attempt(), services.match_threshold())
        self.assertTrue(
            FaceEvent.objects.filter(employee_id=self.alice, action="verified").exists()
        )

    def test_someone_else_is_refused(self):
        with self.assertRaises(FaceError) as caught:
            self.attempt(person="bob")
        self.assertEqual(caught.exception.code, "face_mismatch")
        self.assertTrue(
            FaceEvent.objects.filter(employee_id=self.alice, action="mismatch").exists()
        )

    def test_a_still_photo_is_refused(self):
        with self.assertRaises(FaceError) as caught:
            self.attempt(turned_yaw=0.0)
        self.assertEqual(caught.exception.code, "face_liveness_failed")

    def test_a_punch_challenge_cannot_be_used_to_register(self):
        token = self.challenge(self.alice, FaceChallenge.PUNCH)
        with self.assertRaises(FaceError) as caught:
            services.register(
                self.alice, photo("alice"), photo("alice", yaw=0.4), token
            )
        self.assertEqual(caught.exception.code, "challenge_invalid")

    def test_unregistered_employee_cannot_verify(self):
        with self.assertRaises(FaceError) as caught:
            services.verify_punch(
                self.bob,
                photo("bob"),
                photo("bob", yaw=0.4),
                self.challenge(self.bob, "punch"),
            )
        self.assertEqual(caught.exception.code, "face_not_registered")

    def test_repeated_failures_lock_punching_until_the_window_passes_or_a_bypass(self):
        self.set_policy(max_failed_attempts=3)
        for _ in range(3):
            with self.assertRaises(FaceError):
                self.attempt(person="bob")
        with self.assertRaises(FaceError) as caught:
            self.attempt()
        self.assertEqual(caught.exception.code, "face_locked")
        FaceEvent.objects.update(created_at=timezone.now() - timedelta(minutes=20))
        self.assertGreater(self.attempt(), 0)

    def test_stale_template_must_be_registered_again(self):
        EmployeeFaceDetection.objects.update(model_version="older")
        self.assertEqual(
            services.registration_status(self.alice), services.REREGISTRATION_REQUIRED
        )
        with self.assertRaises(FaceError) as caught:
            self.attempt()
        self.assertEqual(caught.exception.code, "face_not_registered")

    def test_revoke_deletes_the_template(self):
        services.revoke(self.admin, self.alice)
        self.assertEqual(
            services.registration_status(self.alice), services.NOT_REGISTERED
        )
        self.assertFalse(EmployeeFaceDetection.objects.exists())

    def test_flagging_requires_reregistration_without_deleting(self):
        services.revoke(self.admin, self.alice, flag_only=True)
        self.assertEqual(
            services.registration_status(self.alice), services.REREGISTRATION_REQUIRED
        )


class MobileBlockTests(FaceTestBase):
    def test_block_is_off_when_detection_is_off(self):
        self.set_policy(start=False)
        self.assertEqual(
            services.mobile_block(self.fresh(self.alice)), {"enabled": False}
        )

    def test_block_tells_the_app_where_the_employee_stands(self):
        self.set_policy(require_authorization=True, block_web_checkin=True)
        block = services.mobile_block(self.fresh(self.alice))
        self.assertEqual(block["status"], "not_registered")
        self.assertTrue(block["required"])
        self.assertTrue(block["authorization_required"])
        # manager-assisted: the employee may scan, a manager verifies afterwards
        self.assertTrue(block["can_register"])
        self.assertIsNone(block["pending_verification"])
        self.set_policy(authorization_method=FaceDetection.REQUEST)
        # approval request: the scan itself is the request, so scanning is open
        self.assertTrue(services.mobile_block(self.fresh(self.alice))["can_register"])
        self.assertTrue(block["web_blocked"])
        self.assertFalse(block["can_authorize"])
        self.assertTrue(
            services.mobile_block(self.fresh(self.manager))["can_authorize"]
        )
