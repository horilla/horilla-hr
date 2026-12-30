"""
horilla/cbv_methods.py
"""

import json
import types
import uuid
from datetime import timedelta
from io import BytesIO
from typing import Any
from urllib.parse import urlencode, urlsplit

from django import forms, template
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache as CACHE
from django.core.exceptions import FieldDoesNotExist
from django.core.paginator import Paginator
from django.db import models
from django.db.models.fields.related import (
    ForeignKey,
    ManyToManyRel,
    ManyToOneRel,
    OneToOneField,
    OneToOneRel,
)
from django.db.models.fields.related_descriptors import (
    ForwardManyToOneDescriptor,
    ReverseOneToOneDescriptor,
)
from django.http import HttpResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.template import loader
from django.template.defaultfilters import register
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.datastructures import MultiValueDictKeyError
from django.utils.functional import lazy
from django.utils.html import format_html
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext_lazy as _
from openpyxl import Workbook
from openpyxl.drawing.image import Image
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from horilla.company_scope import (
    holds_permission_on,
    work_in_company_of,
    work_where_held,
)
from horilla.config import logger
from horilla.error_text import error_text
from horilla.export_safety import safe_cell
from horilla.horilla_middlewares import _thread_locals
from horilla.methods import handle_no_permission
from horilla.week import (  # noqa: F401 (first_day_of_week, week_start re-exported)
    WEEKDAY_NAMES,
    first_day_of_week,
    week_start,
    weekday_position,
)
from horilla.write_rules import declare_write_rule, rule_passed
from horilla_views.templatetags.generic_template_filters import getattribute

FIELD_WIDGET_MAP = {
    models.CharField: forms.TextInput(attrs={"class": "oh-input w-100"}),
    models.ImageField: forms.FileInput(
        attrs={"type": "file", "class": "oh-input w-100"}
    ),
    models.FileField: forms.FileInput(
        attrs={"type": "file", "class": "oh-input w-100"}
    ),
    models.TextField: forms.Textarea(
        {
            "class": "oh-input w-100",
            "rows": 2,
            "cols": 40,
        }
    ),
    models.IntegerField: forms.NumberInput(attrs={"class": "oh-input w-100", "min": 0}),
    models.FloatField: forms.NumberInput(attrs={"class": "oh-input w-100", "min": 0}),
    models.DecimalField: forms.NumberInput(attrs={"class": "oh-input w-100", "min": 0}),
    models.EmailField: forms.EmailInput(attrs={"class": "oh-input w-100"}),
    models.DateField: forms.DateInput(
        attrs={"type": "date", "class": "oh-input w-100"}
    ),
    models.DateTimeField: forms.DateTimeInput(
        attrs={"type": "date", "class": "oh-input w-100"}
    ),
    models.TimeField: forms.TimeInput(
        attrs={"type": "time", "class": "oh-input w-100"}
    ),
    models.BooleanField: forms.Select({"class": "oh-select oh-select-2 w-100"}),
    models.ForeignKey: forms.Select({"class": "oh-select oh-select-2 w-100"}),
    models.ManyToManyField: forms.SelectMultiple(
        attrs={"class": "oh-select oh-select-2 select2-hidden-accessible"}
    ),
    models.OneToOneField: forms.Select({"class": "oh-select oh-select-2 w-100"}),
}

MODEL_FORM_FIELD_MAP = {
    models.CharField: forms.CharField,
    models.TextField: forms.CharField,  # Textarea can be specified as a widget
    models.IntegerField: forms.IntegerField,
    models.FloatField: forms.FloatField,
    models.DecimalField: forms.DecimalField,
    models.ImageField: forms.FileField,
    models.FileField: forms.FileField,
    models.EmailField: forms.EmailField,
    models.DateField: forms.DateField,
    models.DateTimeField: forms.DateTimeField,
    models.TimeField: forms.TimeField,
    models.BooleanField: forms.BooleanField,
    models.ForeignKey: forms.ModelChoiceField,
    models.ManyToManyField: forms.ModelMultipleChoiceField,
    models.OneToOneField: forms.ModelChoiceField,
}


BOOLEAN_CHOICES = (
    ("", "----------"),
    (True, "Yes"),
    (False, "No"),
)


def decorator_with_arguments(decorator):
    """
    Decorator that allows decorators to accept arguments and keyword arguments.

    Args:
        decorator (function): The decorator function to be wrapped.

    Returns:
        function: The wrapper function.

    """

    def wrapper(*args, **kwargs):
        """
        Wrapper function that captures the arguments and keyword arguments.

        Args:
            *args: Variable length argument list.
            **kwargs: Arbitrary keyword arguments.

        Returns:
            function: The inner wrapper function.

        """

        def inner_wrapper(func):
            """
            Inner wrapper function that applies the decorator to the function.

            Args:
                func (function): The function to be decorated.

            Returns:
                function: The decorated function.

            """
            return decorator(
                rule_passed(func, decorator, args, kwargs), *args, **kwargs
            )

        return inner_wrapper

    return wrapper


def unauthenticated_response(request):
    """
    Full page refresh for HTMX requests, otherwise redirect to the login page.
    """
    if request.headers.get("HX-Request"):
        return HttpResponse(status=204, headers={"HX-Refresh": "true"})
    login_url = reverse("login")
    params = urlencode(request.GET)
    url = f"{login_url}?next={request.path}"
    if params:
        url += f"&{params}"
    return redirect(url)


