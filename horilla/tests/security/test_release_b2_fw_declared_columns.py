"""Lists are grouped, sorted, searched and exported only by the columns they declare."""

from __future__ import annotations

import html
import json
import re
from datetime import date

from django.urls import reverse

from employee.models import Employee, EmployeeWorkInformation
from horilla.field_paths import is_valid_field_path
from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.view_walk import class_at, fill, view_routes
from horilla_views.generic.cbv.views import (
    LIST_VIEW_REGISTRY,
    HorillaCardView,
    HorillaListView,
    HorillaNavView,
    HorillaTabView,
)

LISTS = (HorillaListView, HorillaCardView)
ADDRESS = "77 Private Road"
CONTACT = "5550001111"
SALARY = 7654321
EXPORT_ACTION = re.compile(r'action="([^"]*/export-list-view/[^"]*)"')


def grouped(response):
    """Whether the rendered page shows groups and not the plain list."""
    contexts = response.context or []
    return any(
        name in context for context in contexts for name in ("groups", "nested_groups")
    )


class Directory(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Employee.objects.filter(pk=cls.colleague.pk).update(
            address=ADDRESS, emergency_contact=CONTACT, dob=date(1971, 2, 3)
        )
        EmployeeWorkInformation.objects.filter(employee_id=cls.report).update(
            basic_salary=SALARY
        )

    def text(self, persona, address, **params):
        response = self.client_as(persona).get(address, params, **self.HTMX)
        self.assertEqual(response.status_code, 200, address)
        return response.content.decode(errors="ignore")


class GroupingTests(Directory):
    def test_directory_is_not_grouped_by_a_column_it_hides(self):
        for name in ("employees-list", "employees-card"):
            for params in (
                {"field": "address"},
                {"field": "emergency_contact"},
                {"nested_fields": ["address", "emergency_contact"]},
                {"nested_fields": ["employee_work_info__department_id", "address"]},
            ):
                text = self.text("employee", reverse(name), **params)
                self.assertIn(self.colleague.employee_first_name, text)
                self.assertNotIn(ADDRESS, text, (name, params))
                self.assertNotIn(CONTACT, text, (name, params))

    def test_a_remembered_filter_does_not_bring_the_column_back(self):
        client = self.client_as("employee")
        address = reverse("employees-list")
        client.get(address, {"field": "address", "filter_applied": "on"}, **self.HTMX)
        text = client.get(address, **self.HTMX).content.decode(errors="ignore")
        self.assertNotIn(ADDRESS, text)

    def test_older_directory_page(self):
        response = self.client_as("employee").get(
            reverse("employee-filter-view"), {"field": "address"}, **self.HTMX
        )
        self.assertNotIn(ADDRESS, response.content.decode(errors="ignore"))
        text = self.text(
            "employee",
            reverse("employee-filter-view"),
            field="employee_work_info__company_id",
        )
        self.assertIn("Company A", text)

    def test_control_the_offered_groups_work(self):
        for name in ("employees-list", "employees-card"):
            response = self.client_as("employee").get(
                reverse(name),
                {"field": "employee_work_info__company_id"},
                **self.HTMX,
            )
            self.assertTrue(grouped(response), name)
            self.assertIn("Company A", response.content.decode(errors="ignore"))

    def test_salary_is_not_a_group_heading_for_a_manager(self):
        address = reverse("emp-workinfo-complete")
        for name in ("basic_salary", "salary_hour"):
            text = self.text("manager_of_one", address, field=name)
            self.assertNotIn(str(SALARY), text)

    def test_pay_rule_covers_the_first_part_and_opens_with_the_permission(self):
        for model, path in (
            (EmployeeWorkInformation, "basic_salary"),
            (Employee, "employee_work_info__basic_salary"),
        ):
            self.assertFalse(is_valid_field_path(model, path))
            self.assertFalse(is_valid_field_path(model, path, user=self.manager_user))
            self.assertTrue(is_valid_field_path(model, path, user=self.hr_user))


class SortingTests(Directory):
    def test_a_hidden_column_does_not_sort_the_rows(self):
        """``colleague`` is the oldest; sorted by birth date it would come first or last."""
        Employee.objects.exclude(pk=self.colleague.pk).update(dob=date(1999, 1, 1))
        for name, key in (
            ("employees-list", "sortby"),
            ("employee-filter-view", "orderby"),
        ):
            address = reverse(name)
            params = {} if key == "sortby" else {"view": "list"}
            plain = self.order(self.text("employee", address, **params))
            self.assertGreater(len(plain), 3)
            self.assertNotIn(self.colleague.pk, (plain[0], plain[-1]))
            for _direction in range(2):
                text = self.text("employee", address, **params, **{key: "dob"})
                self.assertEqual(self.order(text), plain, name)

    def order(self, text):
        names = {
            employee.get_full_name(): employee.pk for employee in Employee.objects.all()
        }
        found = re.findall("|".join(re.escape(name) for name in names), text)
        return [names[name] for name in dict.fromkeys(found)]


class SearchTests(Directory):
    def listed(self, text, person=None, **params):
        page = self.text("employee", reverse("employees-list"), search=text, **params)
        return (person or self.colleague).get_full_name() in page

    def test_the_search_does_not_answer_about_a_hidden_column(self):
        for column, value in (
            ("address", "private"),
            ("emergency_contact", CONTACT),
            ("dob", "1971"),
            ("created_by__username", "a"),
        ):
            # the employee list may show fewer people for it, never more
            self.assertLessEqual(
                self.listed(value, search_field=column), self.listed(value), column
            )

    def test_an_unknown_option_searches_as_if_it_was_not_sent(self):
        self.assertTrue(self.listed("Colleague"))
        self.assertTrue(self.listed("Empl", self.employee, search_field="address"))

    def names_found(self, filter_class, data, request=None):
        """The rows a filter set finds when the calling code builds its data."""
        _thread_locals.request = request
        self.addCleanup(setattr, _thread_locals, "request", None)
        return filter_class(data, queryset=filter_class._meta.model.objects.all()).qs

    def test_the_rule_does_not_depend_on_a_nav_bar_in_the_request(self):
        """A filter set used directly: by a data route, or by code with its own data."""
        from employee.filters import EmployeeFilter

        request = self.client_as("employee").get("/", **self.HTMX).wsgi_request
        for current in (request, None):
            found = self.names_found(
                EmployeeFilter,
                {"search": "private", "search_field": "address"},
                current,
            )
            self.assertNotIn(self.colleague, found)
            # data that is a plain dict keeps working, and is not changed
            data = {"search": "Colleague", "search_field": "address"}
            self.assertIn(
                self.colleague, self.names_found(EmployeeFilter, data, current)
            )
            self.assertEqual(data["search_field"], "address")
            self.assertIn(
                self.colleague,
                self.names_found(EmployeeFilter, {"search": "Colleague"}, current),
            )

    def test_every_filter_set_ignores_an_option_nobody_offers(self):
        """Also a filter set of a model that has no nav bar at all."""
        from horilla.filters import FilterSet

        request = self.client_as("superuser").get("/", **self.HTMX).wsgi_request
        _thread_locals.request = request
        self.addCleanup(setattr, _thread_locals, "request", None)
        checked = 0
        for filter_class in set(subclasses(FilterSet)):
            if "search_field" not in filter_class.base_filters:
                continue
            checked += 1
            model = filter_class._meta.model
            for path in ("created_by__username", "pk"):
                self.assertFalse(
                    filter_class._is_safe_search_path(model, path), filter_class
                )
        self.assertGreater(checked, 10)

    def test_control_the_offered_options_work(self):
        badge = Employee.objects.get(pk=self.colleague.pk).badge_id or "B-1"
        Employee.objects.filter(pk=self.colleague.pk).update(badge_id=badge)
        self.assertTrue(self.listed(badge.lower(), search_field="badge_id"))
        self.assertTrue(
            self.listed("company a", search_field="employee_work_info__company_id")
        )
        self.assertFalse(
            self.listed("company b", search_field="employee_work_info__company_id")
        )


class ExportTests(Directory):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import Holidays

        cls.holiday = Holidays.objects.create(
            name="Founders Day",
            start_date=date(2026, 12, 30),
            end_date=date(2026, 12, 30),
            company_id=cls.company_a,
        )
        Holidays.objects.filter(pk=cls.holiday.pk).update(created_by=cls.colleague_user)

    def export(self, persona, columns, with_note=True):
        client = self.client_as(persona)
        page = client.get(reverse("holiday-filter"), **self.HTMX)
        link = html.unescape(EXPORT_ACTION.search(page.content.decode()).group(1))
        if not with_note:
            link = re.sub(r"&scope=[^&]+", "", link)
        response = client.post(
            link,
            {
                "ids": json.dumps([self.holiday.pk]),
                "columns": json.dumps([[name, name] for name in columns]),
                "format": "csv",
            },
        )
        return response.content.decode(errors="ignore")

    def test_export_keeps_to_the_declared_columns(self):
        for persona, with_note in (
            ("employee", True),
            ("hr_manager", True),
            ("hr_manager", False),
        ):
            text = self.export(
                persona, ["name", "created_by__employee_get__address"], with_note
            )
            self.assertIn("Founders Day", text, persona)
            self.assertNotIn(ADDRESS, text, persona)


class SavedFilterAndSelectionTests(Directory):
    def test_a_saved_filter_is_open_to_its_owner_only(self):
        from horilla_views.models import SavedFilter

        self.assertEqual(SavedFilter.objects.count(), 0)
        saved = SavedFilter.objects.create(
            title="Colleague Filter", path="/employee/employees-list/"
        )
        SavedFilter.objects.filter(pk=saved.pk).update(created_by=self.colleague_user)
        address = f"/saved-filter/{saved.pk}/"
        for persona, allowed in (("employee", False), ("colleague", True)):
            client = self.client_as(persona)
            page = client.get(address, **self.HTMX).content.decode(errors="ignore")
            self.assertEqual("Colleague Filter" in page, allowed, persona)
            client.post(
                address, {"title": f"By {persona}", "color": "#112233"}, **self.HTMX
            )
            saved.refresh_from_db()
            self.assertEqual(saved.title == f"By {persona}", allowed, persona)

    def existing(self, persona, label, ids):
        return self.client_as(persona).post(
            reverse("hlv-existing-ids"), {"model": label, "ids": json.dumps(ids)}
        )

    def test_existing_ids_answers_for_listed_models_of_the_own_company(self):
        response = self.existing("employee", "horilla_auth.horillauser", [1, 2, 3])
        self.assertEqual((response.status_code, response.json()["ids"]), (400, []))
        ids = [self.colleague.pk, self.other.pk]
        response = self.existing("employee", "employee.employee", ids)
        self.assertEqual(response.json()["ids"], [str(self.colleague.pk)])

    def test_existing_ids_answers_for_every_bulk_delete_list(self):
        from django.apps import apps

        with open("static/index/index.js", encoding="utf-8") as script:
            block = script.read().split("var HLV_BULK_DELETE_MODELS")[1].split("};")[0]
        labels = set(re.findall(r'": "([a-z_]+\.[a-z_]+)"', block))
        self.assertGreater(len(labels), 20)
        for label in labels:
            if apps.is_installed(label.split(".")[0]):
                response = self.existing("superuser", label, [1])
                self.assertEqual(response.status_code, 200, label)


def subclasses(base):
    for child in base.__subclasses__():
        yield child
        yield from subclasses(child)


def option_names(options):
    return [
        option[0] if isinstance(option, (list, tuple)) else option for option in options
    ]


class EveryListTests(SecurityProofCase):
    """What the screens offer is accepted, and nothing else, on every list."""

    def nav_pages(self):
        """Every nav bar with options, and the addresses of the lists it opens."""
        client = self.client_as("superuser")
        for route, nav_class in self.nav_routes():
            response = client.get(fill(route, 1), **self.HTMX)
            view = (
                (response.context_data or {}).get("view")
                if hasattr(response, "context_data")
                else None
            )
            if view is None:
                continue
            addresses = [str(view.search_url or "")] + [
                str(kind.get("url") or "") for kind in view.view_types
            ]
            lists = self.lists_at(client, addresses)
            # the search options are read inside a request
            _thread_locals.request = response.wsgi_request
            yield nav_class, view, lists

    def nav_routes(self):
        from horilla.tests.security.view_walk import routes, view_class_of

        for route, pattern in routes():
            nav_class = view_class_of(pattern.callback, (HorillaNavView,))
            if nav_class is not None:
                yield route, nav_class

    def lists_at(self, client, addresses):
        """The lists at the addresses, also those inside the tabs of a tab page."""
        found = {}
        for address in filter(None, addresses):
            address = address.split("?")[0]
            view_class = class_at(address, LISTS + (HorillaTabView,))
            if view_class is None:
                continue
            if issubclass(view_class, LISTS):
                found[address] = view_class
                continue
            page = client.get(address, **self.HTMX)
            tabs = (getattr(page, "context_data", None) or {}).get("tabs") or []
            found.update(
                self.lists_at(client, [str(tab.get("url") or "") for tab in tabs])
            )
        return found

    def test_every_option_of_every_nav_bar_is_accepted(self):
        from horilla_views.declared_fields import search_fields_of

        client = self.client_as("superuser")
        refused, checked = [], 0
        self.addCleanup(setattr, _thread_locals, "request", None)
        for nav_class, nav, lists in self.nav_pages():
            for name in option_names(nav.search_in):
                models = {
                    view_class.model
                    for view_class in lists.values()
                    if view_class.filter_class is not None
                    and "search_field" in view_class.filter_class.base_filters
                }
                for model in models:
                    checked += 1
                    if name not in search_fields_of(model):
                        refused.append((nav_class.__name__, model, "search_in", name))
            groups = {
                "field": option_names(nav.group_by_fields),
                "nested_fields": option_names(nav.nested_group_by_fields),
            }
            for address, view_class in lists.items():
                for key, names in groups.items():
                    if key == "nested_fields" and issubclass(
                        view_class, HorillaCardView
                    ):
                        continue
                    if getattr(view_class, "disable_group_by", False):
                        continue
                    if view_class.filter_class is None:
                        continue
                    for name in names:
                        page = client.get(address, {key: name}, **self.HTMX)
                        checked += 1
                        if not grouped(page):
                            refused.append((nav_class.__name__, address, key, name))
        self.assertGreater(checked, 200)
        self.maxDiff = None
        self.assertEqual(refused, [])

    def test_no_list_is_grouped_by_an_undeclared_column(self):
        from horilla_views.declared_fields import view_group_fields

        client = self.client_as("superuser")
        shown, checked = [], 0
        for route, view_class in view_routes(LISTS):
            hidden = [
                field.name
                for field in view_class.model._meta.concrete_fields
                if is_valid_field_path(view_class.model, field.name)
                and field.name not in view_group_fields(view_class)
            ]
            if not hidden:
                continue
            checked += 1
            params = {"field": hidden[0], "nested_fields": hidden[0]}
            page = client.get(fill(route, 1), params, **self.HTMX)
            # a list may show groups of its own choice (the key results tab)
            if grouped(page) and hidden[0] in (
                page.context["saved_filters"].get("field"),
                page.context["saved_filters"].get("nested_fields"),
            ):
                shown.append((route, view_class.__name__, hidden[0]))
        self.assertGreater(checked, 100)
        self.assertEqual(shown, [])

    def test_every_list_declares_its_sort_links(self):
        """The header of a list links to its sort mapping; each key must stay a sort key."""
        from horilla_views.declared_fields import view_sort_fields

        for view_class in list(LIST_VIEW_REGISTRY.values()):
            if not isinstance(view_class.sortby_mapping, (list, tuple)):
                continue  # a property that only a built view can answer
            keys = {entry[1] for entry in view_class.sortby_mapping}
            self.assertEqual(keys - view_sort_fields(view_class), set(), view_class)

    def test_the_older_pages_link_to_accepted_sort_keys(self):
        import pathlib

        from horilla_views.declared_fields import OLDER_SORT_FIELDS

        link = re.compile(r"[&?](?:orderby|sortby|assign_sortby|request_sortby)=(\w+)")
        linked = set()
        for page in pathlib.Path(".").glob("*/templates/**/*.html"):
            linked |= set(link.findall(page.read_text(encoding="utf-8")))
        self.assertGreater(len(linked), 40)
        self.assertEqual(linked - OLDER_SORT_FIELDS, set())
