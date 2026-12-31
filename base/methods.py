import ast
import calendar
import contextlib
import functools
import json
import logging
import os
import random
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

import pandas as pd
import pdfkit
from django import template
from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.staticfiles import finders
from django.core.exceptions import FieldDoesNotExist, ObjectDoesNotExist
from django.core.paginator import Paginator
from django.db import models
from django.db.models import ForeignKey, ManyToManyField, OneToOneField, Q
from django.db.models.functions import Lower
from django.forms.models import ModelChoiceField
from django.http import HttpResponse
from django.template.base import Lexer, TokenType
from django.template.loader import render_to_string
from django.utils.encoding import force_str
from django.utils.translation import gettext as _

from horilla.models import has_xss

logger = logging.getLogger(__name__)

from base.models import (
    DAY,
    Company,
    CompanyLeaves,
    DefaultExportPermission,
    DynamicPagination,
    EmployeeShift,
    EmployeeShiftSchedule,
    Holidays,
    Roster,
    RotatingShiftAssign,
)
from base.rotation import OFF, cycle_ids, owns_weekoffs, rotation_days
from employee.models import Employee, EmployeeWorkInformation
from horilla.export_safety import export_column_allowed, safe_cell
from horilla.field_paths import (
    DENIED_MODELS,
    PROTECTED_APPS,
    SECRET_PART,
    SENSITIVE_PARTS,
    is_valid_field_path,
)
from horilla.horilla_middlewares import _thread_locals

CHART_CONFIG = {
    "offline_employees": {
        "app": "attendance",
        "perm": "employee.view_employee",
        "need_reporting_manager": True,
    },
    "online_employees": {
        "app": "attendance",
        "perm": "employee.view_employee",
        "need_reporting_manager": True,
    },
    "overall_leave_chart": {
        "app": "leave",
        "perm": "leave.view_leaverequest",
    },
    "hired_candidates": {
        "app": "recruitment",
        "perm": "recruitment.view_candidate",
        "need_stage_manager": True,
    },
    "onboarding_candidates": {
        "app": "onboarding",
        "perm": "recruitment.view_candidate",
        "need_stage_manager": True,
    },
    "recruitment_analytics": {
        "app": "recruitment",
        "perm": "recruitment.view_recruitment",
        "need_stage_manager": True,
    },
    "attendance_analytic": {
        "app": "attendance",
        "perm": "attendance.view_attendance",
        "need_reporting_manager": True,
    },
    "hours_chart": {
        "app": "attendance",
        "perm": "attendance.view_attendance",
        "need_reporting_manager": True,
    },
    "objective_status": {
        "app": "pms",
        "perm": "pms.view_employeeobjective",
        "need_reporting_manager": True,
    },
    "key_result_status": {
        "app": "pms",
        "perm": "pms.view_employeekeyresult",
        "need_reporting_manager": True,
    },
    "feedback_status": {
        "app": "pms",
        "perm": "pms.view_feedback",
        "need_reporting_manager": True,
    },
    "shift_request_approve": {
        "app": "base",
        "perm": "base.change_shiftrequest",
        "need_reporting_manager": True,
    },
    "work_type_request_approve": {
        "app": "base",
        "perm": "base.change_worktyperequest",
        "need_reporting_manager": True,
    },
    "overtime_approve": {
        "app": "attendance",
        "perm": "attendance.change_attendance",
        "need_reporting_manager": True,
    },
    "attendance_validate": {
        "app": "attendance",
        "perm": "attendance.change_attendance",
        "need_reporting_manager": True,
    },
    "leave_request_approve": {
        "app": "leave",
        "perm": "leave.change_leaverequest",
        "need_reporting_manager": True,
    },
    "leave_allocation_approve": {
        "app": "leave",
        "perm": "leave.change_leaveallocationrequest",
        "need_reporting_manager": True,
    },
    "asset_request_approve": {
        "app": "asset",
        "perm": "asset.change_assetrequest",
        "need_reporting_manager": True,
    },
    "employee_work_info": {
        "app": "employee",
        "perm": "employee.change_employee",
        "need_reporting_manager": True,
    },
    "employees_chart": {"app": "employee"},
    "gender_chart": {"app": "employee"},
    "department_chart": {"app": "base"},
}

# Tokens that must never resolve in a user-supplied mail-template body —
# they would leak password hashes, session metadata, or full request state.
# Tokens that must never resolve in a user-supplied mail-template body --
# they would leak password hashes, session metadata, or full request state.
_FORBIDDEN_TEMPLATE_ATTRS = frozenset(
    {
        "password",
        "username",
        "META",
        "COOKIES",
        "session",
        "_state",
        "is_superuser",
        "is_staff",
        "user_permissions",
        "groups",
        "token",
        "secret",
        "api_key",
        # Manager methods that dump every column of a related table.
        "values",
        "values_list",
    }
)

# Tags a mail body may use. Everything else is dropped, including the ones that
# read from disk or widen the context: `include`, `extends`, `load`, `debug`,
# `csrf_token`, and any tag a loaded library would add.
#
# This is an allow-list on purpose. Denying only `debug` and `load` left every
# other tag free to carry the very attribute paths the variable check rejects --
# `{% with h=instance.employee_user_id.password %}{{ h }}{% endwith %}` and
# `{% firstof ... %}` both reached the superuser's password hash through the
# reflected mail-template endpoints (GHSA-6fxh-v24c-4cmx).
_ALLOWED_TEMPLATE_TAGS = frozenset(
    {
        "autoescape",
        "endautoescape",
        "comment",
        "endcomment",
        "cycle",
        "resetcycle",
        "filter",
        "endfilter",
        "firstof",
        "for",
        "empty",
        "endfor",
        "if",
        "elif",
        "else",
        "endif",
        "ifchanged",
        "endifchanged",
        "lorem",
        "now",
        "regroup",
        "spaceless",
        "endspaceless",
        "templatetag",
        "url",
        "verbatim",
        "endverbatim",
        "widthratio",
        "with",
        "endwith",
    }
)

# Everything that cannot be part of a Python identifier, so that a whole
# construct splits into the names it could possibly look up:
# `x|default:a.b.password` and `h=a.b.password` both yield "password".
_TEMPLATE_IDENTIFIER_RE = re.compile(r"[^\w]+")


# A quoted literal is never resolved as an attribute path by any builtin that
# renders its value, so it is removed before the scan. That keeps ordinary prose
# like `{{ "Reset your password"|upper }}` intact. The two builtins that do
# resolve a quoted string as a property path -- `dictsort`, `dictsortreversed` --
# sort by it and output the objects, never the resolved value.
_QUOTED_LITERAL_RE = re.compile(r"'[^']*'|\"[^\"]*\"")


@functools.lru_cache(maxsize=1)
def _sensitive_template_words():
    """
    Attribute names that lead to credentials, bank details or payroll data.

    Built from the models themselves rather than typed by hand: every relation
    that points at a protected model (see ``horilla.field_paths``) from outside its
    own app, plus the known pay and bank field names. A hand-written list of a
    dozen words missed ``employee_bank_details`` and every integration secret.
    """
    from django.apps import apps

    words = set(SENSITIVE_PARTS)
    for model in apps.get_models():
        for field in model._meta.get_fields():
            related = getattr(field, "related_model", None)
            if related is None or isinstance(related, str):
                continue
            protected = related._meta.label_lower in DENIED_MODELS or (
                related._meta.app_label in PROTECTED_APPS
                and model._meta.app_label not in PROTECTED_APPS
            )
            if protected:
                words.add(field.name)
                accessor = getattr(field, "get_accessor_name", None)
                if accessor:
                    words.add(accessor())
    return frozenset(words)


def _is_forbidden_word(word):
    return (
        word in _FORBIDDEN_TEMPLATE_ATTRS
        or bool(SECRET_PART.search(word))
        or word in _sensitive_template_words()
    )


def _references_forbidden_attr(contents):
    """
    True if any unquoted part of a `{{ }}` / `{% %}` construct names a
    forbidden attribute -- anywhere in it, not just before the first filter.

    The whole construct is inspected because Django resolves variables in
    filter arguments (`|default:a.b.password`), in tag arguments
    (`{% firstof a.b.password %}`) and in tag assignments
    (`{% with h=a.b.password %}`), not only in the leading lookup path.
    """
    unquoted = _QUOTED_LITERAL_RE.sub(" ", contents)
    return any(
        _is_forbidden_word(word) for word in _TEMPLATE_IDENTIFIER_RE.split(unquoted)
    )


def _only_kept_constructs(body):
    """
    True if every construct in ``body`` is one ``sanitize_mail_template_body``
    would keep, judged by lexing ``body`` itself.

    The sanitizer builds its result by dropping pieces and joining the rest, and
    the renderer then lexes that result afresh. Text on either side of a dropped
    piece can fuse into a construct neither was: ``{`` + a dropped comment +
    ``% firstof x.password %}`` becomes a working tag the per-piece check never
    saw. Judging the final string with the renderer's own lexer closes every such
    case at once, whatever the fragments are.
    """
    for token in Lexer(body).tokenize():
        if token.token_type == TokenType.TEXT:
            continue
        if token.token_type == TokenType.COMMENT:
            return False  # comments are always dropped, so one here was fused
        if _references_forbidden_attr(token.contents):
            return False
        if token.token_type == TokenType.BLOCK:
            tag_name = token.contents.split(None, 1)[0] if token.contents else ""
            if tag_name not in _ALLOWED_TEMPLATE_TAGS:
                return False
    return True


def _strip_all_template_syntax(body):
    """
    Reduce a body to inert text: re-lex and keep only text until no construct
    survives. Each pass is strictly shorter than the last, so this terminates.
    """
    while True:
        tokens = Lexer(body).tokenize()
        if all(token.token_type == TokenType.TEXT for token in tokens):
            return body
        body = "".join(
            token.contents for token in tokens if token.token_type == TokenType.TEXT
        )


def sanitize_mail_template_body(body):
    """
    Strip dangerous Django-template constructs from a user-supplied mail body.

    Mail bodies are rendered through the Django template engine with real model
    instances in the context, and template attribute traversal reaches anything
    hanging off them -- `instance.employee_user_id.password`, for one. This
    removes any construct that could resolve a forbidden attribute, and any tag
    outside `_ALLOWED_TEMPLATE_TAGS`.

    Tokenizing with Django's own lexer rather than matching `{{ ... }}` with a
    regex is deliberate: it is the same lexer that will parse the result, so
    there is no construct the check and the renderer can disagree about.
    """
    if not body:
        return body

    kept = []
    for token in Lexer(body).tokenize():
        if token.token_type == TokenType.TEXT:
            kept.append(token.contents)
        elif token.token_type == TokenType.COMMENT:
            continue  # `{# ... #}` is never rendered
        elif token.token_type == TokenType.VAR:
            if not _references_forbidden_attr(token.contents):
                kept.append("{{ " + token.contents + " }}")
        else:  # TokenType.BLOCK
            tag_name = token.contents.split(None, 1)[0] if token.contents else ""
            if tag_name in _ALLOWED_TEMPLATE_TAGS and not _references_forbidden_attr(
                token.contents
            ):
                kept.append("{% " + token.contents + " %}")

    sanitized = "".join(kept)

    # Dropping one half of a block tag leaves source that will not compile --
    # removing `{% with ... %}` strands its `{% endwith %}` -- and every caller
    # compiles this return value immediately. Fall back to inert text rather
    # than raising a TemplateSyntaxError out of a mail send.
    try:
        template.Template(sanitized)
    except Exception:
        sanitized = _strip_all_template_syntax(body)

    # Dropping pieces can fuse the text around them into a new construct (see
    # _only_kept_constructs). If the result is not exactly what was meant to be
    # kept, refuse it: inert text is better than a guess.
    if not _only_kept_constructs(sanitized):
        sanitized = _strip_all_template_syntax(body)

    return sanitized


