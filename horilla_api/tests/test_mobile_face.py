"""The mobile app's face endpoints and the way a punch is held to them."""

import shutil
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from rest_framework.test import APIClient

from attendance.methods.utils import punch_denial_web
from employee.models import EmployeeWorkInformation
from facedetection import services
from facedetection.engine import set_engine
from facedetection.models import (
    EmployeeFaceDetection,
    EmployeeFacePolicy,
    FaceChallenge,
    FaceDetection,
    FaceRegistrationRequest,
)
from facedetection.tests.fakes import FakeEngine, photo
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

FACE = "/api/facedetection/"
MEDIA = tempfile.mkdtemp()
CLOCK_IN = "/api/v1/attendance/clock-in/"
VIEWS = "horilla_api.api_views.attendance.views"


def upload(person, yaw=0.0, name="f.jpg"):
    return SimpleUploadedFile(name, photo(person, yaw=yaw), content_type="image/jpeg")


@override_settings(MEDIA_ROOT=MEDIA)
class FaceApiBase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        set_selected_company(None)
        set_engine(FakeEngine())
        self.addCleanup(set_engine, None)
        self.company = make_company("Face Api Co")
        self.admin_user = make_user("api_admin", is_superuser=True)
        self.admin = make_employee(
            company=self.company, email="admin@test.horilla", user=self.admin_user
        )
        self.manager_user = make_user("api_manager", password="manager-pass")
        self.manager = make_employee(
            company=self.company, email="manager@test.horilla", user=self.manager_user
        )
        self.user = make_user("api_alice")
        self.alice = make_employee(
            company=self.company, email="alice@test.horilla", user=self.user
        )
        EmployeeWorkInformation.objects.filter(employee_id=self.alice).update(
            reporting_manager_id=self.manager
        )
        # the users handed to make_employee carry a stale employee cache (no company yet); reload them
        self.admin_user, self.manager_user, self.user = (
            type(user).objects.get(pk=user.pk)
            for user in (self.admin_user, self.manager_user, self.user)
        )
        self.policy = FaceDetection.objects.create(company_id=self.company, start=True)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def set_policy(self, **fields):
        for name, value in fields.items():
            setattr(self.policy, name, value)
        self.policy.save()

    def challenge(self, purpose="punch", client=None):
        response = (client or self.client).get(
            FACE + "challenge/", {"purpose": purpose}
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["challenge"]

    def register(self, person="alice", client=None, **extra):
        data = {
            "image": upload(person),
            "image_turn": upload(person, yaw=0.4),
            "challenge": self.challenge("register", client),
            **extra,
        }
        return (client or self.client).post(FACE + "setup/", data, format="multipart")


class StatusAndRegistrationTests(FaceApiBase):
    def test_endpoints_need_a_login(self):
        self.assertIn(APIClient().get(FACE + "status/").status_code, (401, 403))

    def test_status_reports_the_employee_position(self):
        body = self.client.get(FACE + "status/").json()
        self.assertTrue(body["enabled"])
        self.assertEqual(body["status"], "not_registered")
        self.assertTrue(body["required"])

    def test_register_then_status_says_registered(self):
        response = self.register()
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["status"], "registered")

    def test_the_template_is_not_in_any_response(self):
        self.register()
        body = self.client.get(FACE + "setup/").content
        self.assertNotIn(b"embedding", body)

    def test_a_refusal_carries_a_code(self):
        response = self.client.post(
            FACE + "setup/",
            {
                "image": upload("alice"),
                "image_turn": upload("alice"),
                "challenge": self.challenge("register"),
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "face_liveness_failed")

    def test_without_the_photos_it_asks_for_them(self):
        response = self.client.post(
            FACE + "setup/",
            {"challenge": self.challenge("register")},
            format="multipart",
        )
        self.assertEqual(response.json()["code"], "face_required")

    def test_cannot_remove_own_face_when_authorization_is_required(self):
        self.register()
        self.set_policy(require_authorization=True)
        self.assertEqual(self.client.delete(FACE + "setup/").status_code, 403)

    def test_config_delete_works(self):
        self.client.force_authenticate(user=self.admin_user)
        self.assertEqual(self.client.delete(FACE + "config/").status_code, 200)
        self.assertFalse(FaceDetection.objects.exists())

    def test_only_an_admin_changes_the_policy(self):
        self.assertEqual(
            self.client.put(
                FACE + "config/", {"verify_privileged": True}, format="json"
            ).status_code,
            403,
        )
        self.client.force_authenticate(user=self.admin_user)
        response = self.client.put(
            FACE + "config/", {"verify_privileged": True}, format="json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(FaceDetection.objects.get().verify_privileged)


class AuthorizationApiTests(FaceApiBase):
    def setUp(self):
        super().setUp()
        self.set_policy(require_authorization=True)

    def test_a_scan_without_authorization_is_never_stored_as_the_face(self):
        response = self.register()
        self.assertEqual(response.status_code, 202)
        self.assertFalse(
            EmployeeFaceDetection.objects.filter(employee_id=self.alice).exists()
        )

    def test_manager_signs_in_on_the_employees_phone_and_registration_goes_through(
        self,
    ):
        authorize = self.client.post(
            FACE + "registration/authorize/",
            {"username": "api_manager", "password": "manager-pass"},
            format="json",
        )
        self.assertEqual(authorize.status_code, 200, authorize.content)
        response = self.register(grant=authorize.json()["grant"])
        self.assertEqual(response.status_code, 201, response.content)

    def test_wrong_manager_password_is_refused(self):
        response = self.client.post(
            FACE + "registration/authorize/",
            {"username": "api_manager", "password": "nope"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "invalid_credentials")

    def test_a_colleague_cannot_authorize_even_with_the_right_password(self):
        make_employee(
            company=self.company,
            email="peer@test.horilla",
            user=make_user("api_peer", password="peer-pass"),
        )
        response = self.client.post(
            FACE + "registration/authorize/",
            {"username": "api_peer", "password": "peer-pass"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_an_employee_cannot_authorize_themself(self):
        response = self.client.post(
            FACE + "registration/authorize/",
            {"username": "api_alice", "password": "pass"},
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_the_password_is_not_kept_anywhere(self):
        self.client.post(
            FACE + "registration/authorize/",
            {"username": "api_manager", "password": "manager-pass"},
            format="json",
        )
        rows = " ".join(str(row) for row in FaceRegistrationRequest.objects.values())
        self.assertNotIn("manager-pass", rows)

    def test_request_and_approve_through_the_api(self):
        self.set_policy(authorization_method="request")
        self.assertEqual(
            self.client.post(FACE + "registration/request/").status_code, 201
        )
        manager = APIClient()
        manager.force_authenticate(user=self.manager_user)
        pending = manager.get(FACE + "registration/pending/").json()["results"]
        self.assertEqual([p["employee_id"] for p in pending], [self.alice.id])
        decide = manager.post(
            FACE + f"registration/{pending[0]['id']}/decide/",
            {"approve": True},
            format="json",
        )
        self.assertEqual(decide.status_code, 200, decide.content)
        self.assertEqual(
            self.client.get(FACE + "status/").json()["status"], "in_progress"
        )
        self.assertEqual(self.register().status_code, 201)

    def test_an_employee_cannot_approve_their_own_request(self):
        self.set_policy(authorization_method="request")
        self.client.post(FACE + "registration/request/")
        item = FaceRegistrationRequest.objects.get()
        response = self.client.post(
            FACE + f"registration/{item.id}/decide/", {"approve": True}, format="json"
        )
        self.assertEqual(response.status_code, 403)


@patch(f"{VIEWS}.pair_after")
@patch(f"{VIEWS}.log_punch")
class PunchTests(FaceApiBase):
    def setUp(self):
        super().setUp()
        self.register()

    def punch(self, person="alice", yaw=0.4, with_files=True, challenge=True):
        data = {}
        if with_files:
            data.update(
                {
                    "face_image": upload(person),
                    "face_image_turn": upload(person, yaw=yaw),
                }
            )
        if challenge:
            data["face_challenge"] = self.challenge("punch")
        return self.client.post(CLOCK_IN, data, format="multipart")

    def test_matching_face_punches(self, activity, _day):
        self.assertEqual(self.punch().status_code, 200)
        activity.assert_called_once()

    def test_no_face_no_punch(self, activity, _day):
        response = self.punch(with_files=False)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "face_required")
        activity.assert_not_called()

    def test_someone_elses_face_no_punch(self, activity, _day):
        response = self.punch(person="bob")
        self.assertEqual(response.json()["code"], "face_mismatch")
        activity.assert_not_called()

    def test_a_still_photo_no_punch(self, activity, _day):
        self.assertEqual(self.punch(yaw=0.0).json()["code"], "face_liveness_failed")
        activity.assert_not_called()

    def test_the_side_face_check_is_on_by_default(self, activity, _day):
        self.assertTrue(
            FaceDetection.objects.get(company_id=self.company).require_side_face
        )
        self.assertTrue(self.client.get(FACE + "status/").json()["side_face"])
        self.assertTrue(self.client.get(FACE + "challenge/").json()["side_face"])
        self.client.post(
            CLOCK_IN,
            {"face_image": upload("alice"), "face_challenge": self.challenge("punch")},
            format="multipart",
        )
        activity.assert_not_called()  # one photo is not enough while the side check is required

    def test_one_straight_photo_punches_when_the_side_check_is_off(
        self, activity, _day
    ):
        self.set_policy(require_side_face=False)
        self.assertFalse(self.client.get(FACE + "status/").json()["side_face"])
        self.assertFalse(self.client.get(FACE + "challenge/").json()["side_face"])
        data = {
            "face_image": upload("alice"),
            "face_challenge": self.challenge("punch"),
        }
        self.assertEqual(
            self.client.post(CLOCK_IN, data, format="multipart").status_code, 200
        )
        activity.assert_called_once()

    def test_the_side_check_off_still_refuses_someone_elses_face_and_a_missing_photo(
        self, activity, _day
    ):
        self.set_policy(require_side_face=False)
        data = {"face_image": upload("bob"), "face_challenge": self.challenge("punch")}
        self.assertEqual(
            self.client.post(CLOCK_IN, data, format="multipart").json()["code"],
            "face_mismatch",
        )
        data = {"face_challenge": self.challenge("punch")}
        self.assertEqual(
            self.client.post(CLOCK_IN, data, format="multipart").json()["code"],
            "face_required",
        )
        activity.assert_not_called()

    def test_unregistered_employee_is_told_to_register(self, activity, _day):
        self.client.force_authenticate(user=self.manager_user)
        self.set_policy(verify_privileged=True)
        response = self.client.post(CLOCK_IN, {}, format="multipart")
        self.assertEqual(response.json()["code"], "face_not_registered")
        activity.assert_not_called()

    def test_a_manager_is_not_held_to_face_by_default(self, activity, _day):
        self.client.force_authenticate(user=self.manager_user)
        self.assertEqual(
            self.client.post(CLOCK_IN, {}, format="multipart").status_code, 200
        )

    def test_bypass_lets_the_punch_through_without_a_face(self, activity, _day):
        services.grant_bypass(self.admin, self.alice)
        # a real request loads the user afresh; this client keeps one object, with its cached employee
        self.client.force_authenticate(
            user=type(self.user).objects.get(pk=self.user.pk)
        )
        response = self.client.post(CLOCK_IN, {}, format="multipart")
        self.assertEqual(response.status_code, 200, response.content)

    def test_a_punch_with_detection_off_is_unchanged(self, activity, _day):
        self.set_policy(start=False)
        self.assertEqual(
            self.client.post(CLOCK_IN, {}, format="multipart").status_code, 200
        )

    def test_an_engine_that_is_missing_refuses_rather_than_allows(self, activity, _day):
        from facedetection.engine import FaceEngineUnavailable

        with patch(
            "facedetection.services.get_engine",
            side_effect=FaceEngineUnavailable("no models"),
        ):
            response = self.punch()
        self.assertEqual(response.status_code, 503)
        activity.assert_not_called()


class WebBlockTests(FaceApiBase):
    def web(self, user, action="Check-In"):
        request = RequestFactory().post("/attendance/clock-in/")
        request.user = user
        request.session = {}
        return punch_denial_web(request, self.company, action)

    def test_blocked_employee_is_refused_on_the_web(self):
        self.set_policy(block_web_checkin=True)
        message = self.web(self.user)
        self.assertIn("Mobile App", message)
        self.assertTrue(message.startswith("Check-In Restricted"))
        self.assertTrue(
            self.web(self.user, "Check-Out").startswith("Check-Out Restricted")
        )

    def test_an_explicit_allow_lets_them_in(self):
        self.set_policy(block_web_checkin=True)
        EmployeeFacePolicy.objects.create(employee_id=self.alice, web_checkin="allow")
        self.assertIsNone(self.web(self.user))

    def test_an_exempt_manager_can_still_use_the_web(self):
        self.set_policy(block_web_checkin=True)
        self.assertIsNone(self.web(self.manager_user))

    def test_off_means_off(self):
        self.set_policy(block_web_checkin=False)
        self.assertIsNone(self.web(self.user))


class HomeBlockTests(FaceApiBase):
    def test_home_carries_the_live_face_block(self):
        response = self.client.get("/api/v1/mobile/home/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["face"]["enabled"])
        self.set_policy(start=False)
        self.assertEqual(
            self.client.get("/api/v1/mobile/home/").json()["face"], {"enabled": False}
        )


class FaceAuthorizationTests(FaceApiBase):
    """A manager authorizes by their own face instead of a password."""

    def setUp(self):
        super().setUp()
        self.set_policy(require_authorization=True)
        self.manager_client = APIClient()
        self.manager_client.force_authenticate(user=self.manager_user)
        # the manager is registered before authorization was switched on in practice; do it directly here
        self.set_policy(require_authorization=False)
        self.assertEqual(
            self.register("manager", client=self.manager_client).status_code, 201
        )
        self.set_policy(require_authorization=True)

    def challenge_for(self, username="api_manager"):
        return self.client.post(
            FACE + "registration/authorize-challenge/",
            {"username": username},
            format="json",
        )

    def authorize_by_face(
        self, person="manager", username="api_manager", yaw=0.4, challenge=None
    ):
        challenge = challenge or self.challenge_for(username).json()["challenge"]
        return self.client.post(
            FACE + "registration/authorize/",
            {
                "username": username,
                "face_image": upload(person),
                "face_image_turn": upload(person, yaw=yaw),
                "challenge": challenge,
            },
            format="multipart",
        )

    def test_the_managers_face_authorizes_the_employee_to_register(self):
        response = self.authorize_by_face()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.register(grant=response.json()["grant"]).status_code, 201)

    def test_someone_elses_face_does_not(self):
        response = self.authorize_by_face(person="intruder")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "face_mismatch")
        self.assertFalse(FaceRegistrationRequest.objects.exists())

    def test_a_still_photo_does_not(self):
        self.assertEqual(
            self.authorize_by_face(yaw=0.0).json()["code"], "face_liveness_failed"
        )

    def test_a_challenge_is_for_one_try(self):
        challenge = self.challenge_for().json()["challenge"]
        self.assertEqual(self.authorize_by_face(challenge=challenge).status_code, 200)
        self.assertEqual(
            self.authorize_by_face(challenge=challenge).json()["code"],
            "challenge_invalid",
        )

    def test_a_manager_without_a_face_is_sent_to_the_password(self):
        from facedetection.models import EmployeeFaceDetection

        EmployeeFaceDetection.objects.filter(employee_id=self.manager).delete()
        response = self.challenge_for()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "face_not_registered")

    def test_a_colleague_cannot_be_the_authorizer(self):
        make_employee(
            company=self.company,
            email="peer2@test.horilla",
            user=make_user("api_peer2"),
        )
        self.assertEqual(self.challenge_for("api_peer2").status_code, 403)
        self.assertEqual(self.challenge_for("nobody").status_code, 403)

    def test_face_can_be_switched_off_and_password_stays(self):
        self.set_policy(authorize_with_face=False)
        self.assertEqual(self.challenge_for().status_code, 400)
        password = self.client.post(
            FACE + "registration/authorize/",
            {"username": "api_manager", "password": "manager-pass"},
            format="json",
        )
        self.assertEqual(password.status_code, 200, password.content)

    def test_password_can_be_switched_off_and_face_stays(self):
        self.set_policy(authorize_with_password=False)
        password = self.client.post(
            FACE + "registration/authorize/",
            {"username": "api_manager", "password": "manager-pass"},
            format="json",
        )
        self.assertEqual(password.status_code, 400)
        self.assertEqual(password.json()["code"], "password_not_allowed")
        self.assertEqual(self.authorize_by_face().status_code, 200)

    def test_failed_tries_on_the_employees_phone_do_not_lock_the_managers_own_punching(
        self,
    ):
        self.set_policy(max_failed_attempts=2)
        for _ in range(2):
            self.authorize_by_face(person="intruder")
        self.assertEqual(self.authorize_by_face().json()["code"], "face_locked")
        from facedetection.models import FaceEvent

        self.assertFalse(
            FaceEvent.objects.filter(
                employee_id=self.manager, action__in=("mismatch", "liveness_failed")
            ).exists()
        )

    def test_status_tells_the_app_which_ways_are_open(self):
        block = self.client.get(FACE + "status/").json()
        self.assertTrue(block["authorize_password"] and block["authorize_face"])
        self.set_policy(authorize_with_face=False)
        self.assertFalse(self.client.get(FACE + "status/").json()["authorize_face"])


class ProbeAndTrioTests(FaceApiBase):
    """The guidance endpoint for phones whose detector fails, and the three-photo registration."""

    def probe(self, w=32, h=24, rot=0, body=None, client=None):
        body = bytes(w * h) if body is None else body
        return (client or self.client).post(
            f"{FACE}probe/?w={w}&h={h}&rot={rot}",
            data=body,
            content_type="application/octet-stream",
        )

    def test_a_frame_gets_guidance(self):
        response = self.probe()
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["faces"], 1)
        self.assertEqual(body["rotation"], 0)
        self.assertIn("yaw", body)

    def test_the_answer_is_whatever_the_engine_found(self):
        from facedetection.engine import Probe

        engine = FakeEngine()
        engine.probe_result = Probe(
            faces=2, size=0.3, x=0.4, y=0.6, yaw=-14.0, rotation=90
        )
        set_engine(engine)
        body = self.probe(rot=270).json()
        self.assertEqual((body["faces"], body["yaw"], body["rotation"]), (2, -14.0, 90))

    def test_a_frame_of_the_wrong_size_is_refused(self):
        self.assertEqual(self.probe(body=b"too short").status_code, 400)
        self.assertEqual(self.probe(w=8, h=8).status_code, 400)
        self.assertEqual(self.probe(w=4000, h=4000, body=b"").status_code, 400)

    def test_it_needs_a_login_and_the_policy_on(self):
        self.assertIn(self.probe(client=APIClient()).status_code, (401, 403))
        self.set_policy(start=False)
        self.assertEqual(self.probe().json()["code"], "disabled")

    def test_models_missing_reads_as_unavailable(self):
        from facedetection.engine import FaceEngineUnavailable

        engine = FakeEngine()

        def fail(*args, **kwargs):
            raise FaceEngineUnavailable()

        engine.probe = fail
        set_engine(engine)
        self.assertEqual(self.probe().status_code, 503)

    def test_register_with_three_photos(self):
        response = self.register(image_turn_other=upload("alice", yaw=-0.4))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["status"], "registered")

    def test_two_turns_the_same_way_are_refused_over_the_api(self):
        response = self.register(image_turn_other=upload("alice", yaw=0.5))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "face_liveness_failed")


