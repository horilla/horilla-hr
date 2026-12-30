"""Face photos: their size, the one engine, how often, how long they are kept, and who may authorize."""

import io
import threading
import time
from datetime import timedelta
from unittest.mock import patch

import numpy as np
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings
from django.utils import timezone
from PIL import Image
from rest_framework.throttling import SimpleRateThrottle

from facedetection import services
from facedetection.engine import FaceEngine, OpenCVEngine, set_engine
from facedetection.models import EmployeeFaceDetection, FaceRegistrationRequest
from horilla.testkit import make_employee, make_user
from horilla_api.tests.test_mobile_face import FACE, FaceApiBase

AUTHORIZE = FACE + "registration/authorize/"


def picture(width, height, kind="PNG"):
    stream = io.BytesIO()
    Image.new("RGB", (width, height)).save(stream, kind)
    return stream.getvalue()


def frame(side):
    return np.zeros(side * side, dtype=np.uint8).tobytes()


class Detector:
    """Stands in for the model: remembers the pictures and whether two calls overlap."""

    def __init__(self):
        self.size, self.seen, self.mixed = None, [], 0

    def setInputSize(self, size):  # noqa: N802 - the name OpenCV uses
        self.size = size
        time.sleep(0.01)

    def detect(self, image):
        height, width = image.shape[:2]
        self.seen.append((width, height))
        self.mixed += self.size != (width, height)
        return 1, None


def engine_with(detector):
    """The real engine without its model files."""
    import cv2

    with (
        patch("facedetection.engine.Path.is_file", return_value=True),
        patch.object(cv2.FaceDetectorYN, "create", return_value=detector),
        patch.object(cv2.FaceRecognizerSF, "create"),
    ):
        return OpenCVEngine("/models")


class EngineTests(SimpleTestCase):
    @override_settings(HORILLA_MAX_FACE_PIXELS=10_000)
    def test_a_photo_with_too_many_pixels_is_not_decoded(self):
        from horilla.upload_limits import UploadRefused

        engine = engine_with(Detector())
        with (
            patch.object(engine.cv2, "imdecode") as decode,
            self.assertRaises(UploadRefused),
        ):
            engine.analyze(picture(101, 100))
        decode.assert_not_called()
        for kind in ("PNG", "JPEG", "WEBP"):
            self.assertEqual(engine.analyze(picture(100, 100, kind)), [])
        self.assertEqual(engine._detector.seen, [(100, 100)] * 3)

    def test_another_kind_of_file_is_no_photo(self):
        engine = engine_with(Detector())
        for content in (b"not an image", picture(20, 20, "TIFF"), b""):
            self.assertEqual(engine.analyze(content), [])
        self.assertEqual(engine._detector.seen, [])

    def test_one_picture_at_a_time(self):
        detector = Detector()
        engine = engine_with(detector)

        def work(side):
            engine.analyze(picture(side, side))
            with patch("facedetection.engine.GUIDE_WAIT", 10):
                engine.probe(frame(side), side, side)

        threads = [threading.Thread(target=work, args=(20 + n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(detector.seen), 8 + 8 * 4)
        self.assertEqual(detector.mixed, 0)

    def test_guidance_does_not_wait_for_a_check(self):
        from facedetection.engine import FaceEngineBusy

        engine = engine_with(Detector())
        with engine._in_use:
            started = time.monotonic()
            with self.assertRaises(FaceEngineBusy):
                engine.probe(frame(20), 20, 20)
            self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(engine.analyze(picture(20, 20)), [])
        self.assertEqual(engine.probe(frame(20), 20, 20).faces, 0)


class GuidanceTests(FaceApiBase):
    def guide(self):
        return self.client.post(
            FACE + "probe/?w=20&h=20",
            frame(20),
            content_type="application/octet-stream",
        )

    @override_settings(HORILLA_FACE_GUIDES_PER_MINUTE=3)
    def test_a_person_has_a_number_of_frames_in_a_minute(self):
        cache.clear()
        self.addCleanup(cache.clear)
        answers = [self.guide() for _index in range(4)]
        self.assertEqual([a.status_code for a in answers], [200, 200, 200, 429])
        self.assertEqual(answers[-1].json()["code"], "face_too_many")
        self.client.force_authenticate(user=self.manager_user)
        self.assertEqual(self.guide().status_code, 200)

    def test_the_answer_while_the_engine_is_in_use(self):
        set_engine(engine_with(Detector()))
        from facedetection.engine import get_engine

        with get_engine()._in_use:
            response = self.guide()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["code"], "busy")
        self.assertEqual(self.guide().status_code, 200)


class FacePhotoTests(FaceApiBase):
    def test_a_refused_photo_gets_a_clear_answer(self):
        from horilla.upload_limits import UploadRefused

        class Refusing(FaceEngine):
            version = "fake-1"

            def analyze(self, image_bytes):
                raise UploadRefused("The picture is too large.")

        set_engine(Refusing())
        response = self.register()
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(
            response.json(),
            {"error": "The picture is too large.", "code": "face_invalid"},
        )

    @override_settings(HORILLA_FACE_CHECKS_PER_MINUTE=2)
    def test_a_person_has_a_number_of_checks_in_a_minute(self):
        cache.clear()
        self.addCleanup(cache.clear)
        for _index in range(2):
            self.assertEqual(self.register().status_code, 201)
        response = self.register()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["code"], "face_too_many")
        # A punch is counted on its own, and so is everybody else.
        with self.assertRaises(services.FaceError) as caught:
            services.verify_punch(self.alice, b"x", b"y", "none")
        self.assertEqual(caught.exception.code, "challenge_invalid")
        for _index in range(2):
            with self.assertRaises(services.FaceError) as caught:
                services.verify_punch(self.alice, b"x", b"y", "none")
        self.assertEqual(caught.exception.code, "face_too_many")