def sanitize_mail_template_placeholders(body, allowed_template_words):
    """
    Keep only known-safe ``{{ ... }}`` placeholders in user-provided mail bodies.

    Args:
        body (str): Raw user-provided HTML/template content.
        allowed_template_words (set[str]): Allowed placeholder expressions like
            ``instance.get_full_name`` or ``instance.get_interview|safe``.

    Returns:
        str: Body with unknown template variables and all template tags removed.
    """
    if not body:
        return body

    allowed_words = {
        word.replace(" ", "") for word in (allowed_template_words or set())
    }

    def _keep_only_allowed_variable(match):
        original = match.group(0)
        # Normalize whitespace so bypasses like `{{ instance . get_full_name }}`
        # compare against the canonical allowlist entries.
        expression = re.sub(r"\s+", "", match.group(1))
        return original if expression in allowed_words else ""

    # Keep only allowlisted variables.
    body = re.sub(
        r"\{\{(.*?)\}\}",
        _keep_only_allowed_variable,
        body,
        flags=re.DOTALL,
    )
    # Drop all `{% ... %}` blocks in previews (debug/if/for/load/etc.).
    body = re.sub(r"\{%(.*?)%\}", "", body, flags=re.DOTALL)

    # The two substitutions above can fuse the text around what they removed into
    # a construct that was never checked. Keep the result only if it holds
    # nothing but text and allowed placeholders, judged by the renderer's lexer.
    for token in Lexer(body).tokenize():
        if token.token_type == TokenType.TEXT:
            continue
        if token.token_type == TokenType.VAR and (
            re.sub(r"\s+", "", token.contents) in allowed_words
        ):
            continue
        return _strip_all_template_syntax(body)
    return body


def build_safe_template_request(request):
    """
    Build a sanitized request proxy for template rendering.

    Keeps a `request` object available in context while preventing access to
    sensitive request/user internals such as password hashes, META, session,
    csrf token internals, etc.
    """
    user = getattr(request, "user", None)
    safe_user = SimpleNamespace(
        id=getattr(user, "id", None),
        username=getattr(user, "username", ""),
        is_authenticated=bool(getattr(user, "is_authenticated", False)),
        is_staff=bool(getattr(user, "is_staff", False)),
        is_superuser=bool(getattr(user, "is_superuser", False)),
    )

    return SimpleNamespace(
        method=getattr(request, "method", ""),
        path=getattr(request, "path", ""),
        user=safe_user,
    )


def users_count(self):
    """
    Restrict Group users_count to selected company context
    """
    return Employee.objects.filter(employee_user_id__in=self.user_set.all()).count()


Group.add_to_class("users_count", property(users_count))


# def filtersubordinates(request, queryset, perm=None, field="employee_id"):
#     """
#     This method is used to filter out subordinates queryset element.
#     """
#     user = request.user
#     if user.has_perm(perm):
#         return queryset

#     if not request:
#         return queryset
#     if NESTED_SUBORDINATE_VISIBILITY:
#         current_managers = [
#             request.user.employee_get.id,
#         ]
#         all_subordinates = Q(
#             **{
#                 f"{field}__employee_work_info__reporting_manager_id__in": current_managers
#             }
#         )

#         while True:
#             sub_managers = queryset.filter(
#                 **{
#                     f"{field}__employee_work_info__reporting_manager_id__in": current_managers
#                 }
#             ).values_list(f"{field}__id", flat=True)
#             if not sub_managers.exists():
#                 break
#             current_managers = sub_managers
#             all_subordinates |= Q(
#                 **{
#                     f"{field}__employee_work_info__reporting_manager_id__in": sub_managers
#                 }
#             )

#         return queryset.filter(all_subordinates)

#     manager = Employee.objects.filter(employee_user_id=user).first()

#     if field:
#         filter_expression = f"{field}__employee_work_info__reporting_manager_id"
#         queryset = queryset.filter(**{filter_expression: manager})
#         return queryset

#     queryset = queryset.filter(
#         employee_id__employee_work_info__reporting_manager_id=manager
#     )
#     return queryset


def filtersubordinates(
    request,
    queryset,
    perm=None,
    field="employee_id",
    nested=settings.NESTED_SUBORDINATE_VISIBILITY,
):
    """
    Filters a queryset to include only the current user's subordinates.
    Respects the user's permission: if the user has `perm`, returns full queryset.

    Args:
        request: HttpRequest
        queryset: Django queryset to filter
        perm: permission codename string
        field: ForeignKey field pointing to Employee (default "employee_id")
        nested: if True, include all nested subordinates; else only direct subordinates

    Returns:
        Filtered queryset
    """
    user = request.user

    if perm and user.has_perm(perm):
        return queryset  # User has permission to view all

    if not hasattr(user, "employee_get") or user.employee_get is None:
        return queryset.none()  # No employee associated, return empty

    # Get subordinate employee IDs
    sub_ids = get_subordinate_employee_ids(request, nested=nested)

    # Include own records explicitly
    own_id = user.employee_get.id

    # Build filter
    filter_ids = sub_ids + [own_id] if sub_ids else [own_id]

    # Return filtered queryset
    return queryset.filter(**{f"{field}__id__in": filter_ids})


def filter_own_records(request, queryset, perm=None):
    """
    This method is used to filter out subordinates queryset element.
    """
    user = request.user
    if user.has_perm(perm):
        return queryset
    queryset = queryset.filter(employee_id=request.user.employee_get)
    return queryset


def filter_own_and_subordinate_recordes(request, queryset, perm=None):
    """
    This method is used to filter out subordinates queryset along with own queryset element.
    """
    user = request.user
    if user.has_perm(perm):
        return queryset
    queryset = filter_own_records(request, queryset, perm) | filtersubordinates(
        request, queryset, perm
    )
    return queryset


def filtersubordinatesemployeemodel(request, queryset, perm=None):
    """
    This method is used to filter out all subordinates in the entire reporting chain.
    """
    user = request.user
    if user.has_perm(perm):
        return queryset

    if not request:
        return queryset

    if settings.NESTED_SUBORDINATE_VISIBILITY:
        # Initialize the set of subordinates with the current manager(s)
        current_managers = [
            request.user.employee_get.id,
        ]
        all_subordinates = Q(
            employee_work_info__reporting_manager_id__in=current_managers
        )

        # Iteratively find subordinates in the chain
        while True:
            sub_managers = queryset.filter(
                employee_work_info__reporting_manager_id__in=current_managers
            ).values_list("id", flat=True)

            if not sub_managers.exists():
                break

            current_managers = sub_managers
            all_subordinates |= Q(
                employee_work_info__reporting_manager_id__in=sub_managers
            )

        # Apply the filter to the queryset
        return queryset.filter(all_subordinates).distinct()

    manager = Employee.objects.filter(employee_user_id=user).first()
    queryset = queryset.filter(employee_work_info__reporting_manager_id=manager)
    return queryset


def is_reportingmanager(request):
    """
    This method is used to check weather the employee is reporting manager or not.
    """
    try:
        user = request.user
        return user.employee_get.reporting_manager.all().exists()
    except:
        return False


# def choosesubordinates(
#     request,
#     form,
#     perm,
# ):
#     user = request.user
#     if user.has_perm(perm):
#         return form
#     manager = Employee.objects.filter(employee_user_id=user).first()
#     queryset = Employee.objects.filter(employee_work_info__reporting_manager_id=manager)
#     form.fields["employee_id"].queryset = queryset
#     return form


def choosesubordinates(request, form, perm):
    """
    Dynamically set subordinate choices for employee field based on permissions
    and nested subordinate visibility.
    """
    user = request.user
    if user.has_perm(perm):
        return form
    manager = Employee.objects.filter(employee_user_id=user).first()
    if not manager:
        return form

    # Start with direct subordinates
    current_managers = [manager.id]
    all_subordinates = Q(employee_work_info__reporting_manager_id__in=current_managers)

    if settings.NESTED_SUBORDINATE_VISIBILITY:
        # Recursively find all subordinates in the chain
        while True:
            sub_managers = Employee.objects.filter(
                employee_work_info__reporting_manager_id__in=current_managers
            ).values_list("id", flat=True)

            if not sub_managers.exists():
                break

            current_managers = sub_managers
            all_subordinates |= Q(
                employee_work_info__reporting_manager_id__in=sub_managers
            )

    queryset = Employee.objects.filter(all_subordinates).distinct()

    # Assign to form field
    if "employee_id" in form.fields:
        form.fields["employee_id"].queryset = queryset

    return form


def get_subordinate_employee_ids(
    request, nested=settings.NESTED_SUBORDINATE_VISIBILITY
):
    """
    Returns a list of subordinate Employee IDs under the current user.

    If nested=True, includes all subordinates recursively across the reporting hierarchy.
    If nested=False, includes only direct subordinates.
    """
    user = request.user
    if not hasattr(user, "employee_get"):
        return []

    manager_id = user.employee_get.id

    if nested:
        # Recursive approach for all levels
        current_managers = [manager_id]
        all_sub_ids = set()

        while current_managers:
            sub_ids = list(
                Employee.objects.filter(
                    employee_work_info__reporting_manager_id__in=current_managers
                ).values_list("id", flat=True)
            )
            if not sub_ids:
                break
            all_sub_ids.update(sub_ids)
            current_managers = sub_ids

        return list(all_sub_ids)
    else:
        # Only direct subordinates
        direct_sub_ids = list(
            Employee.objects.filter(
                employee_work_info__reporting_manager_id=manager_id
            ).values_list("id", flat=True)
        )
        return direct_sub_ids


def can_view_shift_request(user, shift_request):
    """The requester, the employee asked to take the shift, a holder of the
    view permission, or the reporting manager of either."""
    from horilla.decorators import can_act_on_employee

    employee = getattr(user, "employee_get", None)
    if employee is not None and employee in (
        shift_request.employee_id,
        shift_request.reallocate_to,
    ):
        return True
    return any(
        can_act_on_employee(user, target, "base.view_shiftrequest")
        for target in (shift_request.employee_id, shift_request.reallocate_to)
        if target is not None
    )


