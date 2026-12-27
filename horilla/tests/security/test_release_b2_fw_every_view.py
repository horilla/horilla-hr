"""
Every list and every detail page that has an address of its own, opened by a person who
has no permissions: the records of a colleague and of another company must not be there.

The walk finds the classes itself, so a new list is checked from the day it gets a
route. For each model it stores one record of a colleague and one of a person in another
company, then opens each page as an ordinary employee and as the manager of one other
person, and looks whether the record is among the rows (or is the object) of the page.

A page that must show such a record belongs in ``OPEN_BY_DESIGN``, with the reason.

The administrator opens each page too. Where even the administrator does not see the
stored record (a list with a filter of its own, a page about another kind of record)
the walk proves nothing about the page; ``PROVEN`` keeps that part from growing.
"""

from __future__ import annotations

import datetime
import decimal
from collections import defaultdict

from django.db import models, transaction
from django.utils import timezone

from base.models import Company
from employee.models import Employee
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.view_walk import arguments, fill, view_routes
from horilla_auth.models import HorillaUser
from horilla_views.generic.cbv.views import (
    HorillaCardView,
    HorillaDetailedView,
    HorillaListView,
    HorillaProfileView,
)

# view class -> why everybody may see these rows
OPEN_BY_DESIGN = {
    "employee.cbv.employees.EmployeesList": "the directory of colleagues; the "
    "accessibility settings close it",
    "employee.cbv.employees.EmployeeCard": "the same directory as cards",
}

# View classes that still show a record they should not. Each one is waiting for the fix
# in its own app: take it out of the list when the fix is in. Never add a new page here.
NOT_YET_FIXED = {
    "asset.cbv.request_and_allocation.AllocationList",
    "attendance.cbv.dashboard_offline_online.DashboardOfflineEmployees",
    "employee.cbv.document_request.DocumentListView",
    "employee.cbv.employee_profile.EmployeeProfileView",
    "employee.cbv.employee_profile.UserProfileView",
    "employee.cbv.employees.EmployeeWorkDetails",
    "leave.cbv.leave_allocation_request.LeaveAllocationRequestList",
    "pms.cbv.feedback.FeedbackListView",
    "recruitment.cbv.recruitment_survey.RecruitmentSurveyDetailView",
}

# How many stored records the administrator sees at least, in all pages of the kind.
PROVEN = {"list": 95, "detail": 50}

PERSONAS = ("employee", "manager_of_one")
OWNERS = {"colleague": "company_a", "other": "company_b"}


def text_for(field, owner):
    if field.name == "raised_on":  # the id of a person or a department, as text
        return str(owner.pk)
    if field.choices:
        return field.flatchoices[0][0]
    if isinstance(field, models.EmailField):
        return f"z{owner.pk}@test.horilla"
    return f"Z{owner.pk}{field.name}"[: field.max_length or 60]


def plain_value(field, owner):
    """A value for a column that is not a relation, or None to leave the default."""
    if isinstance(field, (models.CharField, models.TextField)):
        return text_for(field, owner)
    if field.name == "is_active":
        return True
    if field.has_default() or field.unique:
        return None
    for kinds, value in (
        (models.BooleanField, False),
        ((models.IntegerField, models.FloatField), 1),
        (models.DecimalField, decimal.Decimal(1)),
        (models.DateTimeField, timezone.now()),
        (models.DateField, datetime.date.today()),
        (models.TimeField, datetime.time(9)),
        (models.FileField, "walk.txt"),
        (models.JSONField, {}),
    ):
        if isinstance(field, kinds):
            return value
    return None


def store(model, owner, company, made):
    """A ``model`` record of ``owner``, with the records it needs, without signals."""
    fixed = {Employee: owner, Company: company, HorillaUser: owner.employee_user_id}
    if model in fixed:
        return fixed[model]
    if model in made:
        return made[model]
    record = model()
    for field in model._meta.concrete_fields:
        if field.is_relation:
            related = field.related_model
            if field.null and related not in fixed:
                continue
            value = store(related, owner, company, made)
            if field.one_to_one:
                existing = model._base_manager.filter(**{field.name: value}).first()
                if existing is not None:
                    made[model] = existing
                    return existing
        elif field.primary_key:
            continue
        else:
            value = plain_value(field, owner)
            if value is None:
                continue
        setattr(record, field.name, value)
    model._base_manager.bulk_create([record])
    made[model] = record = model._base_manager.order_by("-pk").first()
    for field in model._meta.many_to_many:
        if field.related_model is Company:  # without one it is for every company
            getattr(record, field.name).add(company)
    return record