class ExpiredScanTests(FaceApiBase):
    def scan(self, status, expires, person=None):
        row = FaceRegistrationRequest(
            employee_id=person or self.alice,
            method="request",
            status=status,
            expires_at=timezone.now() + expires,
            embedding=b"sealed",
        )
        row.image.save("scan.jpg", ContentFile(b"photo"), save=False)
        row.save()
        return row

    def test_only_what_is_over_is_deleted(self):
        from facedetection.scheduler import delete_expired_face_scans

        ago, ahead = -timedelta(minutes=1), timedelta(minutes=10)
        over = [self.scan(status, ago) for status in ("scanned", "requested")]
        waiting = [self.scan(status, ahead) for status in ("scanned", "requested")]
        decided = self.scan("approved", ago)
        plain = FaceRegistrationRequest.objects.create(
            employee_id=self.alice, method="request"
        )
        files = [(row.image.storage, row.image.name) for row in (*over, decided)]
        delete_expired_face_scans()
        self.assertEqual(
            set(FaceRegistrationRequest.objects.values_list("pk", flat=True)),
            {row.pk for row in (*waiting, decided, plain)},
        )
        for storage, name in files:
            self.assertFalse(storage.exists(name))
        for row in waiting:
            self.assertTrue(row.image.storage.exists(row.image.name))
        decided.refresh_from_db()
        self.assertIsNone(decided.embedding)
        self.assertFalse(decided.image)

    def test_the_job_is_registered(self):
        import facedetection.scheduler  # noqa: F401 - registers the job
        from horilla.scheduling import get_registered_jobs

        self.assertIn(
            "facedetection.scheduler.delete_expired_face_scans",
            [job.job_id for job in get_registered_jobs()],
        )

    def test_a_face_is_deleted_from_a_storage_without_paths(self):
        self.register()
        face = EmployeeFaceDetection.objects.get(employee_id=self.alice)
        storage, name = face.image.storage, face.image.name
        with patch(
            "django.db.models.fields.files.FieldFile.path",
            property(lambda _file: (_ for _ in ()).throw(NotImplementedError)),
        ):
            services.revoke(self.admin, self.alice)
        self.assertFalse(storage.exists(name))


class AuthorizationAnswerTests(FaceApiBase):
    def setUp(self):
        super().setUp()
        self.set_policy(require_authorization=True)
        make_employee(
            company=self.company,
            email="peer@test.horilla",
            user=make_user("api_peer", password="peer-pass"),
        )

    def sign_in(self, username, password):
        return self.client.post(
            AUTHORIZE, {"username": username, "password": password}, format="json"
        )

    def test_a_right_password_of_somebody_else_looks_like_a_wrong_one(self):
        wrong = self.sign_in("api_peer", "nope")
        right = self.sign_in("api_peer", "peer-pass")
        self.assertEqual((wrong.status_code, right.status_code), (403, 403))
        self.assertEqual(wrong.json(), right.json())
        self.assertEqual(self.sign_in("api_manager", "manager-pass").status_code, 200)

    def test_the_tries_have_the_limit_of_the_sign_in(self):
        cache.clear()
        self.addCleanup(cache.clear)
        rates = {**SimpleRateThrottle.THROTTLE_RATES, "login": "2/min"}
        with patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates):
            answers = [
                self.sign_in("api_manager", "manager-pass").status_code
                for _index in range(3)
            ]
        self.assertEqual(answers, [200, 200, 429])