def employees_in_scope(request, employee_ids, perm, include_self=False):
    """
    Whether the caller may act on every employee in ``employee_ids``.

    True when the caller holds ``perm``, or every id is one of the caller's
    subordinates (or the caller, with ``include_self``). It is the same rule
    ``choosesubordinates`` applies to an employee dropdown, enforced on the
    server for the ids that were actually submitted.
    """
    if request.user.has_perm(perm):
        return True
    employee = getattr(request.user, "employee_get", None)
    if employee is None:
        return False
    allowed = {
        str(pk)
        for pk in get_subordinate_employee_ids(
            request, nested=settings.NESTED_SUBORDINATE_VISIBILITY
        )
    }
    if include_self:
        allowed.add(str(employee.id))
    return all(str(pk) in allowed for pk in employee_ids)


def choosesubordinatesemployeemodel(request, form, perm):
    user = request.user
    if user.has_perm(perm):
        return form
    manager = Employee.objects.filter(employee_user_id=user).first()
    queryset = Employee.objects.filter(employee_work_info__reporting_manager_id=manager)

    form.fields["employee_id"].queryset = queryset
    return form


orderingList = [
    {
        "id": "",
        "field": "",
        "ordering": "",
    }
]


def sortby(request, queryset, key):
    """
    This method is used to sort query set by asc or desc
    """
    global orderingList
    id = request.user.id
    # here will create dictionary object to the global orderingList if not exists,
    # if exists then method will switch corresponding object ordering.
    filtered_list = [x for x in orderingList if x["id"] == id]
    ordering = filtered_list[0] if filtered_list else None
    if ordering is None:
        ordering = {
            "id": id,
            "field": None,
            "ordering": "-",
        }
        orderingList.append(ordering)
    sortby = request.GET.get(key)
    sort_count = request.GET.getlist(key).count(sortby)
    if sortby and not is_valid_field_path(queryset.model, sortby):
        # Ordering by a field the caller may not read would leak it through the
        # order of the rows, so an unacceptable key is ignored.
        sortby = None
    order = None
    if sortby is not None and sortby != "":
        field_parts = sortby.split("__")

        model_meta = queryset.model._meta

        # here will update the orderingList
        ordering["field"] = sortby
        if sort_count % 2 == 0:
            ordering["ordering"] = "-"
            order = sortby
        else:
            ordering["ordering"] = ""
            order = f"-{sortby}"

        for part in field_parts:
            field = model_meta.get_field(part)
            if isinstance(field, models.ForeignKey):
                model_meta = field.related_model._meta
            else:
                if isinstance(field, models.CharField):
                    queryset = queryset.annotate(lower_title=Lower(sortby))
                    queryset = queryset.order_by(f"{ordering['ordering']}lower_title")
                else:
                    queryset = queryset.order_by(f'{ordering["ordering"]}{sortby}')

        orderingList = [item for item in orderingList if item["id"] != id]
        orderingList.append(ordering)
    setattr(request, "sort_option", {})
    request.sort_option["order"] = order

    return queryset


def random_color_generator():
    r = random.randint(0, 255)
    g = random.randint(0, 255)
    b = random.randint(0, 255)
    if r == g or g == b or b == r:
        random_color_generator()
    return f"rgba({r}, {g}, {b} , 0.7)"


# color_palette=[]
# Function to generate distinct colors for each object
def generate_colors(num_colors):
    # Define a color palette with distinct colors
    color_palette = [
        "rgba(255, 99, 132, 1)",  # Red
        "rgba(54, 162, 235, 1)",  # Blue
        "rgba(255, 206, 86, 1)",  # Yellow
        "rgba(75, 192, 192, 1)",  # Green
        "rgba(153, 102, 255, 1)",  # Purple
        "rgba(255, 159, 64, 1)",  # Orange
    ]

    if num_colors > len(color_palette):
        for i in range(num_colors - len(color_palette)):
            color_palette.append(random_color_generator())

    colors = []
    for i in range(num_colors):
        # color=random_color_generator()
        colors.append(color_palette[i % len(color_palette)])

    return colors


def get_key_instances(model, data_dict, filter_class=None):
    # Get all the models in the Django project
    all_models = apps.get_models()

    # Initialize a list to store related models include the function argument model as foreignkey
    related_models = []

    # Iterate through all models
    for other_model in all_models:
        # Iterate through fields of the model
        for field in other_model._meta.fields:
            # Check if the field is a ForeignKey and related to the function argument model
            if isinstance(field, ForeignKey) and field.related_model == model:
                related_models.append(other_model)
                break

    # Iterate through related models to filter instances
    for related_model in related_models:
        # Get all fields of the related model
        related_model_fields = related_model._meta.get_fields()

        # Iterate through fields to find ForeignKey fields
        for field in related_model_fields:
            if isinstance(field, ForeignKey):
                # Get the related name and field name
                related_name = field.related_query_name()
                field_name = field.name

                # Check if the related name exists in data_dict
                if related_name in data_dict:
                    # Get the related_id from data_dict
                    related_id_list = data_dict[related_name]
                    related_id = int(related_id_list[0])

                    # Filter instances based on the field and related_id
                    filtered_instance = related_model.objects.filter(
                        **{field_name: related_id}
                    ).first()

                    # Store the filtered instance back in data_dict
                    data_dict[related_name] = [str(filtered_instance)]

    # Get all the fields in the argument model
    model_fields = model._meta.get_fields()
    foreign_key_field_names = [
        field.name
        for field in model_fields
        if isinstance(field, ForeignKey or OneToOneField)
    ]
    # Create a list of field names that are present in data_dict
    present_foreign_key_field_names = [
        key for key in foreign_key_field_names if key in data_dict
    ]

    for field_name in present_foreign_key_field_names:
        try:
            # Get the list of integer values from data_dict for the field
            field_values = [int(value) for value in data_dict[field_name]]

            # Get the related model of the ForeignKey field
            related_model = model._meta.get_field(field_name).remote_field.model

            # Get the instances of the related model using the field values
            related_instances = related_model.objects.filter(id__in=field_values)

            # Create a list of string representations of the instances
            related_strings = [str(instance) for instance in related_instances]

            # Update data_dict with the list of string representations
            data_dict[field_name] = related_strings
        except (ObjectDoesNotExist, ValueError):
            pass

    # A FilterSet field can alias a foreign key under a query param name
    # that doesn't match the model's field name (e.g. AssetFilter's
    # "category" -> field_name="asset_category_id", kept short for
    # dashboard-style deep links). Such a param is invisible to the
    # field-name match above, so its filter tag would otherwise be left
    # showing the raw id instead of the related instance's name.
    if filter_class is not None:
        for filter_name, filter_instance in filter_class.base_filters.items():
            field_name = getattr(filter_instance, "field_name", None)
            if not field_name or field_name == filter_name:
                continue
            if filter_name not in data_dict or field_name in data_dict:
                continue
            try:
                field = model._meta.get_field(field_name)
            except Exception:
                continue
            if not isinstance(field, (ForeignKey, OneToOneField)):
                continue
            try:
                field_values = [int(value) for value in data_dict[filter_name]]
                related_model = field.remote_field.model
                related_instances = related_model.objects.filter(id__in=field_values)
                data_dict[filter_name] = [
                    str(instance) for instance in related_instances
                ]
            except (ObjectDoesNotExist, ValueError):
                pass

    # A param can also reach a foreign key through relations
    # (e.g. "employee_work_info__job_position_id"), which the direct
    # field-name match above never sees, leaving the raw id in its filter tag.
    for key in list(data_dict):
        if "__" not in key:
            continue
        try:
            field = model
            for part in key.split("__"):
                field = (
                    field._meta
                    if hasattr(field, "_meta")
                    else field.related_model._meta
                ).get_field(part)
            if not isinstance(field, (ForeignKey, OneToOneField)):
                continue
            ids = [int(value) for value in data_dict[key]]
            data_dict[key] = [
                str(instance)
                for instance in field.remote_field.model.objects.filter(id__in=ids)
            ]
        except Exception:
            continue

    # Create a list of field names that are ManyToManyField
    many_to_many_field_names = [
        field.name for field in model_fields if isinstance(field, ManyToManyField)
    ]
    # Create a list of field names that are present in data_dict for ManyToManyFields
    present_many_to_many_field_names = [
        key for key in many_to_many_field_names if key in data_dict
    ]

    for field_name in present_many_to_many_field_names:
        try:
            # Get the related model of the ManyToMany field
            related_model = model._meta.get_field(field_name).remote_field.model
            # Get a list of integer values from data_dict for the field
            field_values = [int(value) for value in data_dict[field_name]]

            # Filter instances of the related model based on the field values
            related_instances = related_model.objects.filter(id__in=field_values)

            # Update data_dict with the string representations of related instances
            data_dict[field_name] = [str(instance) for instance in related_instances]
        except (ObjectDoesNotExist, ValueError):
            pass

    nested_fields = [
        key
        for key in data_dict
        if "__" in key and not key.endswith("gte") and not key.endswith("lte")
    ]
    for key in nested_fields:
        field_names = key.split("__")
        field_values = data_dict[key]
        if (
            field_values != ["unknown"]
            and field_values != ["true"]
            and field_values != ["false"]
        ):
            nested_instance = get_nested_instances(model, field_names, field_values)
            if nested_instance is not None:
                data_dict[key] = nested_instance

    if "id" in data_dict:
        id = data_dict["id"][0]
        object = model.objects.filter(id=id).first()
        object = str(object)
        del data_dict["id"]
        data_dict["Object"] = [object]
    keys_to_remove = [
        key
        for key, value in data_dict.items()
        if value == ["unknown"]
        or key
        in [
            "sortby",
            "orderby",
            "view",
            "page",
            "group_by",
            "target",
            "rpage",
            "instances_ids",
            "asset_list",
            "vpage",
            "opage",
            "click_id",
            "csrfmiddlewaretoken",
            "assign_sortby",
            "request_sortby",
            "asset_under",
            "breadcrumb_nav",
        ]
        or "dynamic_page" in key
    ]
    if not "search" in data_dict:
        if "search_field" in data_dict:
            del data_dict["search_field"]

    for key in keys_to_remove:
        del data_dict[key]
    return data_dict


def get_nested_instances(model, field_names, field_values):
    try:
        related_model = model
        for field_name in field_names:
            try:
                related_field = related_model._meta.get_field(field_name)
            except:
                pass
            try:
                related_model = related_field.remote_field.model
            except:
                pass
        object_ids = [int(value) for value in field_values if value != "not_set"]
        related_instances = related_model.objects.filter(id__in=object_ids)
        result = [str(instance) for instance in related_instances]
        if "not_set" in field_values:
            result.insert(0, "not_set")
        return result
    except (ObjectDoesNotExist, ValueError):
        return None