def login_required(view_func):
    """
    Decorator to check authenticity of users
    """

    def wrapped_view(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        if not request.user.is_authenticated:
            return unauthenticated_response(request)
        path = request.path
        res = path.split("/", 2)[1].capitalize().replace("-", " ").upper()
        if res == "PMS":
            res = "Performance"
        request.session["title"] = res
        if path == "" or path == "/":
            request.session["title"] = "Dashboard".upper()
        try:
            func = view_func(self, request, *args, **kwargs)
        except KeyError:
            raise
        except Exception as e:
            logger.exception(e)
            if not settings.DEBUG:
                messages.error(request, error_text(e))
                return render(request, "went_wrong.html", status=404)
            raise e
        return func

    return wrapped_view


class EmployeeScopeMixin:
    """
    Refuse a write that names an employee the caller may not act on.

    The employee dropdown on these forms is narrowed to the caller's reports
    only when the form is *rendered*, so a submitted ``employee_id`` was never
    checked. This checks it on the server, before the form is bound: the caller
    holds ``scope_perm`` (or, on an update route, ``scope_change_perm``), or
    every submitted employee is one of their reports (or themselves, with
    ``scope_include_self``). On an update route it also checks the employee the
    existing record belongs to. Put it first in the bases, before
    ``HorillaFormView``.
    """

    scope_perm = None
    scope_change_perm = None
    scope_fields = ("employee_id",)
    scope_include_self = False
    scope_instance_field = "employee_id"

    def get_scope_perm(self):
        if self.kwargs.get("pk"):
            if self.scope_change_perm:
                return self.scope_change_perm
            return (self.scope_perm or "").replace(".add_", ".change_")
        return self.scope_perm

    def get_scoped_employee_ids(self, request):
        ids = []
        if request.method == "POST":
            for field in self.scope_fields:
                ids += [value for value in request.POST.getlist(field) if value]
        return ids + (self.get_record_employee_ids() or [])

    def get_record_employee_ids(self):
        """The employees the existing record belongs to; None without a record."""
        pk = self.kwargs.get("pk")
        model = getattr(self, "model", None)
        if not (pk and model is not None and self.scope_instance_field):
            return None
        instance = model.objects.filter(pk=pk).first()
        if instance is None:
            return None
        owner = getattr(instance, self.scope_instance_field, None)
        if owner is None:
            return []
        if hasattr(owner, "all"):
            return [employee.pk for employee in owner.all()]
        return [owner.pk]

    def dispatch(self, request, *args, **kwargs):
        from base.methods import employees_in_scope

        ids = self.get_scoped_employee_ids(request)
        perm = self.get_scope_perm()
        if (
            ids
            and perm
            and not employees_in_scope(request, ids, perm, self.scope_include_self)
        ):
            return handle_no_permission(request)
        # A record that names nobody is nobody's report: the caller cannot be
        # checked against it, whomever the request names.
        if (
            perm
            and request.method == "POST"
            and self.get_record_employee_ids() == []
            and not request.user.has_perm(perm)
        ):
            return handle_no_permission(request)
        if perm:
            declare_write_rule(request, "EmployeeScopeMixin", (perm,))
        return super().dispatch(request, *args, **kwargs)


class RecordAccessMixin:
    """Refuse a by-id route when the caller may not act on that record.

    ``record_rule(user, obj)`` decides; the record is the ``record_model`` row
    named by ``kwargs[record_kwarg]``. Put it first in the bases so it runs
    inside ``login_required`` and before the view loads anything.
    """

    record_model = None
    record_kwarg = "pk"
    record_rule = None
    # Refuse an id that is not among the caller's records (company) as well.
    refuse_missing = False

    def dispatch(self, request, *args, **kwargs):
        pk = kwargs.get(self.record_kwarg)
        if pk is not None:
            model = self.record_model or self.model
            obj = model.objects.filter(pk=pk).first()
            if obj is None and self.refuse_missing:
                return handle_no_permission(request)
            work_in_company_of(request.user, obj)
            if obj is not None and not type(self).record_rule(request.user, obj):
                return handle_no_permission(request)
            if obj is not None:
                declare_write_rule(request, "RecordAccessMixin")
        return super().dispatch(request, *args, **kwargs)


def employee_record_rule(perm, allow_self=True):
    """A ``RecordAccessMixin.record_rule`` for records that belong to an employee.

    The caller holds ``perm``, is that employee (with ``allow_self``), is the
    employee's reporting manager (nested when the setting is on), or is a
    manager a multiple-approval condition named for the record.
    """

    def rule(user, obj):
        from base.methods import check_manager
        from horilla.decorators import resolve_target_employee

        if holds_permission_on(user, perm, obj):
            return True
        employee = getattr(user, "employee_get", None)
        target = resolve_target_employee(obj)
        if employee is None or target is None:
            return False
        if employee == target:
            return allow_self
        if check_manager(employee, target):
            return True
        approvals = getattr(obj, "multiple_approvals", None)
        conditional = approvals() if callable(approvals) else None
        return bool(conditional) and employee in conditional["managers"]

    return rule


class AddOrChangePermissionMixin:
    """
    Require ``add_perm`` to create and ``change_perm`` to edit.

    A form view that serves both the create route (no ``pk``) and the update
    route (``pk``) needs a different permission for each. Without this the
    class carried ``login_required`` alone, so any signed-in user could write.
    Put it first in the bases, before ``HorillaFormView``; ``login_required``
    applied to ``dispatch`` still runs before it.
    """

    add_perm = None
    change_perm = None

    def get_required_permission(self):
        return self.change_perm if self.kwargs.get("pk") else self.add_perm

    def dispatch(self, request, *args, **kwargs):
        perm = self.get_required_permission()
        pk, model = self.kwargs.get("pk"), getattr(self, "model", None)
        if pk and model is not None:
            work_in_company_of(request.user, model.objects.filter(pk=pk).first())
        if perm and not request.user.has_perm(perm):
            return handle_no_permission(request)
        if perm:
            work_where_held(request.user, perm)
            declare_write_rule(request, "AddOrChangePermissionMixin", (perm,))
        return super().dispatch(request, *args, **kwargs)


@decorator_with_arguments
def permission_required(function, perm):
    """
    Decorator to validate user permissions
    """

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request

        if request.user.has_perm(perm):
            return function(self, *args, **kwargs)
        return handle_no_permission(request)

    return _function


def record_rule_allows(request, rule, instance) -> bool:
    """
    Whether an accessibility rule (a dotted path or a callable, called as
    rule(request, instance, perms) like the profile-tab and action rules)
    allows ``instance``. A rule that fails counts as a no.
    """
    from django.contrib.auth.context_processors import PermWrapper

    from horilla.config import import_method

    try:
        method = import_method(rule) if isinstance(rule, str) else rule
        return bool(method(request, instance, PermWrapper(request.user)))
    except Exception:
        logger.exception("Accessibility rule %s failed", rule)
        return False


def record_rule_required(rule, model="employee.Employee", pk_kwarg="pk"):
    """
    View decorator (wrap with method_decorator for a class): the record of
    ``model`` named by the URL's ``pk_kwarg`` must exist in the
    company-scoped queryset and ``rule`` must allow it, else the standard
    no-permission response. For routes that serve a profile tab's data
    outside the tab dispatcher (its search/pagination url).
    """
    from functools import wraps

    from django.http import Http404

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return unauthenticated_response(request)
            record_model = apps.get_model(model)
            instance = (
                record_model._default_manager.get_queryset()
                .filter(pk=kwargs.get(pk_kwarg))
                .first()
            )
            if instance is None:
                raise Http404
            work_in_company_of(request.user, instance)
            if not record_rule_allows(request, rule, instance):
                return handle_no_permission(request)
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


@decorator_with_arguments
def owner_can_enter(
    function,
    perm: str,
    model: object,
    manager_access=False,
    employee_field: str = "employee_id",
):
    """
    CBV version of owner_can_enter.
    Only the users with permission, or the owner, or employees manager can enter.
    If manager_access:True then all the managers can enter.
    """
    from employee.models import Employee, EmployeeWorkInformation
    from horilla.decorators import check_manager
    from horilla.http import HorillaRedirect

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request

        if not request.user.is_authenticated:
            return unauthenticated_response(request)

        instance_id = None
        if kwargs:
            instance_id = kwargs[list(kwargs.keys())[0]]
        elif hasattr(self, "kwargs") and self.kwargs:
            instance_id = self.kwargs[list(self.kwargs.keys())[0]]

        if model == Employee:
            employee = Employee.objects.filter(id=instance_id).first()
        else:
            try:
                obj = model.objects.filter(id=instance_id).first()
                employee = getattr(obj, employee_field, None) if obj else None
            except Exception as e:
                messages.error(request, _("Sorry, something went wrong!"))
                return HorillaRedirect(request)

        work_in_company_of(request.user, employee)
        if employee is None:
            # No such record, or one that belongs to nobody: only a holder of
            # the permission reaches the view, which answers "not found".
            can_enter = request.user.has_perm(perm)
        else:
            can_enter = (
                request.user.employee_get == employee
                or request.user.has_perm(perm)
                or check_manager(request.user.employee_get, employee)
                or (
                    EmployeeWorkInformation.objects.filter(
                        reporting_manager_id__employee_user_id=request.user
                    ).exists()
                    if manager_access
                    else False
                )
            )
        if can_enter:
            return function(self, *args, **kwargs)
        return HorillaRedirect(request, message=_("You don't have permission."))

    return _function


@decorator_with_arguments
def allocation_manager_can_enter(function):
    """
    Decorator for allocation manager accessibility
    """
    from employee.cbv.accessibility import allocation_accessibility
    from employee.models import Employee

    def _function(request, *args, **kwargs):
        # The views read ``instance_id`` from the query string in some places
        # and from the form body in others (the write usually reads the body).
        # Checking only the first one found let a caller pass the gate with an
        # employee they may reach and then write to another. Every value
        # supplied, in either place, has to pass.
        supplied = [
            value
            for value in request.GET.getlist("instance_id")
            + request.POST.getlist("instance_id")
            if value
        ]
        if not supplied:
            return handle_no_permission(request)
        for value in supplied:
            employee = (
                Employee.objects.filter(pk=value).first() if value.isdigit() else None
            )
            if not allocation_accessibility(request, employee):
                return handle_no_permission(request)
        work_in_company_of(request.user, employee)
        return function(request, *args, **kwargs)

    return _function


@decorator_with_arguments
def check_feature_enabled(function, feature_name, model_class: models.Model):
    """
    Decorator for check feature enabled in singlton model
    """

    def _function(self, request, *args, **kwargs):
        general_setting = model_class.objects.first()
        enabled = getattr(general_setting, feature_name, False)
        if enabled:
            return function(self, request, *args, **kwargs)
        return handle_no_permission(
            request, message=_("Feature is not enabled on the settings")
        )

    return _function


def hx_request_required(function):
    """
    Decorator method that only allow HTMX metod to enter
    """

    def _function(request, *args, **kwargs):
        # Sec-Fetch-Mode is set by the browser itself for a genuine
        # top-level navigation and can't be spoofed by an htmx fetch()
        # call, unlike the HX-Request header alone -- some browser setups
        # send HX-Request even on a real address-bar visit, which would
        # otherwise slip through this check and render the raw fragment.
        is_real_navigation = request.META.get("HTTP_SEC_FETCH_MODE") == "navigate"
        key = "HTTP_HX_REQUEST"
        if is_real_navigation or key not in request.META.keys():
            return render(request, "405.html", status=405)
        return function(request, *args, **kwargs)

    return _function


def csrf_input(request):
    return format_html(
        '<input type="hidden" name="csrfmiddlewaretoken" value="{}">',
        get_token(request),
    )


@register.simple_tag(takes_context=True)
def csrf_token(context):
    """
    to access csrf token inside the render_template method
    """
    try:
        request = context["request"]
    except:
        request = getattr(_thread_locals, "request")
    csrf_input_lazy = lazy(csrf_input, SafeString, str)
    return csrf_input_lazy(request)


def get_all_context_variables(request) -> dict:
    """
    This method will return dictionary format of context processors
    """
    if getattr(request, "all_context_variables", None) is None:
        all_context_variables = {}
        for processor_path in settings.TEMPLATES[0]["OPTIONS"]["context_processors"]:
            module_path, func_name = processor_path.rsplit(".", 1)
            module = __import__(module_path, fromlist=[func_name])
            func = getattr(module, func_name)
            context = func(request)
            all_context_variables.update(context)
        all_context_variables["csrf_token"] = csrf_token(all_context_variables)
        request.all_context_variables = all_context_variables
    return request.all_context_variables


def render_template(
    path: str,
    context: dict,
    decoding: str = "utf-8",
    status: int = None,
    _using=None,
) -> str:
    """
    This method is used to render HTML text with context.
    """

    request = getattr(_thread_locals, "request", None)
    context.update(get_all_context_variables(request))
    template_loader = loader.get_template(path)
    # Render the already-compiled template directly instead of re-parsing its
    # source into a new Template on every call — this function is invoked once
    # per rendered fragment (often a dozen+ times per list page row), so the
    # re-parse cost multiplies fast. Verified identical output to the old
    # template.Template(source).render(...) path.
    context_instance = template.Context(context)
    rendered_content = template_loader.template.render(context_instance)
    # The template autoescapes its context, so the result is trusted markup:
    # mark it safe so the generic cell filter (render_cell) passes it through
    # while escaping plain field values.
    return mark_safe(
        HttpResponse(rendered_content, status=status).content.decode(decoding)
    )


def paginator_qry(qryset, page_number, records_per_page=50):
    """
    This method is used to paginate queryset
    """
    if hasattr(qryset, "ordered") and not qryset.ordered:
        qryset = (
            qryset.order_by("-created_at")
            if hasattr(qryset.model, "created_at")
            else qryset.order_by("-id")
        )  # 803

    paginator = Paginator(qryset, records_per_page)
    qryset = paginator.get_page(page_number)
    return qryset


# A quick date range spanning a calendar week: (label, WEEK, weeks_from_this_week).
WEEK = "week"


def get_quick_date_filters(ranges, fields):
    """
    Build (label, onclick attrs) pairs from ranges and (exact, from, to) fields.

    Each range is (label, start_offset, end_offset) in days from today (an
    end_offset of None means that single day), or (label, WEEK, n) for a
    whole calendar week: 0 is this week, -1 last week.
    """
    exact_field, from_field, to_field = fields
    today = timezone.localdate()

    def setter(name, value):
        return (
            f"$('#applyFilter').closest('form').find('[name={name}]').val('{value}');"
        )

    filters = []
    for label, start_offset, end_offset in ranges:
        if start_offset == WEEK:
            start = week_start(today) + timedelta(weeks=end_offset)
            end = start + timedelta(days=6)
        else:
            start = today + timedelta(days=start_offset)
            end = None if end_offset is None else today + timedelta(days=end_offset)
        steps = []
        if end is None and exact_field:
            steps += [setter(from_field, ""), setter(to_field, "")]
            steps.append(setter(exact_field, start))
        else:
            if exact_field:
                steps.append(setter(exact_field, ""))
            steps.append(setter(from_field, start))
            steps.append(setter(to_field, end or start))
        steps.append("$('#applyFilter').click();")
        filters.append((label, 'onclick="' + " ".join(steps) + '"'))
    return filters


SINGLE_VALUE_QUERY_PARAMS = {"page", "view_id", "filter_applied", "sortby"}


def dedupe_single_value_params(query_dict):
    """Copy of query_dict keeping only the last value of single-value params."""
    cleaned = query_dict.copy()
    for key in list(cleaned.keys()):
        if key in SINGLE_VALUE_QUERY_PARAMS or key.startswith("dynamic_page"):
            cleaned[key] = cleaned.getlist(key)[-1]
    return cleaned


def referrer_path(referrer):
    """
    The page part of a "referrer" value. Some callers pass the full
    HTTP_REFERER URL and others a path already, so only drop a scheme and
    host when there is one: cutting the first three "/"-separated parts off
    a path leaves just "/".
    """
    parts = urlsplit(referrer)
    if not parts.netloc:
        return referrer
    path = parts.path or "/"
    return f"{path}?{parts.query}" if parts.query else path


def saved_filter_path_query(request):
    """
    SavedFilter rows are keyed by the request path that was active when they
    were saved. List and Card/Kanban views of the same page live at different
    URLs, so a filter saved from one is invisible from the other even though
    it's the same logical page. The shared nav bar's filter form always
    submits a "nav_url" field (the nav view's own, mode-independent path) -
    match on that too, in addition to the exact path, so a saved filter
    shows up regardless of which view mode it was saved from.

    Tabs (HorillaTabView) and the List/Card/Kanban switch links also
    propagate a "referrer" query param, meant to let a filter saved from one
    tab/mode of a page show up on its sibling tabs/modes, which live at yet
    other paths. An empty referrer isn't a real identifier though - most
    saved filters are created with no referrer at all - so matching on ""
    would pull in every such filter from every unrelated view a user
    happens to visit. Only match a non-empty referrer, and additionally
    require the saved filter's own path to share the current view's
    top-level app segment, so two unrelated apps that happen to share an
    entry point (e.g. both reached from the dashboard) can never leak into
    each other.
    """
    path_query = models.Q(path=request.path)
    nav_url = request.GET.get("nav_url")
    if nav_url:
        path_query |= models.Q(path=nav_url)

    referrer = referrer_path(request.GET.get("referrer", ""))
    if referrer:
        app_prefix = "/" + request.path.strip("/").split("/")[0] + "/"
        path_query |= models.Q(referrer=referrer, path__startswith=app_prefix)

    return path_query


def apply_default_saved_filter(request, query_dict, filter_class):
    """
    The filter a list or card view should use: `query_dict`, with the
    user's default saved filter applied when the request doesn't filter.

    A view opened from its nav bar gets the nav's blank filter form, flagged
    with "default_filter" on that first load only, so "Clear all" still
    shows everything. A view loaded with no querystring gets it too.
    The default is read from the saved urlencode, which keeps every value
    of a multi-value field. The flag itself is dropped.
    """
    from django.http import QueryDict

    from base.methods import eval_validate
    from horilla_views.models import SavedFilter

    first_load = not query_dict or query_dict.get("default_filter")
    if "default_filter" in query_dict:
        query_dict = query_dict.copy()
        del query_dict["default_filter"]
    fields = set(filter_class.base_filters) | {"search", "search_field"}
    if not first_load or any(
        value not in ("", "unknown")
        for key in fields
        for value in query_dict.getlist(key)
    ):
        return query_dict

    default_filter = SavedFilter.objects.filter(
        saved_filter_path_query(request),
        created_by=request.user,
        is_default=True,
    ).first()
    if not default_filter:
        return query_dict
    if default_filter.urlencode:
        saved = QueryDict(default_filter.urlencode)
    else:
        saved = QueryDict("", mutable=True)
        for key, value in eval_validate(default_filter.filter).items():
            saved[key] = value
    query_dict = query_dict.copy()
    for key in fields & set(saved):
        query_dict.setlist(key, saved.getlist(key))
    return query_dict


def get_short_uuid(length: int, prefix: str = "hlv"):
    """
    Short uuid generating method
    """
    uuid_str = str(uuid.uuid4().hex)
    return prefix + str(uuid_str[:length]).replace("-", "")


# Session-scoped cache entries. Written with no timeout they lived until Redis
# evicted them, so every visitor's view state accumulated forever; the natural
# lifetime is the session that keyed them.
SESSION_CACHE_TIMEOUT = getattr(settings, "SESSION_COOKIE_AGE", 1209600)


def update_initial_cache(request: object, cache: dict, view: object):

    if cache.get(request.session.session_key + "cbv"):
        cache.get(request.session.session_key + "cbv").update({view: {}})
        return
    cache.set(request.session.session_key + "cbv", {view: {}}, SESSION_CACHE_TIMEOUT)
    return


class Reverse:
    reverse: bool = True
    page: str = ""

    def __str__(self) -> str:
        return str(self.reverse)


def getmodelattribute(value: models.Model, attr: str):
    """
    Gets an attribute of a model dynamically, handling related fields.
    """
    result = value
    attrs = attr.split("__")
    for attr in attrs:
        if hasattr(result, attr):
            result = getattr(result, attr)
            if isinstance(result, ForwardManyToOneDescriptor):
                result = result.field.related_model
        elif hasattr(result, "field") and isinstance(result.field, ForeignKey):
            result = getattr(result.field.remote_field.model, attr, None)
        elif hasattr(result, "related") and isinstance(
            result, ReverseOneToOneDescriptor
        ):
            result = getattr(result.related.related_model, attr, None)
    return result


def weekday_sort_key(model, sort_key: str):
    """
    For a sort key that ends on a day-of-week choice field, return a function
    giving each stored value's place in the week (from first_day_of_week()),
    so the column sorts Mon, Tue, ... Sun rather than alphabetically.
    Returns None for any other sort key.

    Day-of-week fields store either the day's name ("monday", as on
    EmployeeShiftDay.day) or "0" to "6" with Monday = 0 (WEEK_DAYS).
    """
    field = None
    for part in sort_key.split("__"):
        try:
            field = model._meta.get_field(part)
        except (AttributeError, FieldDoesNotExist):
            return None
        model = field.related_model
    keys = {str(key).lower() for key, _label in getattr(field, "flatchoices", [])}
    if keys == set(WEEKDAY_NAMES):
        days = {name: number for number, name in enumerate(WEEKDAY_NAMES)}
    elif keys == {str(number) for number in range(7)}:
        days = {str(number): number for number in range(7)}
    else:
        return None

    def position(value):
        number = days.get(str(value).lower())
        return 7 if number is None else weekday_position(number)

    return position


def sortby(
    query_dict,
    queryset,
    key: str,
    page: str = "page",
    is_first_sort: bool = False,
    declared=(),
):
    """
    New simplified method to sort the queryset/lists

    ``declared`` lists the columns and sort keys the view itself defines (they may be
    methods or properties). Any other sort key is ignored: the queryset is returned
    unsorted.
    """
    request = getattr(_thread_locals, "request", None)
    sort_key = query_dict[key]
    if sort_key not in declared:
        return queryset
    if not CACHE.get(request.session.session_key + "cbvsortby"):
        CACHE.set(request.session.session_key + "cbvsortby", Reverse())
        CACHE.get(request.session.session_key + "cbvsortby").page = (
            "1" if not query_dict.get(page) else query_dict.get(page)
        )
    reverse_object = CACHE.get(request.session.session_key + "cbvsortby")
    reverse = reverse_object.reverse
    none_ids = []
    none_queryset = []
    model = queryset.model
    model_attr = getmodelattribute(model, sort_key)
    is_method = (
        isinstance(model_attr, types.FunctionType)
        or model_attr not in model._meta.get_fields()
    )
    if not is_method:
        none_queryset = queryset.filter(**{f"{sort_key}__isnull": True})
        none_ids = list(none_queryset.values_list("id", flat=True))
        queryset = queryset.exclude(id__in=none_ids)

    weekday = weekday_sort_key(model, sort_key)

    def _sortby(object):
        result = getattribute(object, attr=sort_key)
        if result is None:
            none_ids.append(object.pk)
        elif weekday:
            result = weekday(result)
        elif isinstance(result, models.Model):
            result = str(result)
        if isinstance(result, str):
            result = result.lower()
        return result

    order = not reverse
    page_params = [query_dict.get(page)] + [
        f"{key}={query_dict.get(key)}"
        for key in sorted(query_dict)
        if key.startswith("dynamic_page")
    ]
    current_page = "|".join(filter(None, page_params)) or None
    if current_page or is_first_sort:
        order = not order
        if reverse_object.page == current_page and not is_first_sort:
            order = not order
        reverse_object.page = current_page
    try:
        queryset = sorted(queryset, key=_sortby, reverse=order)
    except TypeError:
        none_queryset = list(queryset.filter(id__in=none_ids))
        queryset = sorted(queryset.exclude(id__in=none_ids), key=_sortby, reverse=order)

    reverse_object.reverse = order
    if order:
        order = "asc"
        queryset = list(queryset) + list(none_queryset)
    else:
        queryset = list(none_queryset) + list(queryset)
        order = "desc"
    setattr(request, "sort_order", order)
    setattr(request, "sort_key", sort_key)
    CACHE.set(request.session.session_key + "cbvsortby", reverse_object)
    return queryset


# GET params that vary between the write (a request explicitly submitting a
# search/filter) and a later bare reload of the same embedded list, so they
# must be left out of saved_filter_cache_key's identity - see its docstring.
SAVED_FILTER_CACHE_VOLATILE_PARAMS = {
    "filter_applied",
    "search",
    "referrer",
    "nav_url",
    "page",
    "view_id",
    "field",
    "nested_fields",
    "default_filter",
}


def saved_filter_cache_key(request, path=None):
    """
    Cache key for a request's "last search/filter" on a HorillaListView /
    HorillaCardView page.

    `path` lets a *different* view (e.g. the paired HorillaNavView, whose
    own path never matches the list's) compute the exact key that list
    view would have written its cache entry under - see
    HorillaNavView._effective_get_params's nested-fields fallback.
    Defaults to this request's own path, unchanged for every existing
    caller.

    Keying on request.path alone collides whenever the same URL embeds more
    than one independent list in a single session - e.g. every pipeline
    stage's candidate list shares one path
    (candidate-lists-cbv/, get-offboarding-employees-cbv/, ...) and is only
    told apart by its own GET params (onboarding_stage_id, recruitment_id,
    stage_id, ...). Without those in the key, stage A's cached filter (or
    stage B's, whichever wrote last) got served back to every other stage's
    plain reload on the same path - each stage's own identifying params
    got silently swapped for a sibling stage's, filtering its queryset by
    the wrong stage and rendering "No records found" despite the tab's own
    badge count being correct.

    Folding in this request's GET params - minus the volatile ones that
    only ever appear on the "search submitted" request
    (filter_applied/search themselves, plus referrer/nav_url/page/view_id
    that ride along with it) - keeps the key symmetric between that write
    and a later plain-reload read of the same identity: both carry the same
    identifying params (onboarding_stage_id and friends), so they resolve
    to the same key, while two different stages' requests - which never
    share those identifying params - no longer collide.
    """
    identity_params = sorted(
        (key, value)
        for key, value in request.GET.items()
        if key not in SAVED_FILTER_CACHE_VOLATILE_PARAMS
    )
    return (
        request.session.session_key
        + (path if path is not None else request.path)
        + urlencode(identity_params)
        + "cbv"
    )


def nested_group_by_cache_key(session_key, path):
    """
    Cache key for a list view's last "Grouped by" selection (nested_fields),
    remembered per session+path with no identity_params folded in at all.
    """
    return f"{session_key}{path}nested-group-by"


def update_saved_filter_cache(request, cache):
    """
    Method to save filter on cache
    """
    key = saved_filter_cache_key(request)
    existing = cache.get(key)
    if existing:
        existing.update(
            {
                "path": request.path,
                "query_dict": request.GET,
                # "request": request,
            }
        )
        cache.set(key, existing, SESSION_CACHE_TIMEOUT)
        return cache
    cache.set(
        key,
        {
            "path": request.path,
            "query_dict": request.GET,
            # "request": request,
        },
        SESSION_CACHE_TIMEOUT,
    )
    return cache


def get_field_class_map(model_class: models.Model, bulk_update_fields: list) -> dict:
    """
    Returns a dictionary mapping field names to their corresponding field classes
    for a given model class, including related fields(one-to-one).
    """
    field_class_map = {}
    for field_name in bulk_update_fields:
        field = get_nested_field(model_class, field_name)
        field_class_map[field_name] = field
    return field_class_map


def hide_self_only_employee_field(form, request):
    """
    Hide the employee field when its only choice is the logged-in user.

    Parameters:
        form: The form about to be rendered.
        request: The current HttpRequest.

    Returns:
        None
    """
    field = form.fields.get("employee_id")
    employee = getattr(getattr(request, "user", None), "employee_get", None)
    if (
        field is None
        or employee is None
        or field.widget.is_hidden
        or not isinstance(field, forms.ModelChoiceField)
        or isinstance(field, forms.ModelMultipleChoiceField)
    ):
        return
    choices = list(field.queryset[:2])
    if len(choices) != 1 or choices[0] != employee:
        return
    field.widget = forms.HiddenInput()
    field.initial = employee.pk


def structured(self):
    """
    Render the form fields as HTML table rows with Bootstrap styling.
    """
    request = getattr(_thread_locals, "request", None)
    hide_self_only_employee_field(self, request)
    context = {
        "form": self,
        "request": request,
    }
    table_html = render_to_string("generic/form.html", context)
    return table_html


def get_original_model_field(historical_model):
    """
    Given a historical model and a field name,
    return the actual model field from the original model.
    """
    model_name = historical_model.__name__.replace("Historical", "")
    app_label = historical_model._meta.app_label
    try:
        original_model = apps.get_model(app_label, model_name)
        return original_model
    except Exception as e:
        return historical_model


def value_to_field(field: object, value: list) -> Any:
    """
    return value according to the format of the field
    """
    from base.methods import eval_validate

    if isinstance(field, models.ManyToManyField):
        return [int(val) for val in value]
    elif isinstance(
        field,
        (
            models.DateField,
            models.DateTimeField,
            models.CharField,
            models.EmailField,
            models.TextField,
            models.TimeField,
        ),
    ):
        value = value[0]
        return value
    value = eval_validate(str(value[0]))
    return value


def merge_dicts(dict1, dict2):
    """
    Method to merge two dicts
    """
    merged_dict = dict1.copy()

    for key, value in dict2.items():
        if key in merged_dict:
            for model_class, instances in value.items():
                if model_class in merged_dict[key]:
                    merged_dict[key][model_class].extend(instances)
                else:
                    merged_dict[key][model_class] = instances
        else:
            merged_dict[key] = value

    return merged_dict


def flatten_dict(d, parent_key=""):
    """Recursively flattens a nested dictionary"""
    items = []
    for k, v in d.items():
        new_key = k
        if isinstance(v, dict):
            items.extend(flatten_dict(v, new_key).items())
        else:
            items.append((new_key, v))
    return dict(items)


def export_xlsx(json_data, columns, file_name="quick_export", extra_info=None):
    """
    Quick export method with company info, logo, and date range header
    """
    company_name = extra_info.get("company_name", "") if extra_info else ""
    date_range = extra_info.get("date_range", "") if extra_info else ""
    report_title = extra_info.get("report_title", "Export") if extra_info else "Export"
    logo_path = extra_info.get("logo_path", "") if extra_info else ""  # 👈 company logo

    top_fields = [col[0] for col in columns if len(col) == 2]
    nested_fields = [
        col for col in columns if len(col) == 3 and isinstance(col[2], dict)
    ]

    # --- Discover dynamic keys ---
    dynamic_columns = {}
    for title, key, mappings in nested_fields:
        dyn_keys = set()
        for entry in json_data:
            try:
                nested_data = json.loads(entry.get(key, "[]").replace("'", '"'))
                for item in nested_data:
                    dyn_keys.update(item.keys())
            except Exception:
                continue
        dynamic_columns[key] = {
            "title": title,
            "keys": [k for k in mappings if k in dyn_keys],
            "display_names": mappings,
        }

    # --- Workbook setup ---
    wb = Workbook()
    ws = wb.active
    ws.title = "Quick Export"

    total_columns = len(top_fields)
    for nested_info in dynamic_columns.values():
        total_columns += len(nested_info["keys"])

    # --- Styles ---
    header_font_big = Font(size=14, bold=True)
    title_font = Font(size=14, bold=True, color="FF0000")
    center_align = Alignment(horizontal="center", vertical="center")

    # --- 1️⃣ Company Name Row ---
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=total_columns)
    company_cell = ws.cell(row=1, column=1)
    company_cell.value = company_name
    company_cell.font = header_font_big
    company_cell.alignment = center_align

    # --- 2️⃣ Logo ---
    if logo_path:
        try:
            logo = Image(logo_path)
            logo.width = 120
            logo.height = 60
            ws.add_image(logo, "A1")  # top-left corner
        except Exception as e:
            print(f"Logo load failed: {e}")

    # --- 3️⃣ Report Title (merged & centered) ---
    ws.merge_cells(start_row=2, start_column=1, end_row=3, end_column=total_columns)
    title_cell = ws.cell(row=2, column=1)
    title_cell.value = report_title
    title_cell.font = title_font
    title_cell.alignment = center_align

    ws.merge_cells(start_row=4, start_column=1, end_row=4, end_column=total_columns)
    date_cell = ws.cell(row=4, column=1)
    date_cell.value = date_range
    date_cell.alignment = center_align

    start_data_row = 6

    header = top_fields[:]
    for nested_info in dynamic_columns.values():
        for dyn_key in nested_info["keys"]:
            display_name = nested_info["display_names"].get(dyn_key, dyn_key)
            header.append(display_name)

    ws.append([])
    ws.append([str(title) for title in header])
    header_row_index = start_data_row

    header_fill = PatternFill(
        start_color="FFD700", end_color="FFD700", fill_type="solid"
    )
    bold_font = Font(bold=True)
    thin_border = Border(
        left=Side(style="thin"),
        right=Side(style="thin"),
        top=Side(style="thin"),
        bottom=Side(style="thin"),
    )

    for col_idx, title in enumerate(header, 1):
        cell = ws.cell(row=header_row_index, column=col_idx)
        cell.font = bold_font
        cell.fill = header_fill
        cell.border = thin_border
        cell.alignment = center_align

    row_index = header_row_index + 1
    for entry in json_data:
        all_nested_records = []
        max_nested_rows = 1

        for key, nested_info in dynamic_columns.items():
            try:
                nested_data = json.loads(entry.get(key, "[]").replace("'", '"'))
                if not isinstance(nested_data, list):
                    nested_data = []
            except Exception:
                nested_data = []
            all_nested_records.append(nested_data)
            max_nested_rows = max(max_nested_rows, len(nested_data))

        for i in range(max_nested_rows):
            row = []
            for tf in top_fields:
                row.append(entry.get(tf, "") if i == 0 else "")
            for idx, (key, nested_info) in enumerate(dynamic_columns.items()):
                nested_data = all_nested_records[idx]
                nested_item = nested_data[i] if i < len(nested_data) else {}
                for dyn_key in nested_info["keys"]:
                    row.append(nested_item.get(dyn_key, ""))
            # Text carried through from user-entered data can execute when
            # the workbook is opened; guard it on the way in.
            ws.append([safe_cell(value) for value in row])

            for col_idx in range(1, len(row) + 1):
                ws.cell(row=row_index, column=col_idx).border = thin_border
            row_index += 1

        # Merge top-level fields when multiple nested rows exist
        if max_nested_rows > 1:
            for col_idx in range(1, len(top_fields) + 1):
                ws.merge_cells(
                    start_row=row_index - max_nested_rows,
                    start_column=col_idx,
                    end_row=row_index - 1,
                    end_column=col_idx,
                )
                ws.cell(row=row_index - max_nested_rows, column=col_idx).alignment = (
                    Alignment(vertical="center")
                )

    for col in ws.columns:
        max_len = max(len(str(cell.value or "")) for cell in col)
        col_letter = get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = min(max_len + 2, 50)

    output = BytesIO()
    wb.save(output)
    output.seek(0)
    response = HttpResponse(
        output.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{file_name}.xlsx"'
    return response


def get_verbose_name_from_field_path(model, field_path, import_mapping):
    """
    Get verbose name
    """
    parts = field_path.split("__")
    current_model = model
    verbose_name = None

    for i, part in enumerate(parts):
        try:
            field = current_model._meta.get_field(part)

            # Skip reverse relations (e.g., OneToOneRel)
            if isinstance(field, (OneToOneRel, ManyToOneRel, ManyToManyRel)):
                related_model = field.related_model
                field = getattr(related_model, parts[-1]).field
                return field.verbose_name.title()

            verbose_name = field.verbose_name

            if isinstance(field, (ForeignKey, OneToOneField)):
                current_model = field.related_model

        except FieldDoesNotExist:
            return f"[Invalid: {field_path}]"

    return verbose_name.title() if verbose_name else field_path


def generate_import_excel(
    base_model, import_fields, reference_field="id", import_mapping={}, queryset=[]
):
    """
    Generate import excel
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "Import Sheet"

    # Style definitions
    header_fill = PatternFill(
        start_color="FFD700", end_color="FFD700", fill_type="solid"
    )
    bold_font = Font(bold=True)
    wrap_alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    thin_border = Border(
        left=Side(style="thin"),
        right=Side(style="thin"),
        top=Side(style="thin"),
        bottom=Side(style="thin"),
    )

    # Generate headers
    headers = [
        get_verbose_name_from_field_path(base_model, field, import_mapping)
        for field in import_fields
    ]
    headers = [
        f"{get_verbose_name_from_field_path(base_model, reference_field,import_mapping)} | Reference"
    ] + headers
    ws.append(headers)

    # Apply styles to header row
    for col_num, _unused in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_num)
        cell.font = bold_font
        cell.fill = header_fill
        cell.alignment = wrap_alignment
        cell.border = thin_border

        col_letter = get_column_letter(col_num)
        ws.column_dimensions[col_letter].width = 30

    for obj in queryset:
        row = [str(getattribute(obj, reference_field))] + [
            str(getattribute(obj, import_mapping.get(field, field)))
            for field in import_fields
        ]
        ws.append([safe_cell(value) for value in row])
    ws.freeze_panes = "A2"
    ws.freeze_panes = "B2"
    return wb


def split_by_import_reference(employee_data):
    with_import_reference = []
    without_import_reference = []

    for record in employee_data:
        if record.get("id_import_reference") is not None:
            with_import_reference.append(record)
        else:
            without_import_reference.append(record)

    return with_import_reference, without_import_reference


def resolve_foreign_keys(
    base_model,
    record,
    import_column_mapping,
    model_lookup,
    primary_key_mapping,
    pk_values_mapping,
    prefix="",
):
    resolved = {}

    for key, value in record.items():
        full_key = f"{prefix}__{key}" if prefix else key

        if isinstance(value, dict):
            try:
                field = base_model._meta.get_field(key)
                related_model = field.related_model
            except Exception:
                resolved[key] = value
                continue

            # Recursively resolve nested foreign keys
            nested_data = resolve_foreign_keys(
                related_model,
                value,
                import_column_mapping,
                model_lookup,
                primary_key_mapping,
                pk_values_mapping,
                prefix=full_key,
            )
            instance = related_model.objects.create(**nested_data)
            resolved[key] = instance

        else:
            model_class = model_lookup.get(full_key)
            lookup_field = primary_key_mapping.get(full_key)

            if model_class and lookup_field:
                if value in [None, ""]:
                    resolved[key] = None
                    continue

                try:
                    instance, _ = model_class.objects.get_or_create(
                        **{lookup_field: value}
                    )
                    resolved[key] = instance
                except Exception as e:
                    raise ValueError(
                        f"Failed to get_or_create '{model_class.__name__}' using {lookup_field}={value}: {e}"
                    )
            else:
                resolved[key] = value

    return resolved


def update_related(
    obj,
    record,
    primary_key_mapping,
    reverse_model_relation_to_base_model,
):
    related_objects = {
        key: getattribute(obj, key) or None
        for key in reverse_model_relation_to_base_model
    }
    for relation in reverse_model_relation_to_base_model:
        related_record_info = record.get(relation)
        for key, value in related_record_info.items():
            related_object = related_objects[relation]
            obj_related_field = relation + "__" + key
            pk_mapping = primary_key_mapping.get(obj_related_field)
            if obj_related_field in primary_key_mapping and pk_mapping:
                previous_obj = getattr(related_object, key, None)
                if previous_obj and value is not None:
                    new_obj = previous_obj._meta.model.objects.get(
                        **{pk_mapping: value}
                    )
                    setattr(related_object, key, new_obj)
            else:
                if value is not None:
                    setattr(related_object, key, value)
            if related_object:
                related_object.save()


def assign_related(
    record,
    reverse_field,
    pk_values_mapping,
    pk_field_mapping,
):
    """
    Method to assign related records
    """
    reverse_obj_dict = {}
    if reverse_field in record:
        if isinstance(record[reverse_field], dict):
            for field, value in record[reverse_field].items():
                full_field = reverse_field + "__" + field
                if full_field in pk_values_mapping:
                    reverse_obj_dict.update(
                        {
                            field: data
                            for data in pk_values_mapping[full_field]
                            if getattr(data, pk_field_mapping[full_field], None)
                            == value
                        }
                    )
                else:
                    reverse_obj_dict[field] = value
        else:
            instances = [
                data
                for data in pk_values_mapping[reverse_field]
                if getattr(
                    data,
                    pk_field_mapping[reverse_field],
                    record[reverse_field],
                )
                == record[reverse_field]
            ]
            if instances:
                instance = instances[0]
                reverse_obj_dict.update({reverse_field: instance})
    return reverse_obj_dict


def get_nested_field(model, lookup):
    """
    Get field from model by lookup
    """

    field = None
    attrs = lookup.split("__")
    try:
        for attr in attrs:
            field = model._meta.get_field(attr)

            if isinstance(field, (OneToOneRel, ManyToOneRel, ManyToManyRel)):
                model = field.related_model
            elif hasattr(field, "related_model"):
                model = field.related_model
            else:
                break

    except Exception as e:
        field = None

    return field


def set_nested_attr(obj, attr_path, value):
    """
    Set attribute on nested related model using __ lookup notation.
    """

    parts = attr_path.split("__")
    for part in parts[:-1]:
        obj = getattr(obj, part)

    setattr(obj, parts[-1], value)
    obj.save()
