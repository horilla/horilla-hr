"""Signed-in pages leave no copy in the browser, and every page says what it loads and uses."""

import re
from pathlib import Path

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, override_settings
from django.urls import reverse

from horilla.horilla_middlewares import PageHeadersMiddleware
from horilla.tests.security.base import SecurityProofCase

HX = {"HTTP_HX_REQUEST": "true"}
CSP = "Content-Security-Policy-Report-Only"


class NoCopyOfASignedInPageTests(SecurityProofCase):
    def test_signed_in_pages_are_not_stored(self):
        client = self.client_as("employee")
        for url, extra in (
            (reverse("home-page"), {}),
            (reverse("employee-profile"), {}),
            (reverse("employees-list"), HX),  # a part of a page
            ("/no-such-page/", {}),
        ):
            with self.subTest(url):
                header = client.get(url, **extra).get("Cache-Control", "")
                self.assertIn("no-store", header)
                self.assertIn("private", header)

    def test_the_login_page_and_other_answers_are_left_alone(self):
        self.assertNotIn(
            "no-store",
            self.client_as(None).get(reverse("login")).get("Cache-Control", ""),
        )

        def answer(response):
            request = RequestFactory().get("/")
            request.COOKIES[settings.SESSION_COOKIE_NAME] = "x"
            request.user = self.employee_user
            return PageHeadersMiddleware(lambda r: response)(request)

        for response in (
            JsonResponse({}),
            HttpResponse(b"x", content_type="text/css"),
            HttpResponse(b"x", content_type="application/pdf"),
        ):
            result = answer(response)
            self.assertFalse(result.has_header("Cache-Control"))
            self.assertFalse(result.has_header(CSP))
            self.assertFalse(result.has_header("Permissions-Policy"))
        # a view that allowed caching does not win for a signed-in page
        shared = HttpResponse("x")
        shared["Cache-Control"] = "public, max-age=60"
        header = answer(shared)["Cache-Control"]
        self.assertIn("no-store", header)
        self.assertNotIn("public", header)

    def test_every_page_with_htmx_keeps_no_history(self):
        root = Path(settings.BASE_DIR)
        checked = 0
        for path in root.rglob("templates/**/*.html"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            if not re.search(r"<head\b", text):
                continue
            if "htmx.min.js" not in text and "footer_scripts.html" not in text:
                continue
            checked += 1
            self.assertIn('"historyCacheSize": 0', text, path.relative_to(root))
        self.assertGreaterEqual(checked, 6)


class PolicyHeaderTests(SecurityProofCase):
    def policy(self, response):
        return dict(
            (part.strip() + " ").split(" ", 1) for part in response[CSP].split(";")
        )

    def test_pages_carry_the_policies_and_block_nothing(self):
        for persona, url in ((None, reverse("login")), ("employee", "/")):
            response = self.client_as(persona).get(url)
            self.assertIn("'self'", self.policy(response)["script-src"])
            self.assertNotIn("report-uri", response[CSP])
            self.assertNotIn("report-to", response[CSP])
            self.assertFalse(response.has_header("Content-Security-Policy"))
            self.assertIn("camera=(self)", response["Permissions-Policy"])
            self.assertIn("geolocation=(self)", response["Permissions-Policy"])

    def test_the_host_of_uploads_is_added(self):
        def page(url):
            with patch_storage(url):
                return PageHeadersMiddleware(lambda r: HttpResponse("x"))(
                    RequestFactory().get("/")
                )

        policy = self.policy(
            page("https://bucket.s3.eu-west-1.amazonaws.com/a/file?X=1")
        )
        for name in ("img-src", "media-src", "frame-src"):
            self.assertIn("https://bucket.s3.eu-west-1.amazonaws.com", policy[name])
            self.assertNotIn("X=1", policy[name])
        self.assertNotIn("amazonaws", policy["script-src"])
        self.assertEqual(
            self.policy(page("/media/file"))["frame-src"].split(),
            settings.CONTENT_SECURITY_POLICY_REPORT_ONLY["frame-src"],
        )

    @override_settings(CONTENT_SECURITY_POLICY_REPORT_ONLY={}, PERMISSIONS_POLICY="")
    def test_the_settings_switch_them_off(self):
        response = PageHeadersMiddleware(lambda r: HttpResponse("x"))(
            RequestFactory().get("/")
        )
        self.assertFalse(response.has_header(CSP))
        self.assertFalse(response.has_header("Permissions-Policy"))

    def test_every_outside_host_in_the_pages_is_in_the_policy(self):
        """A new CDN in a template has to be added to the setting."""
        policy = settings.CONTENT_SECURITY_POLICY_REPORT_ONLY
        kinds = (
            ("script-src", r'<script[^>]+src=["\'](https?://[^/"\']+)'),
            ("style-src", r'<link[^>]+href=["\'](https?://[^/"\']+)[^>]*stylesheet'),
            ("style-src", r'<link[^>]+stylesheet[^>]*href=["\'](https?://[^/"\']+)'),
            ("img-src", r'<img[^>]+src=["\'](https?://[^/"\'?{]+)'),
        )
        for path in Path(settings.BASE_DIR).rglob("templates/**/*.html"):
            if "mail" in path.as_posix() or path.name.endswith("_pdf.html"):
                continue  # read in a mail program or printed, not shown by the browser
            text = path.read_text(encoding="utf-8", errors="ignore")
            for name, pattern in kinds:
                for host in re.findall(pattern, text):
                    self.assertIn(host, policy[name], f"{path.name}: {name}")


def patch_storage(url):
    from unittest.mock import patch

    return patch(
        "horilla.horilla_middlewares.default_storage.url", return_value=url, create=True
    )