def closest_numbers(numbers: list, input_number: int) -> tuple:
    """
    This method is used to find previous and next of numbers
    """
    previous_number = input_number
    next_number = input_number
    try:
        numbers = list(map(int, numbers))
        index = numbers.index(input_number)
        if index > 0:
            previous_number = numbers[index - 1]
        else:
            previous_number = numbers[-1]
        if index + 1 == len(numbers):
            next_number = numbers[0]
        elif index < len(numbers):
            next_number = numbers[index + 1]
        else:
            next_number = numbers[0]
    except (ValueError, TypeError):
        # A non-numeric id in the list, or input_number not present in it.
        # Both mean there is no previous/next to report, which the None
        # defaults already express.
        logger.debug("neighbour lookup skipped for %r", input_number, exc_info=True)
    return (previous_number, next_number)


def export_field_label(verbose_name):
    """
    Django derives a boolean field's default verbose name by just replacing
    the underscores in its field name (e.g. "is_holiday" -> "is holiday"),
    so export column pickers built from model fields show flags like that
    in lowercase with a stray leading "is", unlike the other, explicitly
    labelled columns in the same list. Drop that "is " and title-case the
    rest so it reads like the rest of the list.
    """
    label = str(verbose_name)
    if label[:3].lower() == "is ":
        label = label[3:].strip().title()
    return label


def format_export_value(value, time_format, date_format):
    if isinstance(value, time):
        # Convert the string to a datetime.time object
        check_in_time = datetime.strptime(str(value).split(".")[0], "%H:%M:%S").time()

        # Print the formatted time for each format
        for format_name, format_string in settings.HORILLA_TIME_FORMATS.items():
            if format_name == time_format:
                value = check_in_time.strftime(format_string)

    elif type(value) is date:
        # Convert the string to a datetime.date object
        start_date = datetime.strptime(str(value), "%Y-%m-%d").date()
        # Print the formatted date for each format
        for format_name, format_string in settings.HORILLA_DATE_FORMATS.items():
            if format_name == date_format:
                value = start_date.strftime(format_string)

    elif isinstance(value, datetime):
        value = str(value)

    return value


# Apps whose models make up the HR data surface this app is meant to
# export. Mirrors base.signals._ALL_HRMS_APP_LABELS minus "auth" -- "auth"
# is kept out on purpose so credential/ACL tables (User, Group, Permission)
# can never be pulled through a generic export path, even by a superuser
# or a company-wide "Default Export Access" toggle.
_EXPORTABLE_APP_LABELS = {
    "base",
    "employee",
    "leave",
    "attendance",
    "payroll",
    "recruitment",
    "onboarding",
    "offboarding",
    "asset",
    "helpdesk",
    "project",
    "pms",
    "biometric",
    "horilla_documents",
    "horilla_automations",
    "horilla_audit",
    "accessibility",
}


def has_export_access(request, model):
    """
    Centralized export-access check reused by every export endpoint.

    A model must first belong to ``_EXPORTABLE_APP_LABELS`` -- this is
    checked unconditionally, before any role/permission bypass, so an
    endpoint that resolves ``model`` from client-supplied input can't be
    pointed at an arbitrary Django model (e.g. ``auth.User``) outside the
    app's own HR data surface.

    Superusers always have access to whitelisted models. When the
    "Default Export Access" setting is enabled for the requesting user's
    current company, every user of that company may export data.
    Otherwise access falls back to the per-module ``export_<model>``
    permission.

    A missing row still reads as enabled, for backwards compatibility.
    That fallback should now be unreachable: migration
    ``base.0003_seed_default_export_permission`` seeds a row per company
    and ``create_default_export_permission`` adds one for each new
    company, so the setting is an explicit, visible value rather than
    permissive-by-absence.
    """
    if model._meta.app_label not in _EXPORTABLE_APP_LABELS:
        return False

    user = request.user
    if user.is_superuser:
        return True

    selected_company = request.session.get("selected_company")
    if not selected_company or selected_company == "all":
        company = None
    else:
        company = Company.objects.filter(id=selected_company).first()

    setting = DefaultExportPermission.objects.filter(company_id=company).first()
    if setting is None or setting.is_enabled:
        return True

    export_codename = f"{model._meta.app_label}.export_{model._meta.model_name}"
    return user.has_perm(export_codename)


def export_data(request, model, form_class, filter_class, file_name, perm=None):
    fields_mapping = {
        "male": _("Male"),
        "female": _("Female"),
        "other": _("Other"),
        "draft": _("Draft"),
        "active": _("Active"),
        "expired": _("Expired"),
        "terminated": _("Terminated"),
        "weekly": _("Weekly"),
        "monthly": _("Monthly"),
        "after": _("After"),
        "semi_monthly": _("Semi-Monthly"),
        "hourly": _("Hourly"),
        "daily": _("Daily"),
        "full_day": _("Full Day"),
        "first_half": _("First Half"),
        "second_half": _("Second Half"),
        "requested": _("Requested"),
        "approved": _("Approved"),
        "cancel_requested": _("Cancel Requested"),
        "cancelled": _("Cancelled"),
        "rejected": _("Rejected"),
        "cancelled_and_rejected": _("Cancelled & Rejected"),
        "late_come": _("Late Arrival"),
        "early_out": _("Early Departure"),
    }
    employee = request.user.employee_get
    work_info = EmployeeWorkInformation.objects.filter(employee_id=employee).first()
    time_format = (
        work_info.company_id.time_format
        if work_info and work_info.company_id
        else "HH:mm"
    )
    date_format = (
        work_info.company_id.date_format
        if work_info and work_info.company_id
        else "MMM. D, YYYY"
    )

    from horilla.http.response import HorillaRedirect

    if not has_export_access(request, model):
        return HorillaRedirect(
            request, message=_("You don't have access to export this data")
        )

    selected_columns = []
    today_date = date.today().strftime("%Y-%m-%d")
    file_name = f"{file_name}_{today_date}.xlsx"
    data_export = {}

    form = form_class()
    model_fields = model._meta.get_fields()
    # An export of per-employee records is limited to the requester's own and
    # their team's unless they hold the model's view permission, which is the
    # default for callers that name no `perm`. Models with no employee_id
    # (holidays, candidates) have nothing to scope by here.
    if perm is None and any(f.name == "employee_id" for f in model._meta.fields):
        perm = f"{model._meta.app_label}.view_{model._meta.model_name}"
    export_objects = filter_class(request.GET).qs
    # What a request may select by id: the scoped set, not the whole model.
    selectable_objects = model.objects.all()
    if perm:
        export_objects = filtersubordinates(request, export_objects, perm)
        selectable_objects = filtersubordinates(request, selectable_objects, perm)

    # If the caller selected specific rows in the list view (instance_ids),
    # export exactly those - not whatever the filter fields happen to match -
    # same convention as the standalone quick-export button and the Employee
    # export flow. No selection falls back to the filtered queryset above,
    # unchanged.
    instance_ids = request.GET.get("instance_ids")
    has_instance_ids = False
    if instance_ids:
        with contextlib.suppress(ValueError, SyntaxError):
            instance_ids = ast.literal_eval(instance_ids)
            if instance_ids:
                export_objects = selectable_objects.filter(pk__in=instance_ids)
                has_instance_ids = True

    selected_fields = request.GET.getlist("selected_fields")

    if not selected_fields:
        selected_fields = form.fields["selected_fields"].initial
        if not has_instance_ids:
            ids = request.GET.get("ids", "[]")
            id_list = json.loads(ids)
            export_objects = selectable_objects.filter(id__in=id_list)

    choices_map = dict(form.fields["selected_fields"].choices)
    for value in selected_fields:
        # A form may offer every field of its model; a secret-like one
        # (a portal password hash, a token) is never written to a file.
        if value in choices_map and export_column_allowed(model, value):
            selected_columns.append((value, choices_map[value]))

    select_related_paths = set()
    for field_name in selected_fields:
        parts = field_name.split("__")
        relation_parts = parts[:-1] if len(parts) > 1 else parts
        valid_parts = []
        current_model = model
        for part in relation_parts:
            try:
                field = current_model._meta.get_field(part)
            except FieldDoesNotExist:
                valid_parts = []
                break
            if not field.is_relation:
                valid_parts = []
                break
            valid_parts.append(part)
            current_model = field.related_model
        if valid_parts:
            select_related_paths.add("__".join(valid_parts))
    if select_related_paths:
        export_objects = export_objects.select_related(*select_related_paths)

    for field_name, verbose_name in selected_columns:
        if field_name in selected_fields:
            data_export[verbose_name] = []
            for obj in export_objects:
                value = obj
                nested_attributes = field_name.split("__")
                for attr in nested_attributes:
                    value = getattr(value, attr, None)
                    if value is None:
                        break
                if value is True:
                    value = _("Yes")
                elif value is False:
                    value = _("No")
                if value in fields_mapping:
                    value = fields_mapping[value]
                if value == "None":
                    value = " "
                if field_name == "month":
                    value = _(value.title())

                # Check if the type of 'value' is time
                value = format_export_value(value, time_format, date_format)
                # Employee-entered text reaching a spreadsheet cell can
                # execute when the file is opened (=HYPERLINK(...) will
                # exfiltrate neighbouring cells), so guard every value at the
                # one point they all pass through.
                data_export[verbose_name].append(safe_cell(value))

    data_frame = pd.DataFrame(data=data_export)

    response = HttpResponse(content_type="application/ms-excel")
    response["Content-Disposition"] = f'attachment; filename="{file_name}"'

    writer = pd.ExcelWriter(response, engine="xlsxwriter")
    data_frame.to_excel(writer, index=False, sheet_name="Sheet1")
    workbook = writer.book
    center_format = workbook.add_format({"align": "center"})
    worksheet = writer.sheets["Sheet1"]
    worksheet.set_column("A:Z", 18, center_format)
    writer.close()

    return response


def reload_queryset(fields):
    """
    Reloads querysets in the form based on active filters and selected company.
    """
    request = getattr(_thread_locals, "request", None)
    selected_company = request.session.get("selected_company") if request else None

    recruitment_installed = apps.is_installed("recruitment")
    model_filters = {
        "Employee": {"is_active": True},
        "Candidate": {"is_active": True} if recruitment_installed else None,
    }

    for field in fields.values():
        if not isinstance(field, ModelChoiceField):
            continue

        model = field.queryset.model
        model_name = model.__name__

        if model_name == "Company":
            if selected_company and selected_company != "all":
                field.queryset = model.objects.filter(id=selected_company)
            elif selected_company == "all" and request:
                allowed = getattr(request, "allowed_company_ids", None)
                if allowed is not None:
                    field.queryset = model.objects.filter(id__in=allowed)
                else:
                    field.queryset = model.objects.all()
            else:
                field.queryset = model.objects.all()
        elif (filters := model_filters.get(model_name)) is not None:
            field.queryset = model.objects.filter(**filters)
        elif model_name == "Permission":
            # Rendering permission choices calls str(permission), which touches
            # content_type; without select_related that's one query per permission.
            field.queryset = model.objects.select_related("content_type").all()
        else:
            field.queryset = model.objects.all()

    return fields


