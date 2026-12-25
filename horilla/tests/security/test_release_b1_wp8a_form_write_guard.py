"""
Guard: a ``view_`` permission never passes a write.

The test sends a POST to every route of the web pages as a user who holds all
``view_`` permissions and nothing else. Each time a view checks or saves a
model form during such a request, the shared rule (horilla/write_rules.py)
must refuse, unless the route is in ``EMPLOYEE_MAY_WRITE`` below: forms an
ordinary employee may send by design.

A new form view that lets this user write fails the test. So does a model
form that is not built on a shared form class, because the rule cannot see it.
"""

import re
import uuid
from unittest import mock

from django.contrib.auth.models import Permission
from django.db import transaction
from django.forms.models import BaseModelForm
from django.urls import URLPattern, URLResolver, get_resolver

from horilla import write_rules
from horilla.testkit import make_employee, make_user
from horilla.tests.security.base import PASSWORD, SecurityProofCase

# Routes that are not web pages of the product, or that end the session.
SKIPPED_PREFIXES = (
    "admin/",
    "api/",
    "__debug__/",
    "media/",
    "static/",
    "i18n/",
    "logout",
    "login",
    "forgot-password",
    "initialize-",
    "load-demo-database",
)

ROUTE_PARAMETER = re.compile(r"<(?:(?P<converter>[^:>]+):)?(?P<name>[^>]+)>")


def _fill(route, number):
    def value(match):
        converter = match.group("converter") or "str"
        if converter == "int":
            return str(number)
        if converter == "uuid":
            return str(uuid.UUID(int=number))
        return str(number)

    return ROUTE_PARAMETER.sub(value, route)


def web_routes(resolver=None, prefix=""):
    """Every route as (name, path pattern with parameters)."""
    resolver = resolver or get_resolver()
    for entry in resolver.url_patterns:
        route = getattr(entry.pattern, "_route", None)
        if route is None:
            # A regular expression route: use it when it has no groups.
            regex = entry.pattern.regex.pattern.lstrip("^").rstrip("$")
            if re.search(r"[()\[\]\\?*+|]", regex):
                continue
            route = regex
        if isinstance(entry, URLResolver):
            yield from web_routes(entry, prefix + route)
        elif isinstance(entry, URLPattern):
            yield entry.name or "", prefix + route


class Observation:
    def __init__(self, name, path, model, editing, rules, allowed):
        self.name = name
        self.path = path
        self.model = model
        self.editing = editing
        self.rules = rules
        self.allowed = allowed

    def __str__(self):
        action = "change" if self.editing else "add"
        rules = ", ".join(
            f"{name}({' '.join(perms)})" for name, perms in self.rules
        )
        return (
            f"{self.name or '-'}\t/{self.path}\t{self.model}\t{action}\t"
            f"{'allowed' if self.allowed else 'refused'}\t{rules or 'no rule'}"
        )


def walk_forms(client, numbers=(1,)):
    """
    POST to every route as the signed-in user of ``client``. Returns the
    decisions of the shared rule and the model forms the rule did not see.
    """
    observations = []
    unseen = []
    current = {}
    real_rule = write_rules.form_write_allowed
    real_is_valid = BaseModelForm.is_valid

    def rule(request, model, instance=None):
        allowed = real_rule(request, model, instance)
        observations.append(
            Observation(
                current["name"],
                current["path"],
                model._meta.label,
                bool(instance is not None and instance.pk),
                write_rules.declared_write_rules(request),
                allowed,
            )
        )
        return allowed

    def is_valid(form):
        if not isinstance(form, write_rules.WriteRuleFormMixin):
            unseen.append(
                (current["name"], current["path"], type(form).__qualname__)
            )
        return real_is_valid(form)

    routes = sorted(set(web_routes()))
    with mock.patch.object(write_rules, "form_write_allowed", rule), mock.patch.object(
        BaseModelForm, "is_valid", is_valid
    ):
        for name, route in routes:
            if route.startswith(SKIPPED_PREFIXES):
                continue
            tried = set()
            for number in numbers:
                path = _fill(route, number)
                if path in tried:
                    continue
                tried.add(path)
                current.update(name=name, path=path)
                try:
                    with transaction.atomic():
                        client.post("/" + path, {}, HTTP_HX_REQUEST="true")
                        transaction.set_rollback(True)
                except Exception:  # a view that fails did not write
                    pass
    return observations, unseen


