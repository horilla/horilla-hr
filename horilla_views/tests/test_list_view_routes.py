"""
The bulk update and import requests of a list view are served by fixed routes, so
they work on whichever gunicorn worker receives them (they used to be added to the
urlpatterns of the one worker that drew the list, and answered 404 on the others).
"""

import uuid
from unittest import mock

import pandas as pd
from django.contrib.messages import get_messages
from django.core import signing
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import JsonResponse
from django.test import Client, TestCase
from django.urls import resolve

from employee.models import Employee
from horilla.testkit import make_company, make_employee, make_user
from horilla_views.generic.cbv import views as generic_views
from horilla_views.generic.cbv.views import (
    LIST_VIEW_REGISTRY,
    HorillaListView,
    list_view_route,
)


class RouteStubList(HorillaListView):
    """A list view whose bulk form reports the state it was rebuilt with."""

    model = Employee
    view_id = "route-stub"
    bulk_update_fields = ["gender"]

    def serve_bulk_form(self, request):
        return JsonResponse(
            {
                "kwargs": self.kwargs,
                "view_id": self.view_id,
                "selected": self.selected_instances_key_id,
                "post": self.post_bulk_path,
                "user": request.user.pk,
            }
        )


def token_for(**kwargs):
    view = RouteStubList()
    view.kwargs = kwargs
    view.selected_instances_key_id = "selectedStub"
    return view.route_token()


class ImportStubList(HorillaListView):
    """A list view with an import, whose permission the test decides."""

    model = Employee
    view_id = "import-stub"
    import_fields = ["badge_id"]
    allowed = False

    def import_accessibility(self):
        return type(self).allowed


class AdminClientTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Route Co")
        cls.user = make_user("route-admin", is_superuser=True)
        make_employee(company=company, email="route-admin@test.horilla", user=cls.user)

    def setUp(self):
        self.client = Client()
        self.client.force_login(self.user)


class ImportPermissionTests(AdminClientTestCase):
    """The import route reads and imports the file only for someone allowed to add records."""

    def post_file(self):
        token = ImportStubList().route_token()
        upload = SimpleUploadedFile("people.xlsx", b"not a workbook")
        with mock.patch.object(
            generic_views.pd, "read_excel", return_value=pd.DataFrame()
        ) as read:
            response = self.client.post(
                f"/post-import-sheet-{token}/", {"file": upload}
            )
        return response, read

    def test_without_the_permission_the_file_is_not_even_read(self):
        response, read = self.post_file()
        self.assertFalse(read.called)
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "You don't have permission",
            [str(m) for m in get_messages(response.wsgi_request)],
        )

    def test_with_the_permission_the_file_is_read(self):
        with mock.patch.object(ImportStubList, "allowed", True):
            _, read = self.post_file()
        self.assertTrue(read.called)


class ListViewRouteTests(AdminClientTestCase):
    def test_the_class_is_found_by_name_without_any_per_worker_setup(self):
        token = token_for()
        path = f"/get-bulk-update-{token}/"
        self.assertIs(resolve(path).func, list_view_route)
        registered = set(generic_views._dynamic_url_routes_registered)
        self.assertEqual(self.client.post(path).status_code, 200)
        self.assertEqual(generic_views._dynamic_url_routes_registered, registered)

    def test_all_four_routes_resolve_to_the_fixed_view(self):
        token = token_for()
        for prefix, handler in generic_views.LIST_ROUTE_HANDLERS.items():
            match = resolve(f"/{prefix}-{token}/")
            self.assertIs(match.func, list_view_route)
            self.assertEqual(match.kwargs["handler"], handler)

    def test_the_view_is_rebuilt_with_the_state_of_the_page_that_drew_it(self):
        token = token_for(rec_id=7, stage_id=3)
        response = self.client.post(f"/get-bulk-update-{token}/")
        body = response.json()
        self.assertEqual(body["kwargs"], {"rec_id": 7, "stage_id": 3})
        self.assertEqual(body["view_id"], "route-stub")
        self.assertEqual(body["selected"], "selectedStub")
        self.assertEqual(body["post"], f"post-bulk-update-{token}/")
        self.assertEqual(
            body["user"], self.user.pk, "the user of this request, not of the page"
        )

    def test_url_values_json_cannot_hold_come_back_as_strings(self):
        key = uuid.uuid4()
        token = token_for(pk=key)
        body = self.client.post(f"/get-bulk-update-{token}/").json()
        self.assertEqual(body["kwargs"], {"pk": str(key)})

    def test_a_changed_token_is_not_found(self):
        token = token_for(rec_id=1)
        tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
        self.assertEqual(
            self.client.post(f"/get-bulk-update-{tampered}/").status_code, 404
        )

    def test_a_token_signed_for_something_else_is_not_found(self):
        foreign = signing.dumps(
            {"view": "employee.cbv.employees.EmployeesList"}, salt="other"
        )
        self.assertEqual(
            self.client.post(f"/get-bulk-update-{foreign}/").status_code, 404
        )

    def test_a_signed_name_that_is_not_a_list_view_is_not_found(self):
        state = {
            "view": "no.such.module.View",
            "id": "x",
            "kwargs": {},
            "selected": "s",
        }
        token = signing.dumps(
            state,
            salt=generic_views._LIST_ROUTE_SALT,
            serializer=generic_views._RouteJSON,
        )
        self.assertEqual(
            self.client.post(f"/get-bulk-update-{token}/").status_code, 404
        )

    def test_someone_not_logged_in_is_sent_to_the_login_page(self):
        response = Client().post(f"/get-bulk-update-{token_for()}/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response["Location"])

    def test_a_class_without_a_findable_name_has_no_token(self):
        class Local(HorillaListView):
            model = Employee

        self.assertIsNone(Local().route_token())
        self.assertNotIn(generic_views.list_view_key(Local), LIST_VIEW_REGISTRY)

    def test_a_real_list_page_links_to_the_fixed_routes(self):
        from employee.cbv.employees import EmployeesList

        self.assertIn("employee.cbv.employees.EmployeesList", LIST_VIEW_REGISTRY)
        self.assertIs(
            LIST_VIEW_REGISTRY["employee.cbv.employees.EmployeesList"], EmployeesList
        )
        response = self.client.get("/employee/employees-list/", HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        bulk = response.context["bulk_path"]
        self.assertRegex(bulk, r"^get-bulk-update-[\w.-]+:[\w.:-]+/$")
        self.assertNotIn(self.client.session.session_key, bulk)
        self.assertIs(resolve("/" + bulk).func, list_view_route)
        form = self.client.post(
            "/" + bulk, {"instance_ids": "[]"}, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(form.status_code, 200)