# def check_manager(employee, instance):


#     try:
#         if isinstance(instance, Employee):
#             return instance.employee_work_info.reporting_manager_id == employee
#         return employee == instance.employee_id.employee_work_info.reporting_manager_id
#     except:
#         return False


def check_manager(employee, instance, nested=settings.NESTED_SUBORDINATE_VISIBILITY):
    """
    Check if the given employee manages the instance employee.
    Supports both direct and nested (indirect) checks.
    """

    try:
        # Get the target employee
        target_employee = (
            instance if isinstance(instance, Employee) else instance.employee_id
        )

        # Direct manager check
        direct_manager = target_employee.employee_work_info.reporting_manager_id
        if not nested:
            return direct_manager == employee

        # Recursive (nested) manager check
        current_manager = direct_manager
        while current_manager:
            if current_manager == employee:
                return True
            current_manager = current_manager.employee_work_info.reporting_manager_id

        return False

    except Exception:
        return False


def check_owner(employee, instance):
    try:
        if isinstance(instance, Employee):
            return employee == instance
        return employee == instance.employee_id
    except:
        return False


def link_callback(uri, rel):
    """
    Convert HTML URIs to absolute system paths so xhtml2pdf can access those
    resources
    """
    if not uri.startswith("/static"):
        return uri
    uri = "payroll/fonts/Poppins_Regular.ttf"
    result = finders.find(uri)
    if result:
        if not isinstance(result, (list, tuple)):
            result = [result]

        result = list(os.path.realpath(path) for path in result)
        path = result[0]

    else:
        sUrl = settings.STATIC_URL
        sRoot = settings.STATIC_ROOT
        mUrl = settings.MEDIA_URL
        mRoot = settings.MEDIA_ROOT

        if uri.startswith(sUrl):
            path = os.path.join(sRoot, uri.replace(sUrl, ""))
        else:
            return uri

    if os.name == "nt":
        return uri

    if not os.path.isfile(path):
        raise RuntimeError("media URI must start with %s or %s" % (sUrl, mUrl))
    return path


# def generate_pdf(template_path, context, path=True, title=None, html=True):
#     template_path = template_path
#     context_data = context
#     title = (
#         f"""{context_data.get("employee")}'s payslip for {context_data.get("range")}.pdf"""
#         if not title
#         else title
#     )
#     response = HttpResponse(content_type="application/pdf")
#     response["Content-Disposition"] = f"attachment; filename={title}"

#     if html:
#         html = template_path
#     else:
#         template = get_template(template_path)
#         html = template.render(context_data)

#     pisa_status = pisa.CreatePDF(
#         html.encode("utf-8"),
#         dest=response,
#         link_callback=link_callback,
#     )

#     if pisa_status.err:
#         return HttpResponse("We had some errors <pre>" + html + "</pre>")

#     return response


def pdfkit_configuration():
    """
    pdfkit pointed at wkhtmltopdf, found even when it is not on PATH.

    pdfkit looks the program up on PATH (``where`` on Windows) and fails with
    'No wkhtmltopdf executable found: b""' when the installer did not add it, as the
    Windows installer by default does not. WKHTMLTOPDF_PATH, then the usual
    install folders, are tried before leaving it to pdfkit's own search.
    """
    import os
    import shutil

    candidates = [
        os.environ.get("WKHTMLTOPDF_PATH"),
        shutil.which("wkhtmltopdf"),
        "C:/Program Files/wkhtmltopdf/bin/wkhtmltopdf.exe",
        "C:/Program Files (x86)/wkhtmltopdf/bin/wkhtmltopdf.exe",
        "/usr/local/bin/wkhtmltopdf",
        "/usr/bin/wkhtmltopdf",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return pdfkit.configuration(wkhtmltopdf=path)
    return None


def generate_pdf(template_path, context, path=True, title=None, html=True):
    """
    Render HTML to a PDF response.

    The rendered body is XSS-checked before it reaches pdfkit. wkhtmltopdf
    executes scripts in the document, and every call site here passes
    `enable-local-file-access` (see template_pdf's pdf_options, where it is
    needed to load local CSS and images). pdfkit 1.0.0 has a known,
    currently-unfixed advisory for exactly that combination -- PYSEC-2026-2860:
    `from_string` allows script execution and local-file exfiltration -- so a
    template carrying an injected payload could read files off the server and
    post them out.

    horilla_automations/signals.py already did this check at its own call site.
    Four other callers (recruitment, attendance API, employee dashboard,
    onboarding) did not, so the guard belongs here, where all five route
    through, rather than repeated at each one.
    """
    title = "Document" if not title else title

    if html:
        html = template_path
    else:
        html = render_to_string(template_path, context)

    if has_xss(html):
        logger.error(
            "generate_pdf: rendered body failed the XSS check; refusing to "
            "hand it to wkhtmltopdf (title=%s).",
            title,
        )
        return HttpResponse(
            _("This document could not be generated safely."), status=400
        )

    response = template_pdf(template=html, html=True, filename=title)

    return response


def get_session_company(request):
    """
    Resolve the session-selected company to a `Company` instance.

    Returns `None` when "All Companies" is selected (or no company has
    been selected yet) - the shared meaning of "no specific company" used
    across the per-company settings pages (Default Expire Days, Default
    Records Per Page, Enable Check In/Check Out, IP Restriction, ...).
    """
    selected_company = request.session.get("selected_company") if request else None
    if not selected_company or selected_company == "all":
        return None
    return Company.objects.filter(id=selected_company).first()


def get_pagination(default=20):
    """
    Resolve the records-per-page count to use: the current user's
    DynamicPagination preference for the currently selected company,
    falling back to their "All Companies" preference, then the
    caller-supplied `default`.
    """
    from horilla.horilla_middlewares import _thread_locals

    request = getattr(_thread_locals, "request", None)
    user = request.user

    company = get_session_company(request)

    setting = DynamicPagination.objects.filter(user_id=user, company_id=company).first()
    if not setting and company is not None:
        setting = DynamicPagination.objects.filter(
            user_id=user, company_id=None
        ).first()
    if setting:
        return setting.pagination

    return default


def paginator_qry(queryset, page_number):
    """
    Common paginator method
    """
    paginator = Paginator(queryset, get_pagination())
    queryset = paginator.get_page(page_number)
    return queryset


def is_holiday(date, employee=None):
    """
    Check if the given date is a holiday.
    Args:
        date (datetime.date): The date to check.
        employee: Optional Employee instance. When provided, only non-specific holidays
                  or specific holidays that include this employee are matched.
    Returns:
        Holidays or bool: The Holidays object if the date is a holiday, otherwise False.
    """
    holidays = Holidays.objects.filter(
        Q(start_date__lte=date, end_date__gte=date)
        | Q(recurring=True, start_date__month=date.month, start_date__day=date.day)
    )
    if employee is not None:
        holidays = holidays.filter(Q(is_specific=False) | Q(employees=employee))
    holiday = holidays.first()
    return holiday if holiday else False


def is_company_leave(input_date):
    """
    Check if the given date is a company leave.
    Args:
        input_date (datetime.date): The date to check.
    Returns:
        bool: True if the date is a company leave, otherwise False.
    """
    return input_date in get_company_leave_dates(input_date.year)


def get_date_range(start_date, end_date):
    """
    Returns a list of all dates within a given date range.

    Args:
        start_date (date): The start date of the range.
        end_date (date): The end date of the range.

    Returns:
        list: A list of date objects representing all dates within the range.

    Example:
        start_date = date(2023, 1, 1)
        end_date = date(2023, 1, 10)
        date_range = get_date_range(start_date, end_date)

    """
    date_list = []
    delta = end_date - start_date

    for i in range(delta.days + 1):
        current_date = start_date + timedelta(days=i)
        date_list.append(current_date)
    return date_list


def get_holiday_dates(range_start: date, range_end: date, employee=None) -> list:
    """
    :return: this functions returns a list of all holiday dates.
    """
    # A holiday counts when any of its days falls in the range, i.e. when the two ranges overlap. That
    # is one pair of comparisons, not one OR clause per day of the range (365 for a year).
    if range_start <= range_end:
        query = Q(start_date__lte=range_end, end_date__gte=range_start)
    else:
        query = Q()
    holidays = Holidays.objects.filter(query)
    if employee is not None:
        holidays = holidays.filter(Q(is_specific=False) | Q(employees=employee))
    holiday_dates = set([])
    for holiday in holidays:
        holiday_dates = holiday_dates | (
            set(
                get_date_range(start_date=holiday.start_date, end_date=holiday.end_date)
            )
        )
    return list(set(holiday_dates))


def get_company_leave_dates(year):
    """
    :return: This function returns a list of all company leave dates
    """
    company_leaves = CompanyLeaves.objects.all()
    company_leave_dates = []
    for company_leave in company_leaves:
        based_on_week = company_leave.based_on_week
        based_on_week_day = company_leave.based_on_week_day
        for month in range(1, 13):
            if based_on_week is not None:
                month_calendar = calendar.Calendar(firstweekday=6).monthdayscalendar(
                    year, month
                )
                if int(based_on_week) >= len(month_calendar):
                    continue
                weeks = month_calendar[int(based_on_week)]
                weekdays_in_weeks = [day for day in weeks if day != 0]
                for day in weekdays_in_weeks:
                    leave_date = datetime.strptime(
                        f"{year}-{month:02}-{day:02}", "%Y-%m-%d"
                    ).date()
                    if (
                        leave_date.weekday() == int(based_on_week_day)
                        and leave_date not in company_leave_dates
                    ):
                        company_leave_dates.append(leave_date)
            else:
                for day in range(1, calendar.monthrange(year, month)[1] + 1):
                    leave_date = date(year, month, day)
                    if (
                        leave_date.weekday() == int(based_on_week_day)
                        and leave_date not in company_leave_dates
                    ):
                        company_leave_dates.append(leave_date)
    return company_leave_dates


def joining_date(employee):
    """The day the employee joined, or None when it is not recorded; nothing before it counts."""
    try:
        return employee.employee_work_info.date_joining
    except (ObjectDoesNotExist, AttributeError):
        return None


def get_working_days(start_date, end_date, employee=None):
    """
    This method is used to calculate the total working days, total leave, worked days on that period

    Args:
        start_date (_type_): the start date from the data needed
        end_date (_type_): the end date till the date needed
        employee: Optional Employee instance; the days then follow the roster.
    """

    # One employee's payslip asks this for the same period several times; the answer is kept on
    # the employee instance, so it lives only as long as the run that holds that instance.
    cache = (
        employee.__dict__.setdefault("_working_days_cache", {})
        if employee is not None
        else None
    )
    if cache is not None and (start_date, end_date) in cache:
        found = cache[(start_date, end_date)]
        return {
            key: list(value) if isinstance(value, list) else value
            for key, value in found.items()
        }

    if employee is not None:
        roster = resolve_days([employee], start_date, end_date)
        resolved = (
            roster.days(employee, start_date, end_date)
            if start_date <= end_date
            else []
        )
        # Days before the employee joined are neither worked nor closed: they are not theirs at all.
        joined = joining_date(employee)
        if joined:
            resolved = [day for day in resolved if day.day >= joined]
        working_days = [day.day for day in resolved if day.is_working]
        result = {
            "total_working_days": len(working_days),
            "working_days_on": working_days,
            "company_leave_dates": [day.day for day in resolved if not day.is_working],
        }
        cache[(start_date, end_date)] = {
            key: list(value) if isinstance(value, list) else value
            for key, value in result.items()
        }
        return result

    holiday_dates = get_holiday_dates(start_date, end_date, employee)

    # appending company/holiday leaves
    # Note: Duplicate entry may exist
    company_leave_dates = (
        list(
            set(
                [
                    day
                    for year in {start_date.year, end_date.year}
                    for day in get_company_leave_dates(year)
                ]
            )
        )
        + holiday_dates
    )

    date_range = get_date_range(start_date, end_date)

    # making unique list of company/holiday leave dates then filtering
    # the leave dates only between the start and end date
    company_leave_dates = [
        date
        for date in list(set(company_leave_dates))
        if start_date <= date <= end_date
    ]

    working_days_between_ranges = list(set(date_range) - set(company_leave_dates))
    total_working_days = len(working_days_between_ranges)

    result = {
        # Total working days on that period
        "total_working_days": total_working_days,
        # All the working dates between the start and end date
        "working_days_on": working_days_between_ranges,
        # All the company/holiday leave dates between the range
        "company_leave_dates": company_leave_dates,
    }
    if cache is not None:
        cache[(start_date, end_date)] = {
            key: list(value) if isinstance(value, list) else value
            for key, value in result.items()
        }
    return result


def get_next_month_same_date(date_obj):
    date_copy = date_obj
    month = date_obj.month + 1
    year = date_obj.year
    if month > 12:
        month = 1
        year = year + 1
    day = date_copy.day
    total_days_in_month = calendar.monthrange(year, month)[1]
    day = min(day, total_days_in_month)
    return date(day=day, month=month, year=year)


def get_nth_month_same_date(start_date, months):
    """
    Date `months` months after `start_date`, keeping the start day where the
    month has it and clamping to the month's last day where it does not.
    """
    month_index = start_date.month - 1 + months
    year = start_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start_date.day, calendar.monthrange(year, month)[1])
    return date(day=day, month=month, year=year)


