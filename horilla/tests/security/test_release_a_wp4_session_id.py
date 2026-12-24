"""The session id is a password for as long as the session lives, so no page repeats it.

Forms with a "Create ..." choice, import sheets and bulk updates used to carry it in their
links. They now carry a signed note of the view, tied to the person the page was drawn for.
"""

import re
import subprocess
import sys
import time
from unittest import mock

from django.conf import settings
from django.core import signing
from django.urls import clear_url_caches, resolve, reverse

from asset.models import AssetCategory
from horilla import urls as horilla_urls
from horilla.tests.security.base import SecurityProofCase

HX = {"HTTP_HX_REQUEST": "true"}
CREATE_LINK = re.compile(r'hx-get="(/dynamic-create/[^"]+)"')


def paths_without_arguments(patterns, prefix="/"):
    for entry in patterns:
        route = getattr(entry.pattern, "_route", None)
        if route is None or "<" in route:
            continue
        if hasattr(entry, "url_patterns"):
            if entry.namespace is None and route not in ("admin/", "api/"):
                yield from paths_without_arguments(entry.url_patterns, prefix + route)
        else:
            yield prefix + route


# Pages that end the session, answer with a file or only act on data.
LEAVE_OUT = re.compile(
    r"logout|delete|export|download|initialize|load-demo|backup|sync|start|stop|send|restore"
)


class SessionIdTests(SecurityProofCase):
    """Opens every page that needs no argument, as an administrator."""

    def pages(self):
        client = self.client_as("superuser")
        self.key = client.cookies["sessionid"].value
        self.assertTrue(self.key)
        for path in sorted(paths_without_arguments(horilla_urls.urlpatterns)):
            if LEAVE_OUT.search(path):
                continue
            response = client.get(path, **HX)
            if "html" in response.get("Content-Type", "") and not response.streaming:
                yield path, response
            if client.cookies["sessionid"].value != self.key:
                self.fail(f"{path} changed the session")

    def test_no_page_link_or_route_holds_the_session_id(self):
        found, opened, with_link, lists = [], 0, 0, 0
        for path, response in self.pages():
            body = response.content.decode(errors="ignore")
            opened += response.status_code == 200
            with_link += bool(CREATE_LINK.search(body))
            lists += "get-bulk-update-" in body or "get-import-sheet-" in body
            headers = " ".join(v for k, v in response.items() if k != "Set-Cookie")
            if self.key in body or self.key in headers:
                found.append(path)
        for route in horilla_urls.urlpatterns:
            if self.key in f"{route.pattern} {getattr(route, 'name', '')}":
                found.append(f"route {route.pattern}".replace(self.key, "<session id>"))
        self.assertEqual([], found)
        # the walk did reach the forms and the lists this is about
        self.assertGreater(opened, 300)
        self.assertGreater(with_link, 10)
        self.assertGreater(lists, 15)

    def test_the_lists_of_the_delete_dialog_do_not_hold_it_either(self):
        """Their classes are made for the occasion, so their routes stay in one worker."""
        client = self.client_as("superuser")
        key = client.cookies["sessionid"].value
        url = f"{reverse('generic-delete')}?model=employee.Employee&pk={self.report.pk}"
        page = client.get(url, **HX)
        self.assertEqual(200, page.status_code)
        linked = 0
        for path in page.context["dynamic_list_path"].values():
            clear_url_caches()
            body = client.get(f"/{path}", **HX).content.decode()
            self.assertNotIn(key, body)
            linked += "get-bulk-update-" in body
        self.assertGreater(linked, 0)
        self.assertFalse([r for r in horilla_urls.urlpatterns if key in str(r.pattern)])


class CreateFromAFormTests(SecurityProofCase):
    """The "Create ..." choice of a form still works, on every worker and only for its user."""

    def link(self, persona="superuser", page="asset-creation-new"):
        response = self.client_as(persona).get(reverse(page), **HX)
        links = CREATE_LINK.findall(response.content.decode())
        self.assertTrue(links, response.status_code)
        return links[0].replace("&amp;", "&")

    def test_it_opens_and_saves(self):
        link = self.link()
        client = self.client_as("superuser")
        self.assertContains(client.get(link, **HX), "asset_category_name")
        client.post(
            link,
            {"asset_category_name": "New one", "asset_category_description": "text"},
            **HX,
        )
        self.assertTrue(
            AssetCategory.objects.filter(asset_category_name="New one").exists()
        )

    def test_another_worker_can_serve_it(self):
        """Nothing about the link is kept in the memory of the worker that drew the page."""
        routes = list(horilla_urls.urlpatterns)
        link = self.link()
        self.assertEqual(routes, list(horilla_urls.urlpatterns))
        self.assertEqual("dynamic-create", resolve(link.split("?")[0]).url_name)

    def test_a_worker_that_has_not_loaded_the_form_yet_loads_it(self):
        """A second process gets the token and has to find the class by itself."""
        token = self.link().split("?")[0].strip("/").split("/")[-1]
        code = (
            "import os, django; django.setup();"
            "from django.core import signing;"
            "from horilla_views.generic.cbv import views as v;"
            f"s = signing.loads({token!r}, salt=v._CREATE_ROUTE_SALT, serializer=v._RouteJSON);"
            "print('FOUND', v.find_list_view(s['view'], v.FORM_VIEW_REGISTRY).__name__)"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, cwd=settings.BASE_DIR, timeout=100,
        )  # fmt: skip
        self.assertIn(
            "FOUND DynamicCreateAssetCategory", result.stdout, result.stderr[-800:]
        )

    def test_the_link_is_no_use_to_somebody_else(self):
        link = self.link()
        for persona in ("employee", "hr_manager", "other_company_employee"):
            self.assertEqual(
                404, self.client_as(persona).get(link, **HX).status_code, persona
            )
        response = self.client_as("anonymous").get(link, **HX)
        self.assertEqual("true", response.get("HX-Refresh"))  # back to the login page
        self.assertEqual(b"", response.content)

    def test_a_changed_link_is_refused(self):
        link = self.link()
        path, query = link.split("?")
        broken = path.rstrip("/")[:-3] + "abc/?" + query
        self.assertEqual(404, self.client_as("superuser").get(broken, **HX).status_code)

    def test_the_form_behind_the_link_keeps_its_own_permission_check(self):
        """HR with the permission can use it; once it is taken away the link stops working."""
        link = self.link("hr_manager")
        self.assertContains(
            self.client_as("hr_manager").get(link, **HX), "asset_category_name"
        )
        self.hr_user.user_permissions.clear()
        response = self.client_as("hr_manager").get(link, **HX)
        self.assertNotIn("asset_category_name", response.content.decode())

    def test_the_link_stops_working_after_a_day(self):
        for hours, status in ((23, 200), (25, 404)):
            drawn = signing.b62_encode(int(time.time()) - hours * 3600)
            with mock.patch.object(
                signing.TimestampSigner, "timestamp", return_value=drawn
            ):
                link = self.link()
            with self.subTest(hours=hours):
                response = self.client_as("superuser").get(link, **HX)
                self.assertEqual(status, response.status_code)
