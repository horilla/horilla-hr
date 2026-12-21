"""The Face Detection pages are named in the trail, not shown as their raw URL words."""

from django.test import TestCase
from django.urls import reverse

from facedetection.models import FaceDetection
from horilla.testkit import make_company, make_employee, make_user


class FaceCrumbTests(TestCase):
    def setUp(self):
        company = make_company("Face Crumb Co")
        admin = make_user("face_crumb_admin", is_superuser=True)
        make_employee(company=company, email="face_crumb@test.horilla", user=admin)
        FaceDetection.objects.create(
            company_id=company, start=True, require_authorization=True
        )
        self.client.force_login(admin)
        session = self.client.session
        session["selected_company"] = str(company.id)
        session.save()

    def last_crumb(self, url_name):
        response = self.client.get(reverse(url_name))
        self.assertEqual(response.status_code, 200)
        return response.context["breadcrumbs"][-1]["name"]

    def test_face_pages_have_readable_names(self):
        for url_name, name in (
            ("face-detection-settings", "Face Detection"),
            ("face-registrations", "Face Registrations"),
            ("grace-time-view", "Grace Time"),
        ):
            with self.subTest(url_name=url_name):
                self.assertEqual(self.last_crumb(url_name), name)