def get_subordinates(request):
    """
    This method is used to filter out subordinates queryset element.
    """
    user = request.user.employee_get
    subordinates = Employee.objects.filter(
        employee_work_info__reporting_manager_id=user
    )
    return subordinates


def format_date(date_str):
    # List of possible date formats to try

    for format_name, format_string in settings.HORILLA_DATE_FORMATS.items():
        try:
            return datetime.strptime(date_str, format_string).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"Invalid date format: {date_str}")


def eval_validate(value):
    """
    Method to validate the dynamic value.

    Parameters:
        value (str): Text to evaluate, such as "[1, 2]".

    Returns:
        The Python literal the text represents.

    Raises:
        ValueError: If the text is not a valid literal.
    """
    try:
        return ast.literal_eval(value)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError) as error:
        raise ValueError("Invalid literal value in request.") from error


def parse_id_list(value):
    """
    Turn whatever a client sent as "the selected ids" into a clean list of ints.

    Accepts a JSON or Python list as text ('[1, 2]'), a comma separated string
    ('1,2'), or an actual list/tuple/set. Anything that is missing, malformed or
    not a list gives ``[]`` instead of raising, and items that are not whole
    numbers (or too big for a database id) are dropped, so a view can just check ``if not ids``.
    """
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, (list, tuple, set)):
        items = list(value)
    elif isinstance(value, int):
        items = [value]
    elif isinstance(value, (str, bytes)):
        text = value.decode() if isinstance(value, bytes) else value
        text = text.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except ValueError:
            try:
                parsed = ast.literal_eval(text)
            except (ValueError, SyntaxError):
                parsed = text.strip("[]()").split(",")
        if isinstance(parsed, (list, tuple, set)):
            items = list(parsed)
        elif isinstance(parsed, int) and not isinstance(parsed, bool):
            items = [parsed]
        else:
            return []
    else:
        return []
    ids = []
    for item in items:
        if isinstance(item, bool):
            continue
        try:
            number = int(str(item).strip())
        except (TypeError, ValueError):
            continue
        # Larger than a 64 bit column can hold: no row can match, and the
        # database driver would raise OverflowError instead of returning none.
        if not -(2**63) <= number < 2**63:
            continue
        if number not in ids:
            ids.append(number)
    return ids


def parse_sequence_map(value):
    """
    Turn a posted drag-and-drop order into ``{id: position}`` with int keys and
    values, e.g. '{"3": 1, "5": 2}' -> {3: 1, 5: 2}.

    Anything missing, malformed or not an object gives ``{}``, and entries whose
    id or position is not a whole number (or is too big for a database column)
    are dropped, so a view can just check ``if not sequence``.
    """
    if isinstance(value, (str, bytes)):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    if not isinstance(value, dict):
        return {}
    result = {}
    limit = 2**63
    for key, position in value.items():
        if isinstance(key, bool) or isinstance(position, bool):
            continue
        try:
            key_int = int(str(key).strip())
            position_int = int(str(position).strip())
        except (TypeError, ValueError):
            continue
        if -limit <= key_int < limit and -limit <= position_int < limit:
            result[key_int] = position_int
    return result


def check_chart_permission(request, charts):
    """
    Check which dashboard charts the user has permission to view.
    Args:
        request: Django request object
        charts: list of (chart_name, ...) tuples
    """
    from base.templatetags.basefilters import is_reportingmanager

    if apps.is_installed("recruitment"):
        from recruitment.templatetags.recruitmentfilters import is_stagemanager
    else:
        is_stagemanager = lambda u: False  # fallback if recruitment not installed

    def has_chart_access(chart_name):
        config = CHART_CONFIG.get(chart_name)
        if not config:
            return False

        # app must be installed
        if not apps.is_installed(config["app"]):
            return False

        # check permission
        perm = config.get("perm")
        if perm and request.user.has_perm(perm):
            return True

        # reporting manager check
        if config.get("need_reporting_manager") and is_reportingmanager(request.user):
            return True

        # stage manager check
        if config.get("need_stage_manager") and is_stagemanager(request.user):
            return True

        # allow unrestricted charts
        return not perm

    return [chart for chart in charts if has_chart_access(chart[0])]


def template_pdf(template, context={}, html=False, filename="payslip.pdf"):
    """
    Generate a PDF file from an HTML template and context data.

    Args:
        template_path (str): The path to the HTML template.
        context (dict): The context data to render the template.
        html (bool): If True, return raw HTML instead of a PDF.

    Returns:
        HttpResponse: A response with the generated PDF file or raw HTML.
    """
    try:
        bootstrap_css = '<link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.0/dist/css/bootstrap.min.css" rel="stylesheet">'
        html_content = f"{bootstrap_css}\n{template}"

        pdf_options = {
            "page-size": "A4",
            "margin-top": "10mm",
            "margin-bottom": "10mm",
            "margin-left": "10mm",
            "margin-right": "10mm",
            "encoding": "UTF-8",
            "enable-local-file-access": None,
            "dpi": 300,
            "zoom": 1.3,
            "footer-center": "[page]/[topage]",
        }

        pdf = pdfkit.from_string(
            html_content,
            False,
            options=pdf_options,
            configuration=pdfkit_configuration(),
        )

        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f"inline; filename={filename}"
        return response
    except Exception as e:
        return HttpResponse(f"Error generating PDF: {str(e)}", status=500)


def generate_otp():
    """
    Function to generate a random 6-digit OTP (One-Time Password).
    Returns:
        str: A 6-digit random OTP as a string.
    """
    return str(random.randint(100000, 999999))


class FriendlyTagText(str):
    """Marks a filter-tag label/value that is already display-ready, so the
    `tag_label`/`tag_value` template filters don't re-derive it from the raw
    query key (which would expose lookups like `gte`/`lte`)."""


# Query values that mean something specific to attendance and read better as
# the label users see elsewhere in the UI than as the raw choice key.
_ATTENDANCE_CONDITION_LABELS = {
    "late_come": "Late Arrival",
    "early_out": "Early Departure",
    "on_time": "On Time",
}
_RANGE_SUFFIXES = {"__gte": "From", "__lte": "To"}


def _friendly_date(value):
    try:
        return date.fromisoformat(str(value)).strftime("%d %b %Y")
    except (TypeError, ValueError):
        return str(value)


def humanize_filter_tags(data_dict, filter_class=None):
    """
    Display-only pass over the filter-tag dict built for the active-filter
    tags. The query string and FilterSet are untouched -- this only changes
    what is shown:

    * a `<field>__gte` / `<field>__lte` pair becomes ONE tag carrying a
      readable date or date range, stored under the `__gte` key (the `__lte`
      key is reported in `extras` so removing the tag clears both);
    * `type` / `attendance_status` choices show "Late Arrival" /
      "Early Departure" / "On Time" under an "Attendance" label;
    * any other tag whose filter in `filter_class` has its own label and
      choices reads as the filter form does ("OT Approved?: Yes"), not as
      the query key ("Attendance overtime approve: True").

    Returns (data_dict, labels, extras): `labels` maps tag key -> label,
    `extras` maps tag key -> the extra key(s) its clear (x) must also clear.
    """
    labels, extras = {}, {}

    for key in list(data_dict):
        if not key.endswith("__gte"):
            continue
        base = key[: -len("__gte")]
        lte_key = f"{base}__lte"
        start = data_dict[key][0] if data_dict.get(key) else None
        end = data_dict[lte_key][0] if data_dict.get(lte_key) else None
        if not _is_date_like(start) or (end and not _is_date_like(end)):
            continue
        if start and end and start != end:
            text = f"{_friendly_date(start)} – {_friendly_date(end)}"
        elif start and end:
            text = _friendly_date(start)
        elif start:
            text = _("From %(d)s") % {"d": _friendly_date(start)}
        else:
            continue
        data_dict[key] = [FriendlyTagText(text)]
        labels[key] = FriendlyTagText(_range_base_label(base))
        if lte_key in data_dict:
            data_dict.pop(lte_key)
            extras[key] = lte_key

    for key in list(data_dict):
        if key.endswith("__lte") and _is_date_like(data_dict[key][0]):
            # lone "until" date (no matching __gte left in the dict)
            base = key[: -len("__lte")]
            data_dict[key] = [
                FriendlyTagText(
                    _("Until %(d)s") % {"d": _friendly_date(data_dict[key][0])}
                )
            ]
            labels[key] = FriendlyTagText(_range_base_label(base))

    for key in ("type", "attendance_status"):
        values = data_dict.get(key)
        if values and all(v in _ATTENDANCE_CONDITION_LABELS for v in values):
            data_dict[key] = [
                FriendlyTagText(_(_ATTENDANCE_CONDITION_LABELS[v])) for v in values
            ]
            labels[key] = FriendlyTagText(_("Attendance"))

    _word_tags_as_filters(data_dict, labels, filter_class)
    return data_dict, labels, extras