class ScanThenVerifyTests(FaceApiBase):
    """Manager-assisted: the employee scans first, then a manager verifies on the same phone."""

    def setUp(self):
        super().setUp()
        self.manager_client = APIClient()
        self.manager_client.force_authenticate(user=self.manager_user)
        self.set_policy(require_authorization=False)
        self.assertEqual(
            self.register("manager", client=self.manager_client).status_code, 201
        )
        self.set_policy(require_authorization=True)

    def scan(self):
        response = self.register()
        self.assertEqual(response.status_code, 202, response.content)
        return response.json()["pending_verification"]["id"]

    def by_password(self, request_id, username="api_manager", password="manager-pass"):
        return self.client.post(
            FACE + "registration/authorize/",
            {"username": username, "password": password, "request_id": request_id},
            format="json",
        )

    def by_face(self, request_id, person="manager", yaw=0.4):
        challenge = self.client.post(
            FACE + "registration/authorize-challenge/",
            {"username": "api_manager"},
            format="json",
        ).json()["challenge"]
        return self.client.post(
            FACE + "registration/authorize/",
            {
                "username": "api_manager",
                "face_image": upload(person),
                "face_image_turn": upload(person, yaw=yaw),
                "challenge": challenge,
                "request_id": request_id,
            },
            format="multipart",
        )

    def test_the_scan_is_held_and_not_yet_the_face(self):
        self.scan()
        self.assertFalse(
            EmployeeFaceDetection.objects.filter(employee_id=self.alice).exists()
        )
        block = self.client.get(FACE + "status/").json()
        self.assertEqual(block["status"], "requested")
        self.assertTrue(block["can_register"])
        self.assertIsNotNone(block["pending_verification"])

    def test_the_managers_password_finishes_the_registration(self):
        response = self.by_password(self.scan())
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(response.json()["registered"])
        face = EmployeeFaceDetection.objects.get(employee_id=self.alice)
        self.assertEqual(face.authorized_by, self.manager)
        self.assertEqual(services.registration_status(self.alice), services.REGISTERED)
        self.assertFalse(
            FaceRegistrationRequest.objects.filter(
                status=FaceRegistrationRequest.SCANNED
            ).exists()
        )

    def test_the_managers_face_finishes_it_too(self):
        response = self.by_face(self.scan())
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(
            EmployeeFaceDetection.objects.get(employee_id=self.alice).authorized_by,
            self.manager,
        )

    def test_a_wrong_password_leaves_the_scan_waiting(self):
        request_id = self.scan()
        self.assertEqual(self.by_password(request_id, password="nope").status_code, 403)
        self.assertFalse(
            EmployeeFaceDetection.objects.filter(employee_id=self.alice).exists()
        )
        self.assertEqual(self.by_password(request_id).status_code, 201)

    def test_the_employee_cannot_verify_their_own_scan(self):
        self.assertEqual(
            self.by_password(
                self.scan(), username="api_alice", password="pass"
            ).status_code,
            403,
        )

    def test_a_colleague_cannot_verify_it(self):
        make_employee(
            company=self.company,
            email="peer3@test.horilla",
            user=make_user("api_peer3", password="peer-pass"),
        )
        self.assertEqual(
            self.by_password(
                self.scan(), username="api_peer3", password="peer-pass"
            ).status_code,
            403,
        )

    def test_an_expired_scan_must_be_taken_again(self):
        request_id = self.scan()
        FaceRegistrationRequest.objects.filter(pk=request_id).update(
            expires_at=services.timezone.now()
        )
        response = self.by_password(request_id)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "pending_expired")

    def test_a_newer_scan_replaces_the_older_one(self):
        first = self.scan()
        second = self.scan()
        self.assertNotEqual(first, second)
        self.assertEqual(
            FaceRegistrationRequest.objects.filter(
                status=FaceRegistrationRequest.SCANNED
            ).count(),
            1,
        )

    def test_someone_elses_scan_cannot_be_verified_from_this_phone(self):
        self.assertEqual(self.by_password(999999).json()["code"], "pending_expired")