def reaches_a_person(model, depth=0):
    """Whether a record of ``model`` belongs to an employee, directly or not."""
    for field in model._meta.concrete_fields:
        related = field.related_model if field.is_relation else None
        if related is Employee:
            return True
        if (
            related not in (None, HorillaUser, Company, model)
            and not field.null
            and depth < 3
            and reaches_a_person(related, depth + 1)
        ):
            return True
    return model is Employee


def shown_records(response):
    """(model, pk) of the rows, the groups' rows and the object a page was drawn with."""
    found = set()

    def add(value, depth=0):
        if isinstance(value, models.Model):
            found.add((type(value), value.pk))
        elif isinstance(value, dict):
            for item in value.values():
                add(item, depth + 1)
        elif depth < 6 and hasattr(value, "__iter__") and not isinstance(value, str):
            for item in value:
                add(item, depth + 1)

    for layer in response.context or ():
        for scope in getattr(layer, "dicts", [layer]):
            for name in ("queryset", "groups", "object", "instance"):
                if name in scope:
                    add(scope[name])
    return found


class EveryViewTests(SecurityProofCase):
    maxDiff = None

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.pages = {
            "list": sorted(
                view_routes((HorillaListView, HorillaCardView)), key=lambda x: x[0]
            ),
            "detail": sorted(
                view_routes((HorillaDetailedView, HorillaProfileView)),
                key=lambda x: x[0],
            ),
        }
        cls.records = {}
        for name, company in OWNERS.items():
            owner, made = getattr(cls, name), {}
            for _route, view in (*cls.pages["list"], *cls.pages["detail"]):
                try:
                    with transaction.atomic():
                        cls.records[name, view.model] = store(
                            view.model, owner, getattr(cls, company), made
                        )
                except Exception:  # needs more than the columns say
                    continue

    def rows(self, client, kind, route, records):
        """The ``records`` (owner -> record) that ``client`` is shown at ``route``."""
        if not arguments(route):
            values = [""]
        else:  # the id of the record, or of the person whose page it is
            values = {record.pk for record in records.values()}
            if kind == "list":
                values |= {getattr(self, name).pk for name in records}
        found = set()
        for value in values:
            try:
                with transaction.atomic():
                    found |= shown_records(client.get(fill(route, value), **self.HTMX))
            except Exception:  # an address for another kind of record
                continue
        return {
            name
            for name, record in records.items()
            if (type(record), record.pk) in found
        }

    def walk(self, kind):
        """(view classes that show a record to whom they should not, number of records
        the administrator sees)."""
        clients = {who: self.client_as(who) for who in PERSONAS}
        administrator = self.client_as("superuser")
        open_views, proven = defaultdict(set), 0
        for route, view in self.pages[kind]:
            records = {
                name: self.records[name, view.model]
                for name in OWNERS
                if (name, view.model) in self.records
                # a department or a leave type is nobody's record
                and (name == "other" or reaches_a_person(view.model))
            }
            if not records:
                continue
            proven += len(self.rows(administrator, kind, route, records))
            for who, client in clients.items():
                for name in self.rows(client, kind, route, records):
                    open_views[f"{view.__module__}.{view.__name__}"].add(
                        f"{who} sees {name} at {route}"
                    )
        return open_views, proven

    def check(self, kind):
        open_views, proven = self.walk(kind)
        self.assertGreaterEqual(
            proven, PROVEN[kind], "the walk no longer reaches the pages"
        )
        known = NOT_YET_FIXED | set(OPEN_BY_DESIGN)
        self.assertEqual(
            {
                name: sorted(how)
                for name, how in open_views.items()
                if name not in known
            },
            {},
        )
        walked = {f"{view.__module__}.{view.__name__}" for _, view in self.pages[kind]}
        self.assertEqual(
            sorted((NOT_YET_FIXED & walked) - set(open_views)),
            [],
            "these are fixed now: take them out of NOT_YET_FIXED",
        )

    def test_no_list_shows_the_record_of_somebody_else(self):
        self.check("list")

    def test_no_detail_page_shows_the_record_of_somebody_else(self):
        self.check("detail")