def _word_tags_as_filters(data_dict, labels, filter_class):
    """
    Give each tag not worded above its filter's own label, and its choice's
    name in place of the raw value, as the filter form shows them.
    """
    filters = getattr(filter_class, "base_filters", None) or {}
    model = getattr(getattr(filter_class, "_meta", None), "model", None)
    for key, values in data_dict.items():
        filter_ = filters.get(key)
        if filter_ is None or key in labels:
            continue
        label = _filter_own_label(filter_, model)
        if label:
            labels[key] = FriendlyTagText(force_str(label))
        choices = {
            str(value): name
            for value, name in filter_.extra.get("choices") or ()
            if value not in ("", None)
        }
        if choices and isinstance(values, list):
            data_dict[key] = [
                (
                    FriendlyTagText(force_str(choices[value]))
                    if isinstance(value, str) and value in choices
                    else value
                )
                for value in values
            ]


def _filter_own_label(filter_, model):
    """
    The label the filter was given, or None when it is only django-filter's
    stand-in made from the lookup path ("Employee work info department"),
    which reads worse than the generic tag label.
    """
    from django_filters.utils import label_for_filter

    label = filter_.label
    if not label or model is None or not filter_.field_name:
        return label
    try:
        made_up = label_for_filter(
            model, filter_.field_name, filter_.lookup_expr, filter_.exclude
        )
    except Exception:  # a lookup django-filter can't name: keep the label
        return label
    return None if force_str(label) == force_str(made_up) else label