# Forms an ordinary employee may send by design. The key is the route name,
# the value says why. The view declares the same rule in its code.
OWN_REQUEST = (
    "a request for oneself; the scope rule refuses another employee who is "
    "not a report"
)
EMPLOYEE_MAY_WRITE = {
    "add-anonymous-feedback": "every employee may leave anonymous feedback",
    "edit-anonymous-feedback": "the author edits the own anonymous feedback",
    "add-asset-report": "the function route: the holder of the asset reports on it",
    "asset-request-creation": "an employee asks for an asset",
    "asset-request-update": "the owner edits the own asset request",
    "asset-service-request-creation": "an employee reports a problem with an assigned asset",
    "assign-one": "the scope rule decides: reports of the caller or the add permission; nothing is saved without an employee",
    "create-batch-attendance": "the batch of one's own attendance request",
    "create-reimbursement": "an employee claims an own expense",
    "reimbursement-create": "an employee claims an own expense",
    "create-stage-taskall": "the view lets in a manager of the posted project only",
    "create-task-time-sheet": "the view lets in a manager of the posted project only",
    "document-create": OWN_REQUEST,
    "employee-profile-bank-update": "own bank details",
    "leave-allocation-request-bulk-create": OWN_REQUEST,
    "leave-allocation-request-create": OWN_REQUEST,
    "leave-allocation-request-update": OWN_REQUEST,
    "leave-request-create": "own leave request",
    "user-request": "own leave request",
    "redeem-points": "own bonus points",
    "report-subscription-create": "own report subscription, for reports the owner may open",
    "report-subscription-edit": "own report subscription, for reports the owner may open",
    "standard-report-subscribe": "own report subscription, for reports the owner may open",
    "request-bulk-attendance": OWN_REQUEST,
    "request-new-attendance": OWN_REQUEST,
    "saved-filter": "own saved filter",
    "saved-filter-update": "own saved filter",
    "shift-allocation-request-update": OWN_REQUEST,
    "shift-request": OWN_REQUEST,
    "shift-request-duplicate": OWN_REQUEST,
    "shift-request-reallocate": OWN_REQUEST,
    "shift-request-update": OWN_REQUEST,
    "ticket-create": "every employee may raise a ticket",
    "ticket-update": "the owner edits the own ticket",
    "work-type-request": OWN_REQUEST,
    "work-type-request-duplicate": OWN_REQUEST,
    "work-type-request-update": OWN_REQUEST,
}

# Model forms outside the shared form classes that are known and checked by
# their own view. The key is (route name, form class).
FORMS_WITH_OWN_CHECK = {
    # the flag "this user has seen the tour" on the user's own row
    ("driver-viewed", "DriverForm"): "own tour flag",
}


class ViewPermissionNeverWritesTest(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.viewer_user = make_user("viewer", password=PASSWORD)
        cls.viewer = make_employee(
            company=cls.company_a,
            email="viewer@test.horilla",
            first_name="Viewer",
            last_name="Proof",
            user=cls.viewer_user,
        )
        cls.viewer_user.user_permissions.add(
            *Permission.objects.filter(codename__startswith="view_")
        )
        cls.users["viewer"] = cls.viewer_user

    def test_view_permissions_never_pass_a_form(self):
        observations, unseen = walk_forms(self.client_as("viewer"))
        reached = {item.name for item in observations}
        self.assertGreater(
            len(reached), 45, "the walk no longer reaches the form views"
        )
        passed = sorted(
            {
                str(item)
                for item in observations
                if item.allowed and item.name not in EMPLOYEE_MAY_WRITE
            }
        )
        self.assertEqual(
            passed,
            [],
            "these forms accept a user who holds only view permissions:\n"
            + "\n".join(passed),
        )
        outside = sorted(
            {
                f"{name}\t/{path}\t{form}"
                for name, path, form in unseen
                if (name, form) not in FORMS_WITH_OWN_CHECK
            }
        )
        self.assertEqual(
            outside,
            [],
            "these model forms are not built on a shared form class:\n"
            + "\n".join(outside),
        )

    def test_the_allow_list_has_no_dead_entries(self):
        names = {name for name, _route in web_routes()}
        dead = sorted(set(EMPLOYEE_MAY_WRITE) - names)
        self.assertEqual(dead, [], "routes that no longer exist")