class ApprovalChannelTests(FaceApiBase):
    """Where requests may be approved is the company's choice."""

    def setUp(self):
        super().setUp()
        self.manager_client = APIClient()
        self.manager_client.force_authenticate(user=self.manager_user)
        self.set_policy(
            require_authorization=True, authorization_method=FaceDetection.REQUEST
        )
        self.item = FaceRegistrationRequest.objects.create(
            employee_id=self.alice, method=FaceDetection.REQUEST
        )

    def test_mobile_approval_works_when_mobile_is_allowed(self):
        response = self.manager_client.post(
            FACE + f"registration/{self.item.pk}/decide/",
            {"approve": True},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_mobile_approval_is_refused_when_the_company_says_web_only(self):
        self.set_policy(approval_channel=FaceDetection.CHANNEL_WEB)
        response = self.manager_client.post(
            FACE + f"registration/{self.item.pk}/decide/",
            {"approve": True},
            format="json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "channel_not_allowed")
        self.assertEqual(
            self.manager_client.get(FACE + "registration/pending/").json()["results"],
            [],
        )

    def test_the_block_tells_the_app_where_approval_is_allowed(self):
        self.set_policy(approval_channel=FaceDetection.CHANNEL_WEB)
        block = self.client.get(FACE + "status/").json()
        self.assertTrue(block["approve_on_web"])
        self.assertFalse(block["approve_on_mobile"])


class SubmittedScanRequestTests(FaceApiBase):
    """Approval request: the scan is the request, and the manager looks at the face before deciding."""

    def setUp(self):
        super().setUp()
        self.manager_client = APIClient()
        self.manager_client.force_authenticate(user=self.manager_user)
        self.set_policy(
            require_authorization=True, authorization_method=FaceDetection.REQUEST
        )

    def submit(self):
        response = self.register()
        self.assertEqual(response.status_code, 202, response.content)
        return FaceRegistrationRequest.objects.get(
            employee_id=self.alice, status=FaceRegistrationRequest.REQUESTED
        )

    def test_the_scan_goes_in_as_a_request_and_is_not_yet_the_face(self):
        item = self.submit()
        self.assertTrue(item.image)
        self.assertFalse(
            EmployeeFaceDetection.objects.filter(employee_id=self.alice).exists()
        )
        self.assertEqual(
            self.client.get(FACE + "status/").json()["status"], "requested"
        )

    def test_the_manager_sees_it_and_approving_registers_the_face(self):
        item = self.submit()
        rows = self.manager_client.get(FACE + "registration/pending/").json()["results"]
        self.assertEqual(
            [(row["id"], row["has_photo"]) for row in rows], [(item.pk, True)]
        )
        response = self.manager_client.post(
            FACE + f"registration/{item.pk}/decide/", {"approve": True}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        face = EmployeeFaceDetection.objects.get(employee_id=self.alice)
        self.assertEqual(face.authorized_by, self.manager)
        item.refresh_from_db()
        self.assertEqual(item.status, FaceRegistrationRequest.USED)
        self.assertFalse(item.image)

    def test_declining_keeps_no_face_and_no_photo(self):
        item = self.submit()
        self.manager_client.post(
            FACE + f"registration/{item.pk}/decide/", {"approve": False}, format="json"
        )
        item.refresh_from_db()
        self.assertEqual(item.status, FaceRegistrationRequest.REJECTED)
        self.assertFalse(item.image)
        self.assertFalse(
            EmployeeFaceDetection.objects.filter(employee_id=self.alice).exists()
        )
        self.assertEqual(
            services.registration_status(self.alice), services.NOT_REGISTERED
        )

    def test_only_the_deciding_manager_may_look_at_the_photo(self):
        item = self.submit()
        url = FACE + f"registration/{item.pk}/photo/"
        photo_response = self.manager_client.get(url)
        self.assertEqual(photo_response.status_code, 200)
        self.assertEqual(photo_response["Content-Type"], "image/jpeg")
        self.assertEqual(self.client.get(url).status_code, 404)
        make_employee(
            company=self.company,
            email="peer4@test.horilla",
            user=make_user("api_peer4"),
        )
        peer = APIClient()
        peer.force_authenticate(user=type(self.user).objects.get(username="api_peer4"))
        self.assertEqual(peer.get(url).status_code, 404)

    def test_a_second_scan_replaces_the_first_request(self):
        first = self.submit()
        second = self.submit()
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(
            FaceRegistrationRequest.objects.filter(
                employee_id=self.alice, status=FaceRegistrationRequest.REQUESTED
            ).count(),
            1,
        )