def _is_date_like(value):
    try:
        date.fromisoformat(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _range_base_label(base):
    name = base.split("__")[-1]
    return name.replace("_", " ").capitalize()


WEEKDAY_NAMES = [name for name, _label in DAY]
NIGHT_SHIFT_CUTOFF = time(12, 0)


@dataclass(frozen=True)
class ResolvedDay:
    """
    The outcome of resolving one employee on one date.

    Attributes:
        day: the date resolved.
        kind: "working", "week_off", "holiday" or "company_leave".
        source: "manual", "request", "rotation", "holiday", "company_leave" or "default".
        shift: the EmployeeShift in force, or None.
        start: shift start time, or None.
        end: shift end time, or None.
        min_hours: minimum working hours as "HH:MM".
        is_night: True when the start time is later than the end time.
        holiday_name: name of the holiday on this date, if any.
        unscheduled: True when a rotation works a weekday its shift has no schedule for.
    """

    day: date
    kind: str
    source: str
    shift: object = None
    start: time = None
    end: time = None
    min_hours: str = "00:00"
    is_night: bool = False
    holiday_name: str = ""
    unscheduled: bool = False

    @property
    def is_working(self):
        return self.kind == "working"


def _employee_ids(employees):
    """
    Normalise employees to a list of ids.

    Parameters:
        employees: a queryset, or an iterable of Employee instances or ids.

    Returns:
        list of employee ids.
    """
    if hasattr(employees, "values_list"):
        return list(employees.values_list("pk", flat=True))
    return [getattr(employee, "pk", employee) for employee in employees]


def _is_night(start, end):
    return bool(start and end and start > end)


def _holiday_occurrences(holiday, start, end):
    """
    The dates of a holiday that fall inside a range.

    Parameters:
        holiday: a Holidays instance.
        start: first date of the range.
        end: last date of the range.

    Returns:
        list of dates. A recurring holiday is matched by month and day in every year.
    """
    first = holiday.start_date
    last = holiday.end_date or first
    if not holiday.recurring:
        begin = max(first, start)
        finish = min(last, end)
        return [begin + timedelta(days=i) for i in range((finish - begin).days + 1)]
    span = min((last - first).days, 365)
    found = []
    for year in range(start.year - 1, end.year + 1):
        try:
            anchor = date(year, first.month, first.day)
        except ValueError:
            anchor = date(year, 2, 28)
        for offset in range(span + 1):
            current = anchor + timedelta(days=offset)
            if start <= current <= end:
                found.append(current)
    return found


class ResolvedRoster:
    """
    Roster resolution for a set of employees over a date range, loaded once.

    Parameters:
        employee_ids: ids of the employees to resolve.
        start: first date of the range.
        end: last date of the range.
        include_drafts: when True, unpublished roster rows count too.
    """

    def __init__(self, employee_ids, start, end, include_drafts=False):
        self.start = start
        self.end = end
        self._employee_ids = set(employee_ids)
        self._cache = {}
        self._default_off_cache = {}
        self._rotation_cache = {}
        self._load_rows(include_drafts)
        self._load_default_shifts()
        self._load_rotations()
        self._load_schedules()
        self._load_holidays()
        self._load_company_leaves()

    def _load_rows(self, include_drafts):
        rows = Roster.objects.filter(
            employee_id__in=self._employee_ids,
            date__range=(self.start, self.end),
        ).select_related("shift")
        if not include_drafts:
            rows = rows.filter(is_published=True)
        self._rows = {}
        self._rows_by_employee = {}
        for row in rows:
            self._rows[(row.employee_id, row.date)] = row
            self._rows_by_employee.setdefault(row.employee_id, []).append(row)

    def _load_default_shifts(self):
        self._default_shift_ids = dict(
            EmployeeWorkInformation.objects.filter(
                employee_id__in=self._employee_ids
            ).values_list("employee_id", "shift_id")
        )

    def _load_rotations(self):
        assigns = (
            RotatingShiftAssign.objects.entire()
            .filter(employee_id__in=self._employee_ids)
            .filter(Q(is_active=True) | Q(valid_to__isnull=False))
            .exclude(valid_to__lt=self.start)
            .exclude(valid_from__gt=self.end)
            .select_related("rotating_shift_id")
            .order_by("start_date", "pk")
        )
        self._rotations = {}
        for assign in assigns:
            self._rotations.setdefault(assign.employee_id_id, []).append(assign)

    def _load_schedules(self):
        shift_ids = {row.shift_id for row in self._rows.values() if row.shift_id}
        shift_ids |= {
            shift_id for shift_id in self._default_shift_ids.values() if shift_id
        }
        for assigns in self._rotations.values():
            for assign in assigns:
                shift_ids |= set(cycle_ids(assign.rotating_shift_id))
        self._shifts = {
            shift.pk: shift for shift in EmployeeShift.objects.filter(pk__in=shift_ids)
        }
        schedules = EmployeeShiftSchedule.objects.filter(
            shift_id__in=shift_ids
        ).select_related("day")
        self._schedules = {
            (schedule.shift_id_id, WEEKDAY_NAMES.index(schedule.day.day)): schedule
            for schedule in schedules
        }
        self._scheduled_weekdays = {}
        for shift_id, weekday in self._schedules:
            self._scheduled_weekdays.setdefault(shift_id, set()).add(weekday)

    def _load_holidays(self):
        holidays = Holidays.objects.filter(
            Q(recurring=True)
            | (
                Q(start_date__lte=self.end)
                & (
                    Q(end_date__gte=self.start)
                    | Q(end_date__isnull=True, start_date__gte=self.start)
                )
            )
        )
        self._holiday_days = {}
        self._global_holiday_dates = set()
        specific_days = {}
        specific_ids = []
        for holiday in holidays:
            if holiday.is_specific:
                specific_ids.append(holiday.pk)
            for day in _holiday_occurrences(holiday, self.start, self.end):
                self._holiday_days.setdefault(day, []).append(
                    (holiday.pk, holiday.name, holiday.is_specific)
                )
                if holiday.is_specific:
                    specific_days.setdefault(holiday.pk, set()).add(day)
                else:
                    self._global_holiday_dates.add(day)
        self._specific_pairs = set()
        self._employee_specific_days = {}
        if specific_ids:
            self._specific_pairs = set(
                Holidays.employees.through.objects.filter(
                    holidays_id__in=specific_ids,
                    employee_id__in=self._employee_ids,
                ).values_list("holidays_id", "employee_id")
            )
            for holiday_id, employee_id in self._specific_pairs:
                self._employee_specific_days.setdefault(employee_id, set()).update(
                    specific_days.get(holiday_id, ())
                )

    def _load_company_leaves(self):
        self._company_leave_dates = {
            leave_date
            for year in range(self.start.year, self.end.year + 1)
            for leave_date in get_company_leave_dates(year)
            if self.start <= leave_date <= self.end
        }

    def _holiday_name(self, employee_id, day):
        for holiday_id, name, specific in self._holiday_days.get(day, ()):
            if not specific or (holiday_id, employee_id) in self._specific_pairs:
                return name
        return ""

    def _row_day(self, row, day, holiday_name):
        if row.is_off:
            return ResolvedDay(
                day=day, kind="week_off", source=row.source, holiday_name=holiday_name
            )
        schedule = self._schedules.get((row.shift_id, day.weekday()))
        start = row.start_time or (schedule.start_time if schedule else None)
        end = row.end_time or (schedule.end_time if schedule else None)
        min_hours = row.minimum_working_hour or (
            schedule.minimum_working_hour if schedule else "00:00"
        )
        return ResolvedDay(
            day=day,
            kind="working",
            source=row.source,
            shift=row.shift,
            start=start,
            end=end,
            min_hours=min_hours,
            is_night=_is_night(start, end),
            holiday_name=holiday_name,
        )

    def _rotation_for(self, employee_id):
        """
        The days a person's rotations cover over the loaded range, loaded once.

        Parameters:
            employee_id: id of an employee loaded in this roster.

        Returns:
            dict of date to shift id, or OFF for a week-off. A later rotation takes over
            from an earlier one where they overlap.
        """
        return self._rotation_cached(employee_id)[0]

    def _rotation_owned_for(self, employee_id):
        """
        The dates where a person's rotation sets its own rest days, so the company's
        weekly off days do not apply.

        Parameters:
            employee_id: id of an employee loaded in this roster.

        Returns:
            set of dates.
        """
        return self._rotation_cached(employee_id)[1]

    def _rotation_cached(self, employee_id):
        if employee_id not in self._rotation_cache:
            days, owned = {}, set()
            for assign in self._rotations.get(employee_id, ()):
                found = rotation_days(
                    assign, self.start, self.end, self._scheduled_weekdays
                )
                days.update(found)
                owned = (
                    (owned | set(found))
                    if owns_weekoffs(assign)
                    else owned - set(found)
                )
            self._rotation_cache[employee_id] = (days, owned)
        return self._rotation_cache[employee_id]

    def _rotation_schedule(self, shift_id, weekday):
        """
        The schedule a rotation shift runs on a weekday.

        Parameters:
            shift_id: id of the shift.
            weekday: weekday number, Monday is 0.

        Returns:
            the shift's schedule for that weekday; when it has none, the schedule of its
            first scheduled weekday so the day still has times. None when it has no
            schedule at all.
        """
        schedule = self._schedules.get((shift_id, weekday))
        if schedule is None and self._scheduled_weekdays.get(shift_id):
            schedule = self._schedules[
                (shift_id, min(self._scheduled_weekdays[shift_id]))
            ]
        return schedule

    def _rotation_day(self, day, value):
        if value == OFF:
            return ResolvedDay(day=day, kind="week_off", source="rotation")
        schedule = self._rotation_schedule(value, day.weekday())
        start = schedule.start_time if schedule else None
        end = schedule.end_time if schedule else None
        return ResolvedDay(
            day=day,
            kind="working",
            source="rotation",
            shift=self._shifts.get(value),
            start=start,
            end=end,
            min_hours=schedule.minimum_working_hour if schedule else "00:00",
            is_night=_is_night(start, end),
            unscheduled=(value, day.weekday()) not in self._schedules,
        )

    def _default_day(self, employee_id, day):
        shift_id = self._default_shift_ids.get(employee_id)
        if not shift_id:
            return ResolvedDay(day=day, kind="working", source="default")
        shift = self._shifts.get(shift_id)
        schedule = self._schedules.get((shift_id, day.weekday()))
        if schedule is None:
            return ResolvedDay(day=day, kind="week_off", source="default", shift=shift)
        return ResolvedDay(
            day=day,
            kind="working",
            source="default",
            shift=shift,
            start=schedule.start_time,
            end=schedule.end_time,
            min_hours=schedule.minimum_working_hour,
            is_night=_is_night(schedule.start_time, schedule.end_time),
        )

    def _resolve(self, employee_id, day):
        row = self._rows.get((employee_id, day))
        usable_row = row is not None and (row.is_off or row.shift_id)
        holiday_name = self._holiday_name(employee_id, day)
        if usable_row and row.source == "manual":
            return self._row_day(row, day, holiday_name)
        if holiday_name:
            return ResolvedDay(
                day=day, kind="holiday", source="holiday", holiday_name=holiday_name
            )
        if day in self._company_leave_dates and (
            usable_row or day not in self._rotation_owned_for(employee_id)
        ):
            return ResolvedDay(day=day, kind="company_leave", source="company_leave")
        if usable_row:
            return self._row_day(row, day, "")
        rotated = self._rotation_for(employee_id).get(day)
        if rotated is not None:
            return self._rotation_day(day, rotated)
        return self._default_day(employee_id, day)

    def day(self, employee, day):
        """
        Resolve one employee on one date.

        Parameters:
            employee: an Employee instance or id loaded in this roster.
            day: a date inside the loaded range.

        Returns:
            ResolvedDay
        """
        employee_id = getattr(employee, "pk", employee)
        if not self.start <= day <= self.end:
            raise ValueError("Date is outside the loaded range")
        if employee_id not in self._employee_ids:
            raise ValueError("Employee was not loaded")
        key = (employee_id, day)
        if key not in self._cache:
            self._cache[key] = self._resolve(employee_id, day)
        return self._cache[key]

    def row(self, employee, day):
        """
        The roster row loaded for one employee on one date.

        Parameters:
            employee: an Employee instance or id loaded in this roster.
            day: a date inside the loaded range.

        Returns:
            Roster instance, or None when the employee has no row that day.
        """
        return self._rows.get((getattr(employee, "pk", employee), day))

    def days(self, employee, start, end):
        """
        Resolve one employee over a range of dates.

        Parameters:
            employee: an Employee instance or id loaded in this roster.
            start: first date.
            end: last date.

        Returns:
            list of ResolvedDay, one per date.
        """
        return [
            self.day(employee, start + timedelta(days=offset))
            for offset in range((end - start).days + 1)
        ]

    def off_dates(self, employee, start, end):
        """
        The non-working dates of one employee in a range.

        Parameters:
            employee: an Employee instance or id loaded in this roster.
            start: first date.
            end: last date.

        Returns:
            dict of date to kind ("week_off", "holiday" or "company_leave").
        """
        return {
            resolved.day: resolved.kind
            for resolved in self.days(employee, start, end)
            if not resolved.is_working
        }

    def _default_off_dates(self, shift_id):
        """
        The dates of the range on which a default shift has no schedule.

        Parameters:
            shift_id: id of the default shift, or None.

        Returns:
            frozenset of dates; empty when there is no default shift.
        """
        if not shift_id:
            return frozenset()
        if shift_id not in self._default_off_cache:
            scheduled = {
                weekday
                for (scheduled_id, weekday) in self._schedules
                if scheduled_id == shift_id
            }
            days = (
                self.start + timedelta(days=offset)
                for offset in range((self.end - self.start).days + 1)
            )
            self._default_off_cache[shift_id] = frozenset(
                day for day in days if day.weekday() not in scheduled
            )
        return self._default_off_cache[shift_id]

    def off_sets(self, employee):
        """
        The holiday dates and week-off dates of one employee over the loaded range.

        Gives the same dates as resolving every day, without building a result per day.

        Parameters:
            employee: an Employee instance or id loaded in this roster.

        Returns:
            tuple of (holidays, week_offs), each a set of dates. A manual roster row on a
            holiday takes that date out of the holidays.
        """
        employee_id = getattr(employee, "pk", employee)
        if employee_id not in self._employee_ids:
            raise ValueError("Employee was not loaded")
        manual_working, manual_off, other_working, other_off = (
            set(),
            set(),
            set(),
            set(),
        )
        for row in self._rows_by_employee.get(employee_id, ()):
            if not (row.is_off or row.shift_id):
                continue
            if row.source == "manual":
                (manual_off if row.is_off else manual_working).add(row.date)
            else:
                (other_off if row.is_off else other_working).add(row.date)
        manual = manual_working | manual_off
        holidays = (
            self._global_holiday_dates
            | self._employee_specific_days.get(employee_id, set())
        ) - manual
        rotated = self._rotation_for(employee_id)
        owned = self._rotation_owned_for(employee_id) - other_working - other_off
        company = self._company_leave_dates - manual - holidays - owned
        stored = manual | holidays | company | other_working | other_off
        rotation_off = {day for day, value in rotated.items() if value == OFF} - stored
        taken = stored | set(rotated)
        default = (
            self._default_off_dates(self._default_shift_ids.get(employee_id)) - taken
        )
        week_offs = (
            manual_off
            | company
            | (other_off - manual - holidays - company)
            | rotation_off
            | default
        )
        return holidays, week_offs

    def shift_days(self, employee, start, end, only_changed=False):
        """
        The working dates of one employee in a range.

        Parameters:
            employee: an Employee instance or id loaded in this roster.
            start: first date.
            end: last date.
            only_changed: when True, leave out days that follow the default shift.

        Returns:
            dict of date to ResolvedDay.
        """
        return {
            resolved.day: resolved
            for resolved in self.days(employee, start, end)
            if resolved.is_working
            and not (only_changed and resolved.source == "default")
        }

    def shift_day_for_punch(self, employee, punch, yesterday_open=False):
        """
        The shift day a clock-in belongs to.

        A punch at or after noon belongs to its own date. An earlier punch belongs to the
        previous date only when that day is a working night shift and the punch is before
        its end time, or its attendance is still open.

        Parameters:
            employee: an Employee instance or id loaded in this roster.
            punch: the datetime of the punch. Yesterday must be inside the loaded range.
            yesterday_open: True when yesterday's attendance has no clock-out yet.

        Returns:
            tuple of the attendance date and its ResolvedDay.
        """
        today = punch.date()
        punch_time = punch.time()
        if punch_time >= NIGHT_SHIFT_CUTOFF:
            return today, self.day(employee, today)
        yesterday = today - timedelta(days=1)
        previous = self.day(employee, yesterday)
        if (
            previous.is_working
            and previous.is_night
            and (yesterday_open or (previous.end and punch_time < previous.end))
        ):
            return yesterday, previous
        return today, self.day(employee, today)


def resolve_days(employees, start, end, include_drafts=False):
    """
    Load the roster resolution for many employees over a date range, once.

    Parameters:
        employees: a queryset, or an iterable of Employee instances or ids.
        start: first date of the range.
        end: last date of the range.
        include_drafts: when True, unpublished roster rows count too.

    Returns:
        ResolvedRoster
    """
    return ResolvedRoster(_employee_ids(employees), start, end, include_drafts)


def off_employee_ids(employee_ids, day):
    """
    The employees whose roster does not have them working on a date.

    Parameters:
        employee_ids: ids of the employees.
        day: the date.

    Returns:
        set of ids resolved as a week off, a holiday or a company leave that day.
    """
    employee_ids = list(employee_ids)
    roster = resolve_days(employee_ids, day, day)
    return {pk for pk in employee_ids if not roster.day(pk, day).is_working}


def decided_request_locked(user, model, pk, perm):
    """True when the stored request ``pk`` is already approved or cancelled and
    ``user`` does not hold ``perm``.

    An approved request is a decision. Letting its owner edit the dates or the
    shift afterwards would turn one approval into a blank cheque, so only a
    holder of the change permission may reopen it.
    """
    if not pk or user.has_perm(perm):
        return False
    return (
        model.objects.filter(pk=pk).filter(Q(approved=True) | Q(canceled=True)).exists()
    )


def visible_announcements(user, queryset=None):
    """The announcements ``user`` is an audience of.

    A holder of ``base.view_announcement`` sees all of them. Everyone else sees
    the ones addressed to them, to their department or job position, and the
    ones addressed to nobody in particular (everyone), and not expired ones.
    One rule for the list, the detail, the dashboard widgets and the comments.
    """
    from base.models import Announcement

    if queryset is None:
        queryset = Announcement.objects.all()
    if user.has_perm("base.view_announcement"):
        return queryset
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return queryset.none()
    work_info = getattr(employee, "employee_work_info", None)
    audience = Q(employees=employee) | Q(filtered_employees=employee)
    department = getattr(work_info, "department_id", None)
    position = getattr(work_info, "job_position_id", None)
    if department:
        audience |= Q(department=department)
    if position:
        audience |= Q(job_position=position)
    broadcast = (
        Q(employees__isnull=True)
        & Q(department__isnull=True)
        & Q(job_position__isnull=True)
    )
    today = datetime.today().date()
    return (
        queryset.filter(audience | broadcast)
        .filter(Q(expire_date__gte=today) | Q(expire_date__isnull=True))
        .distinct()
    )
