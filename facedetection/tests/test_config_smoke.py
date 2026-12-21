"""Face detection config smoke tests."""

from django.core.exceptions import ValidationError
from django.test import TestCase

from facedetection.models import FaceDetection
from horilla.testkit import make_company


class FaceDetectionConfigTests(TestCase):

    def test_company_unique(self):
        company = make_company("Face Unique")
        FaceDetection.objects.create(company_id=company, start=False)
        with self.assertRaises(ValidationError):
            FaceDetection.objects.create(company_id=company, start=True)


class StartupTests(TestCase):
    def test_only_a_web_server_starts_the_engine(self):
        from unittest import mock

        from facedetection.apps import serving_requests

        for argv, expected in [
            (["manage.py", "test"], False),
            (["manage.py", "migrate"], False),
            (["manage.py", "runserver", "--noreload"], True),
            (["manage.py", "runserver"], False),
            (["/usr/bin/gunicorn", "horilla.wsgi"], True),
            (["/usr/bin/celery", "worker"], False),
        ]:
            with mock.patch("sys.argv", argv), mock.patch.dict(
                "os.environ", {"RUN_MAIN": ""}
            ):
                self.assertEqual(serving_requests(), expected, argv)

    def test_the_check_starts_the_engine_only_when_a_company_turned_face_detection_on(
        self,
    ):
        from unittest import mock

        from facedetection.apps import start_engine_when_enabled

        company = make_company("Face Startup")
        with mock.patch("facedetection.engine.start_in_background") as start:
            FaceDetection.objects.create(company_id=company, start=False)
            self._run(start_engine_when_enabled)
            start.assert_not_called()
            FaceDetection.objects.filter(company_id=company).update(start=True)
            self._run(start_engine_when_enabled)
            start.assert_called_once()

    def _run(self, function):
        from unittest import mock

        # the real function closes its DB connection, which the test case must keep
        with mock.patch("django.db.connection.close"):
            function()
