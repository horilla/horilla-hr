"""Profile photos and attached files: a limit for the size, and a photo is a picture."""

import io
import tempfile
from unittest.mock import patch

from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpResponse
from django.test import RequestFactory, override_settings
from django.urls import reverse
from PIL import Image

from accessibility.models import DefaultAccessibility
from employee.models import Employee, EmployeeNote, NoteFiles, ProfileEditFeature
from horilla.tests.security.base import SecurityProofCase

SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1"/></svg>'


def picture(kind="PNG", size=(8, 8)):
    stream = io.BytesIO()
    Image.new("RGB", size).save(stream, kind)
    return stream.getvalue()


class PhotoCase(SecurityProofCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        storage = Employee._meta.get_field("employee_profile").storage
        moved = patch.multiple(storage, location=folder.name, base_location=folder.name)
        moved.start()
        self.addCleanup(moved.stop)

    def send(self, content, name="me.png", persona="employee", route=None):
        browser = self.client_as(persona)
        data = {}
        if content is not None:
            data["employee_profile"] = SimpleUploadedFile(name, content)
        response = browser.post(route or reverse("update-own-profile-image"), data)
        said = " ".join(str(m) for m in get_messages(response.wsgi_request))
        return response, said

    def stored(self, person=None):
        person = Employee.objects.entire().get(pk=(person or self.employee).pk)
        return person.employee_profile.name or ""


class OwnPhotoTests(PhotoCase):
    def test_usual_pictures_are_stored(self):
        for kind, name in (
            ("PNG", "me.png"),
            ("JPEG", "me.JPG"),
            ("GIF", "me.gif"),
            ("WEBP", "me.webp"),
        ):
            with self.subTest(kind=kind):
                _response, said = self.send(picture(kind), name)
                self.assertIn("Profile image updated", said)
                self.assertTrue(self.stored().endswith(name.rpartition(".")[2]))

    def test_an_svg_or_another_document_is_not_a_photo(self):
        for name, content in (
            ("me.svg", SVG),
            ("me.png", SVG),
            ("me.html", picture()),
            ("me.png", b"<html></html>"),
        ):
            with self.subTest(name=name):
                _response, said = self.send(content, name)
                self.assertIn("Upload a photo as", said)
                self.assertEqual(self.stored(), "")

    @override_settings(HORILLA_MAX_IMAGE_MB=1)
    def test_a_photo_above_the_size_limit_is_refused(self):
        _response, said = self.send(picture() + b"\0" * 1024 * 1024)
        self.assertIn("The file is too large. The limit is 1 MB.", said)
        self.assertEqual(self.stored(), "")

    @override_settings(HORILLA_MAX_IMAGE_PIXELS=100)
    def test_a_photo_with_too_many_pixels_is_refused(self):
        _response, said = self.send(picture(size=(11, 11)))
        self.assertIn("picture is too large", said)
        self.assertEqual(self.stored(), "")
        _response, said = self.send(picture(size=(10, 10)))
        self.assertIn("Profile image updated", said)

    def test_sending_no_file_keeps_the_photo(self):
        self.send(picture())
        before = self.stored()
        _response, said = self.send(None)
        self.assertIn("Upload a valid image", said)
        self.assertEqual(self.stored(), before)

    def test_the_photo_follows_the_profile_edit_switch(self):
        self.send(picture())
        before = self.stored()
        ProfileEditFeature.objects.create(is_enabled=True)
        DefaultAccessibility.objects.create(feature="profile_edit", filter={})
        browser = self.client_as("employee")
        self.assertIn("have permission", self.send(picture(), "new.png")[1])
        self.assertDenied(
            browser.delete(reverse("remove-own-profile-image"), **self.HTMX)
        )
        self.assertEqual(self.stored(), before)
        _response, said = self.send(picture(), persona="hr_manager")
        self.assertIn("Profile image updated", said)

    def test_the_own_photo_can_be_removed(self):
        self.send(picture())
        storage = Employee._meta.get_field("employee_profile").storage
        name = self.stored()
        self.client_as("employee").delete(reverse("remove-own-profile-image"))
        self.assertEqual(self.stored(), "")
        self.assertFalse(storage.exists(name))

    def test_the_photo_of_somebody_else_has_the_same_rule(self):
        route = reverse("update-profile-image", args=[self.report.pk])
        self.send(SVG, "me.svg", "hr_manager", route)
        self.assertEqual(self.stored(self.report), "")
        self.send(picture(), "me.png", "hr_manager", route)
        self.assertTrue(self.stored(self.report))

    def test_an_older_photo_does_not_stop_other_changes(self):
        """An SVG of an earlier version, or a photo whose file is gone."""
        Employee.objects.filter(pk=self.employee.pk).update(
            employee_profile="employee/employee/employee_profile/old.svg"
        )
        person = Employee.objects.get(pk=self.employee.pk)
        person.phone = "9998887776"
        person.save()
        person.refresh_from_db()
        self.assertEqual(person.phone, "9998887776")

    @override_settings(HORILLA_MAX_IMAGE_MB=1)
    def test_the_api_answers_with_the_reason(self):
        from rest_framework.test import APIClient

        api = APIClient(raise_request_exception=False)
        api.force_authenticate(self.employee_user)
        response = api.put(
            f"/api/v1/employee/employees/{self.employee.pk}/",
            {
                "employee_profile": SimpleUploadedFile(
                    "me.png", picture() + b"\0" * 1024 * 1024
                )
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(b"too large", response.content)
        self.assertEqual(self.stored(), "")


@override_settings(HORILLA_MAX_UPLOAD_MB=1)
class AttachedFileTests(SecurityProofCase):
    LARGE = b"x" * (1024 * 1024 + 1)

    def test_every_record_with_a_file_has_the_limit(self):
        with self.assertRaises(ValidationError):
            NoteFiles(files=SimpleUploadedFile("a.txt", self.LARGE)).save()
        note = NoteFiles(files=SimpleUploadedFile("a.txt", self.LARGE[:-1]))
        with patch.object(note.files.storage, "save", return_value="a.txt"):
            note.save()
        self.assertTrue(note.pk)
        # The file is stored now and is not looked at again.
        note.save()

    def test_a_page_answers_with_a_message(self):
        browser = self.client_as("hr_manager")
        response = browser.post(
            reverse("add-employee-note", args=[self.report.pk]),
            {
                "description": "Synthetic note",
                "note_files": SimpleUploadedFile("a.txt", self.LARGE),
            },
            **self.HTMX,
        )
        self.assertLess(response.status_code, 400)
        self.assertFalse(NoteFiles.objects.exists())
        said = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertIn("The file is too large. The limit is 1 MB.", said)

    def test_a_script_gets_the_reason_with_status_400(self):
        from horilla.horilla_middlewares import MissingParameterMiddleware
        from horilla.upload_limits import UploadRefused

        guard = MissingParameterMiddleware(lambda request: HttpResponse())
        error = ValidationError({"files": UploadRefused("Too large.")})
        response = guard.process_exception(RequestFactory().post("/api/v1/x/"), error)
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Too large.", response.content)
        other = guard.process_exception(
            RequestFactory().post("/api/v1/x/"), ValidationError("Something else")
        )
        self.assertIsNone(other)


class SvgHeaderTests(SecurityProofCase):
    def test_an_svg_stays_in_the_sandbox(self):
        from horilla.horilla_middlewares import SVGSecurityMiddleware

        response = SVGSecurityMiddleware(lambda request: HttpResponse(SVG))(
            RequestFactory().get("/media/base/company/icon/logo.svg")
        )
        policy = response["Content-Security-Policy"]
        self.assertIn("sandbox", policy)
        self.assertIn("default-src 'none'", policy)
