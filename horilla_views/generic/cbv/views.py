"""
horilla/generic/views.py
"""

import json
import logging
import re
import traceback
from importlib import import_module
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse, urlunparse

import pandas as pd
from auditlog.registry import auditlog
from django import forms
from django.contrib import messages
from django.core import signing
from django.core.cache import cache as CACHE
from django.core.exceptions import FieldDoesNotExist
from django.db import transaction
from django.db.models import Case, CharField, F, QuerySet, When
from django.db.models.functions import Cast
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import resolve, reverse
from django.utils import translation
from django.utils.crypto import get_random_string
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.generic import DetailView, FormView, ListView, TemplateView

from base.methods import (
    closest_numbers,
    eval_validate,
    get_key_instances,
    get_pagination,
    has_export_access,
    humanize_filter_tags,
)
from horilla import write_rules

# from horilla.http import HorillaRedirect
from horilla.company_scope import work_where_held
from horilla.filters import FilterSet
from horilla.group_by import group_by_queryset
from horilla.horilla_middlewares import _thread_locals, get_selected_company
from horilla.http.response import HorillaRedirect
from horilla.methods import handle_no_permission
from horilla.models import HorillaModel
from horilla.nested_group_by import nested_group_by_queryset
from horilla.signals import post_generic_import, pre_generic_import
from horilla.upload_limits import UploadRefused, read_sheet
from horilla_views import models
from horilla_views.cbv_methods import (  # update_initial_cache,
    SESSION_CACHE_TIMEOUT,
    WEEK,
    apply_default_saved_filter,
    assign_related,
    dedupe_single_value_params,
    export_xlsx,
    generate_import_excel,
    get_quick_date_filters,
    get_short_uuid,
    get_verbose_name_from_field_path,
    hx_request_required,
    login_required,
    nested_group_by_cache_key,
    paginator_qry,
    saved_filter_cache_key,
    saved_filter_path_query,
    sortby,
    split_by_import_reference,
    structured,
    unauthenticated_response,
    update_saved_filter_cache,
)
from horilla_views.declared_fields import (
    NAV_VIEW_CLASSES,
    DeclaredGroupsMixin,
    view_export_fields,
    view_sort_fields,
)
from horilla_views.forms import DynamicBulkUpdateForm, ToggleColumnForm
from horilla_views.related_link_registry import RELATED_VIEW_PARAM, register_detail_view
from horilla_views.templatetags.generic_template_filters import getattribute

logger = logging.getLogger(__name__)

_dynamic_url_routes_registered: set = set()


def model_has_audit_tracking(model) -> bool:
    """
    Return whether `model` has real history tracking,
    not just the field every HorillaModel subclass inherits.
    """
    return (
        hasattr(model, "history_set")
        or hasattr(model, "history")
        or auditlog.contains(model)
    )


def register_dynamic_url(route: str, view, name: str = None) -> None:
    """
    Register a dynamic URL route once,
    skipping duplicates since re-adding them would grow the resolver unbounded.
    """
    if route in _dynamic_url_routes_registered:
        return
    _dynamic_url_routes_registered.add(route)
    from horilla.urls import path, urlpatterns

    if name:
        urlpatterns.append(path(route, view, name=name))
    else:
        urlpatterns.append(path(route, view))


# Every list view class by dotted name, filled as the classes are defined, so any worker
# can find the class that drew a page (see HorillaListView.route_token).
LIST_VIEW_REGISTRY: dict = {}
_LIST_ROUTE_SALT = "horilla_views.list-view-route"
# Handler of each fixed route, by the prefix of its path.
LIST_ROUTE_HANDLERS = {
    "get-bulk-update": "serve_bulk_form",
    "post-bulk-update": "handle_bulk_submission",
    "get-import-sheet": "serve_import_sheet",
    "post-import-sheet": "import_records",
}


class _RouteJSON:
    """Compact JSON for the route token; values JSON cannot hold (UUIDs) become strings."""

    @staticmethod
    def dumps(obj):
        return json.dumps(obj, separators=(",", ":"), default=str).encode()

    @staticmethod
    def loads(data):
        return json.loads(data)


def list_view_key(view_class) -> str:
    """The dotted name a list view class is found by."""
    return f"{view_class.__module__}.{view_class.__qualname__}"


def find_list_view(key: str, registry: dict = LIST_VIEW_REGISTRY):
    """The view class named ``key``, loading its module first if this worker has not."""
    view_class = registry.get(key)
    parts = key.split(".")
    for end in range(len(parts) - 1, 0, -1):
        if view_class is not None:
            break
        try:
            import_module(".".join(parts[:end]))
        except ImportError:
            continue
        view_class = registry.get(key)
    return view_class


def listed_models() -> set:
    """The models that a list view of this installation shows."""
    return {view_class.model for view_class in list(LIST_VIEW_REGISTRY.values())}


def session_route_key(request) -> str:
    """
    A random value for the routes a worker registers for one session. The session id
    itself is a credential, so it must not become part of an address.
    """
    key = request.session.get("dynamic_route_key")
    if not key:
        key = request.session["dynamic_route_key"] = get_random_string(32)
    return key


# Every form view class by dotted name, for the "Create ..." choices of other forms.
FORM_VIEW_REGISTRY: dict = {}
_CREATE_ROUTE_SALT = "horilla_views.dynamic-create-route"
_CREATE_ROUTE_MAX_AGE = 60 * 60 * 24


def dynamic_create_path(request, view_class) -> str:
    """
    Address of the small form that creates a record from inside another form. It names the
    form in a signed note for this user, so any worker can serve it.
    """
    key = list_view_key(view_class)
    if FORM_VIEW_REGISTRY.get(key) is not view_class:
        # a class made inside a function: only this worker can find it
        route = f"dynamic-create-{view_class.__name__}-{session_route_key(request)}/"
        register_dynamic_url(route, view_class.as_view())
        return f"/{route}"
    token = signing.dumps(
        {"view": key, "u": request.user.pk},
        salt=_CREATE_ROUTE_SALT,
        serializer=_RouteJSON,
        compress=True,
    )
    return reverse("dynamic-create", kwargs={"token": token})


def dynamic_create_route(request, token: str):
    """Serve the form named by a token of ``dynamic_create_path``."""
    if not request.user.is_authenticated:
        return unauthenticated_response(request)
    try:
        state = signing.loads(
            token,
            salt=_CREATE_ROUTE_SALT,
            serializer=_RouteJSON,
            max_age=_CREATE_ROUTE_MAX_AGE,
        )
        view_class = find_list_view(state["view"], FORM_VIEW_REGISTRY)
        same_user = state["u"] == request.user.pk
    except (signing.BadSignature, KeyError, TypeError):
        raise Http404
    if view_class is None or not same_user:
        raise Http404
    return view_class.as_view()(request)


def list_view_route(request, handler: str, token: str):
    """
    Serve a list view's bulk update or import request on whichever worker receives it.

    The token (signed when the page was drawn) names the view class and the state the
    page was drawn with, so the view is rebuilt here instead of being looked up in
    memory that only the drawing worker has.
    """
    if not request.user.is_authenticated:
        return unauthenticated_response(request)
    try:
        state = signing.loads(token, salt=_LIST_ROUTE_SALT, serializer=_RouteJSON)
        view_class = find_list_view(state["view"])
    except (signing.BadSignature, KeyError, TypeError):
        raise Http404
    if view_class is None:
        raise Http404
    # as_view() also gives the arguments of the address to the view
    view = view_class(**(state.get("kwargs") or {}))
    view.request = request
    view.args = ()
    view.kwargs = state.get("kwargs") or {}
    view.view_id = state["id"]
    view.selected_instances_key_id = state["selected"]
    view.post_bulk_path = f"post-bulk-update-{token}/"
    view.work_where_allowed(handler)
    return getattr(view, handler)(request)


_EXPORT_SCOPE_SALT = "horilla_views.list-view-export"


def _export_scope_state(request, token, model):
    """The signed note of an export link, or None if it is not this user's or not for ``model``."""
    if not token or not request.user.is_authenticated:
        return None, None
    try:
        state = signing.loads(token, salt=_EXPORT_SCOPE_SALT, serializer=_RouteJSON)
        if state.get("u") != request.user.pk:
            return None, None
        view_class = find_list_view(state["view"])
    except (signing.BadSignature, KeyError, TypeError, AttributeError):
        return None, None
    if view_class is None or getattr(view_class, "model", None) is not model:
        return None, None
    return state, view_class


def export_scope_columns(request, token, model):
    """
    The columns the list view that issued ``token`` declares, or None.

    None means the token is missing, not this user's or for another model.
    """
    state, view_class = _export_scope_state(request, token, model)
    return None if state is None else set(state.get("columns") or ())


def export_scope_queryset(request, token, model):
    """
    The rows the list view that issued ``token`` shows ``request.user``, or None.

    The quick export of a list view posts the ids of the selected rows. The page
    carries a signed note of its list view class and the user it was drawn for, so
    the export can rebuild that view under the caller's own request and keep only
    the ids the view would list for them. None means the token is missing, not
    this user's, for another model, or the view could not be rebuilt: the caller
    must then fall back to its permission rules.
    """
    state, view_class = _export_scope_state(request, token, model)
    if state is None:
        return None
    try:
        view = view_class()
        view.request = request
        view.args = ()
        view.kwargs = state.get("kwargs") or {}
        # The list's own filter form and the session's selection only narrow
        # what the user picked from; the scope needed here is the base queryset.
        view.filter_class = None
        queryset = view.get_queryset()
    except Exception:  # a view that cannot be rebuilt outside its page
        logger.warning(
            "Export scope: could not rebuild %s", state.get("view"), exc_info=True
        )
        return None
    if isinstance(queryset, QuerySet):
        if queryset.model is not model:
            return None
        if queryset.query.is_sliced or queryset.query.combinator:
            # cannot be used as a subquery: take its ids
            pks = list(queryset.values_list("pk", flat=True))
            return model._base_manager.filter(pk__in=pks)
        return model._base_manager.filter(pk__in=queryset.values("pk"))
    try:
        pks = [obj.pk for obj in queryset if isinstance(obj, model)]
    except TypeError:
        return None
    return model._base_manager.filter(pk__in=pks)


# Quick Date menu of list and card views. "This Week" and "Last Week" are
# calendar weeks (cbv_methods.week_start); the 7-day ranges include today.
QUICK_DATE_RANGES = [
    (_("Yesterday"), -1, None),
    (_("Today"), 0, None),
    (_("Tomorrow"), 1, None),
    (_("This Week"), WEEK, 0),
    (_("Last Week"), WEEK, -1),
    (_("Last 7 Days"), -6, 0),
    (_("Next 7 Days"), 0, 6),
]


# A view id reused from the request (nested group-by pagination).
_VIEW_ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


@method_decorator(hx_request_required, name="dispatch")
class HorillaListView(DeclaredGroupsMixin, ListView):
    """
    HorillaListView
    """

    filter_class: FilterSet = None

    view_id: str = """"""
    template_name: str = "generic/horilla_list_table.html"
    context_object_name = "queryset"
    verbose_name: str = ""

    # --- Columns & row rendering ---
    # column = [("Verbose Name","field_name","avatar_mapping")], opt: avatar_mapping
    columns: list = []
    export_columns = []
    default_columns: list = []
    # Optional {column_key: label} override for the columns show/hide panel,
    toggle_labels: dict = {}
    show_toggle_form: bool = True
    header_attrs: dict = {}
    # Model method name returning {column attribute: extra CSS classes} to shade individual row cells.
    cell_class_method: str = ""
    row_attrs: str = """"""
    row_status_class: str = """"""
    row_status_indications: list = []
    custom_empty_template: str = ""

    action_method: str = """"""
    """
    eg:
    def accessibility(
        request, instance: object = None, user_perms: PermWrapper = [], *args, **kwargs
    )->bool:
        # True if accessible to the action else False
        return True

    actions = [
        {
            "action": "Edit",
            "accessibility": "path_to_your.accessibility", # path to your accessibility method
            "attrs": '''{instance_attributes_called_like_this}''',
        },
        etc..
    ]
    """
    actions: list = []
    option_method: str = ""
    options: list = []
    accordian_action: str = ""

    # --- Sorting & grouping ---
    sortby_key: str = "sortby"
    sortby_mapping: list = []
    nested_group_by_fields: list = []
    group_by_template_name: str = ""

    # --- Filtering & search ---
    search_url: str = ""
    filter_selected: bool = True
    show_filter_tags: bool = True
    show_saved_filters: bool = True
    show_quick_date_filters: bool = False
    quick_date_ranges: list = QUICK_DATE_RANGES
    quick_date_fields: tuple = ("", "", "")
    filter_keys_to_remove: list = []
    # {field: value} pairs not shown as filter tags (still applied), e.g. a default
    hidden_filter_tag_values: dict = {}

    # --- Pagination ---
    records_per_page: int = 0
    records_count_in_tab: bool = True

    # --- Selection & bulk actions ---
    bulk_select_option: bool = True
    selected_instances_key_id: str = "selectedInstances"
    individual_update: bool = False
    bulk_update: bool = True
    bulk_update_fields: list = []
    bulk_update_required_fields: list = []
    bulk_form_class = DynamicBulkUpdateForm
    bulk_template: str = "generic/bulk_form.html"

    # --- Import ---
    import_fields: list = []
    import_file_name: str = "Quick Import"
    update_reference: str = "pk"
    import_related_model_column_mapping: dict = {}
    primary_key_mapping: dict = {}
    import_related_column_export_mapping: dict = {}
    reverse_model_relation_to_base_model: dict = {}
    fk_mapping: dict = {}
    import_help: dict = {}
    fk_o2o_field_in_base_model: list = []
    o2o_related_name_mapping: dict = {}

    # --- Export ---
    quick_export: bool = True
    export_file_name: str = "quick_export"
    export_formats: list = [
        ("xlsx", "Excel"),
        ("csv", "CSV"),
        ("pdf", "PDF"),
    ]
    export_fields: list = []

    # --- Misc ---
    show_header: bool = True
    history_tracking: bool = True

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        # a class made inside a function has no name to find it by (and would pile up)
        if "<locals>" not in cls.__qualname__:
            LIST_VIEW_REGISTRY[list_view_key(cls)] = cls

    def route_token(self):
        """
        Signed note of this page's view class and state, carried by its bulk update and
        import links so any worker can serve them. None for a class that cannot be
        found by name (one defined inside a function).
        """
        if LIST_VIEW_REGISTRY.get(list_view_key(type(self))) is not type(self):
            return None
        state = {
            "view": list_view_key(type(self)),
            "id": self.view_id,
            "kwargs": dict(getattr(self, "kwargs", None) or {}),
            "selected": self.selected_instances_key_id,
        }
        return signing.dumps(
            state, salt=_LIST_ROUTE_SALT, serializer=_RouteJSON, compress=True
        )

    def export_token(self):
        """
        Signed note of this view class and the user the page was drawn for, carried
        by the quick export link so the export keeps to the rows this view lists for
        that user (see export_scope_queryset) and to the columns it declares (see
        export_scope_columns). None for a class that cannot be found by name.
        """
        if LIST_VIEW_REGISTRY.get(list_view_key(type(self))) is not type(self):
            return None
        user = getattr(getattr(self, "request", None), "user", None)
        if user is None or not user.is_authenticated:
            return None
        state = {
            "view": list_view_key(type(self)),
            "kwargs": dict(getattr(self, "kwargs", None) or {}),
            "u": user.pk,
            "columns": sorted(view_export_fields(self)),
        }
        return signing.dumps(
            state, salt=_EXPORT_SCOPE_SALT, serializer=_RouteJSON, compress=True
        )

    @classmethod
    def as_view(cls, **initkwargs):
        def view(request, *args, **kwargs):
            initkwargs_with_url = {**initkwargs, **kwargs}
            self = cls(**initkwargs_with_url)
            self.request = request
            self.args = args
            self.kwargs = kwargs
            return self.dispatch(request, *args, **kwargs)

        view.view_class = cls
        return view

    def __init__(self, **kwargs: Any) -> None:
        if not self.view_id:
            # Nested group-by pagination matches hx-select against a stable view_id; a fresh random id here would break that match, so reuse the incoming one if present.
            request = getattr(_thread_locals, "request", None)
            incoming_view_id = request.GET.get("view_id") if request else None
            # The id is printed into element ids, CSS selectors and inline
            # scripts, so only an identifier is reused from the request.
            if incoming_view_id and not _VIEW_ID_RE.fullmatch(incoming_view_id):
                incoming_view_id = None
            self.view_id = incoming_view_id or get_short_uuid(4)
        super().__init__(**kwargs)

        self.ordered_ids_key = f"ordered_ids_{self.model.__name__.lower()}"
        request = getattr(_thread_locals, "request", None)
        self.request = request

    def post(self, *args, **kwargs):
        """
        POST method to handle post submissions
        """
        return self.get(self, *args, **kwargs)

    def dispatch(self, request, *args, **kwargs):
        """
        Answer the Select button's `?select_all=true` with the filtered ids as JSON.
        """
        if request.method == "GET" and request.GET.get("select_all") == "true":
            return HttpResponse(self.select_all(), content_type="application/json")
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self, queryset=None, filtered=False, *args, **kwargs):
        if self.queryset is None:
            self.queryset = super().get_queryset() if queryset is None else queryset
            self._saved_filters = QueryDict("", mutable=True)
            if self.filter_class:
                query_dict = self.request.GET
                selected_ids = eval_validate(
                    self.request.POST.get("selected_ids", "[]")
                )

                if (
                    self.request.session.get("prev_path")
                    and self.request.session.get("prev_path") != self.request.path
                ):
                    selected_ids = []
                    self.request.session["hlv_selected_ids"] = selected_ids
                    self.request.session["prev_path"] = self.request.path

                if selected_ids and selected_ids != self.request.session.get(
                    "hlv_selected_ids", []
                ):
                    self.request.session["hlv_selected_ids"] = selected_ids
                    self.request.session["prev_path"] = self.request.path

                cached_filter = CACHE.get(saved_filter_cache_key(self.request))
                if "filter_applied" in query_dict.keys() or "search" in query_dict:
                    update_saved_filter_cache(self.request, CACHE)
                elif cached_filter:
                    query_dict = cached_filter["query_dict"]

                query_dict = apply_default_saved_filter(
                    self.request, query_dict, self.filter_class
                )
                self._saved_filters = query_dict
                self.request.exclude_filter_form = True
                if not filtered:
                    self.queryset = self.filter_class(
                        data=query_dict, queryset=self.queryset, request=self.request
                    ).qs
                else:
                    self.queryset = queryset
                if self.request.GET.get(
                    "show_all"
                ) == "true" and self.request.session.get("hlv_selected_ids"):
                    del self.request.session["hlv_selected_ids"]
                if self.request.session.get("hlv_selected_ids"):
                    self.request.actual_ids = list(
                        self.queryset.values_list("id", flat=True)
                    )
                    self.queryset = self.queryset.filter(
                        id__in=self.request.session["hlv_selected_ids"]
                    )
        return self.queryset

    def get_context_data(self, **kwargs: Any):
        context = super().get_context_data(**kwargs)
        if not self.search_url:
            self.search_url = self.request.path
        context["view_id"] = self.view_id
        context["search_url"] = self.search_url

        context["action_method"] = self.action_method
        context["actions"] = self.actions
        context["accordian_action"] = self.accordian_action

        context["option_method"] = self.option_method
        context["options"] = self.options
        context["row_attrs"] = self.row_attrs

        context["header_attrs"] = self.header_attrs

        context["show_filter_tags"] = self.show_filter_tags
        context["show_quick_date_filters"] = self.show_quick_date_filters
        if self.show_quick_date_filters:
            context["quick_date_filters"] = get_quick_date_filters(
                self.quick_date_ranges, self.quick_date_fields
            )
        context["bulk_select_option"] = self.bulk_select_option
        context["show_header"] = self.show_header
        context["row_status_class"] = self.row_status_class
        context["sortby_key"] = self.sortby_key
        context["sortby_mapping"] = self.sortby_mapping
        context["selected_instances_key_id"] = self.selected_instances_key_id
        context["row_status_indications"] = self.row_status_indications
        context["saved_filters"] = dedupe_single_value_params(self._saved_filters)
        context["quick_export"] = self.quick_export and has_export_access(
            self.request, self.model
        )
        context["filter_selected"] = self.filter_selected
        context["bulk_update"] = self.bulk_update
        context["model_name"] = self.verbose_name
        context["export_fields"] = self.export_fields
        context["custom_empty_template"] = self.custom_empty_template
        context["records_count_in_tab"] = self.records_count_in_tab
        context["cell_class_method"] = self.cell_class_method
        if not self.verbose_name:
            self.verbose_name = self.model.__class__
        context["stored_filters"] = models.SavedFilter.objects.filter(
            saved_filter_path_query(self.request), created_by=self.request.user
        ).distinct()
        if not self.show_saved_filters:
            context["stored_filters"] = models.SavedFilter.objects.none()

        # Set default pagination if not set
        if not self.records_per_page:
            self.records_per_page = get_pagination()

        # Updating the column_order
        col_order = None
        if self.request:
            col_order = models.ColumnOrder.objects.filter(
                employee=self.request.user.employee_get, path=self.request.path_info
            ).first()
            if col_order:
                order = col_order.column_order
                order_set = set(order)

                col_dict = {col[1]: col for col in self.columns}

                self.columns = [
                    col_dict[name] for name in order if name in col_dict
                ] + [col for col in self.columns if col[1] not in order_set]

        # Add verbose names to fields if possible
        updated_column = []
        get_field = self.model._meta.get_field
        for col in self.columns:
            if isinstance(col, str):
                try:
                    updated_column.append((get_field(col).verbose_name, col))
                except FieldDoesNotExist:
                    updated_column.append(col)
            else:
                updated_column.append(col)

        self.columns = updated_column

        if (
            self.history_tracking
            and issubclass(self.model, HorillaModel)
            and model_has_audit_tracking(self.model)
        ):
            self.columns += [(_("History"), "get_model_history")]
        self.visible_column = list(self.columns)

        hidden_fields = []
        existing_instance = None
        if self.request and self.show_toggle_form:
            existing_instance = models.ToggleColumn.objects.filter(
                user_id=self.request.user, path=self.request.path_info
            ).first()
            if existing_instance:
                hidden_fields = list(existing_instance.excluded_columns or [])

        # Primary (first) column must always remain visible.
        if self.columns:
            primary_name = (
                self.columns[0][1]
                if isinstance(self.columns[0], tuple)
                else self.columns[0]
            )
            hidden_fields = [f for f in hidden_fields if f != primary_name]

        if not self.default_columns:
            self.default_columns = [
                col
                for col in self.columns
                if (col[1] if isinstance(col, tuple) else col) != "get_model_history"
            ]

        if existing_instance:
            self.default_columns = []

        self.toggle_form = ToggleColumnForm(
            self.columns, self.default_columns, hidden_fields, self.toggle_labels
        )

        # Remove hidden columns from visible_column
        hidden_field_names = (
            {
                col[1] if isinstance(col, tuple) else col
                for col in self.columns
                if col[1] in hidden_fields
            }
            if existing_instance
            else {col[1] for col in self.columns if col not in self.default_columns}
        )
        self.visible_column = [
            col
            for col in self.visible_column
            if (col[1] if isinstance(col, tuple) else col) not in hidden_field_names
        ]

        context["columns"] = self.visible_column
        context["export_columns"] = (
            self.visible_column if not self.export_columns else self.export_columns
        )
        context["hidden_columns"] = list(set(self.columns) - set(self.visible_column))
        context["toggle_form"] = self.toggle_form
        context["show_toggle_form"] = self.show_toggle_form

        context["model_label"] = self.model._meta.label_lower if self.model else ""
        if self._saved_filters.get("field"):
            active_group = models.ActiveGroup.objects.filter(
                created_by=self.request.user,
                path=self.request.path,
                group_by_field=self._saved_filters["field"],
            ).first()
            if active_group:
                context["active_target"] = active_group.group_target

        queryset = self.get_queryset()

        if self.show_filter_tags:
            data_dict = parse_qs(self._saved_filters.urlencode())
            data_dict = {
                key: list(dict.fromkeys(values)) for key, values in data_dict.items()
            }
            data_dict = get_key_instances(
                self.model, data_dict, filter_class=self.filter_class
            )
            remove_keys = set(
                # nested_fields gets its own "Grouped by: X > Y" line instead of the generic filter-tag rendering.
                # open_tab only controls which tab opens on load; it's not a real filter.
                ["filter_applied", "nav_url", "referrer", "nested_fields", "open_tab"]
                + self.filter_keys_to_remove
            )

            keys_to_remove = [key for key in data_dict if key in remove_keys]

            for key in remove_keys:
                data_dict.pop(key, None)

            for key, hidden in self.hidden_filter_tag_values.items():
                if data_dict.get(key) == [str(hidden)]:
                    data_dict.pop(key)

            data_dict, tag_labels, tag_extras = humanize_filter_tags(
                data_dict, self.filter_class
            )
            context["filter_dict"] = data_dict
            context["filter_tag_labels"] = tag_labels
            context["filter_tag_extras"] = tag_extras
            context["keys_to_remove"] = keys_to_remove

        request = self.request
        is_first_sort = False
        query_dict = self.request.GET
        if (
            not request.GET.get(self.sortby_key)
            and not self._saved_filters.get(self.sortby_key)
        ) or (
            not request.GET.get(self.sortby_key)
            and self._saved_filters.get(self.sortby_key)
        ):
            is_first_sort = True
            query_dict = self._saved_filters

        if query_dict.get(self.sortby_key):
            queryset = sortby(
                query_dict,
                queryset,
                self.sortby_key,
                is_first_sort=is_first_sort,
                declared=view_sort_fields(self),
            )

        nested_fields = list(
            dict.fromkeys(f for f in self._saved_filters.getlist("nested_fields") if f)
        )
        if nested_fields and request and request.session.session_key:
            CACHE.set(
                nested_group_by_cache_key(request.session.session_key, request.path),
                nested_fields,
                SESSION_CACHE_TIMEOUT,
            )
        group_field = self._saved_filters.get("field")
        if isinstance(queryset, list) and (nested_fields or group_field):
            # sortby() returns a plain sorted list, but group-by needs a real QuerySet; rebuild one preserving this row order via Case/When.
            pk_order = [obj.pk for obj in queryset]
            if pk_order:
                preserve_order = Case(
                    *[When(pk=pk, then=pos) for pos, pk in enumerate(pk_order)]
                )
                queryset = self.model.objects.filter(pk__in=pk_order).order_by(
                    preserve_order
                )
            else:
                queryset = self.model.objects.none()

        if request and len(nested_fields) >= 1:
            self.template_name = "generic/nested_group_by_table.html"
            # Skip flat list pagination; the nested engine paginates top-level groupers itself.
            # The toolbar's "Select (N)" still counts every record the filter matches.
            context["grouped_select_total"] = queryset.count()
            context["queryset"] = queryset[:1]
            try:
                context["nested_groups"] = nested_group_by_queryset(
                    queryset,
                    nested_fields,
                    self._saved_filters.get("page"),
                    "page",
                    records_per_page=10,
                )
                context["nested_fields_active"] = HorillaNavView._resolve_field_labels(
                    nested_fields, self.model, self.model._meta.get_field
                )
                context["nested_group_by_fields"] = (
                    HorillaNavView._resolve_field_labels(
                        self.nested_group_by_fields,
                        self.model,
                        self.model._meta.get_field,
                    )
                )
            except Exception:
                self.template_name = "generic/horilla_list_table.html"
                context["queryset"] = paginator_qry(
                    queryset, self._saved_filters.get("page"), self.records_per_page
                )
        elif request and group_field:
            field = group_field
            self.template_name = (
                self.group_by_template_name or "generic/group_by_table.html"
            )
            # group_by paginates groupers itself; keep a tiny queryset so bulk-select chrome (`queryset|length`) still works.
            context["grouped_select_total"] = queryset.count()
            context["queryset"] = queryset[:1]
            try:
                context["groups"] = group_by_queryset(
                    queryset,
                    field,
                    self._saved_filters.get("page"),
                    "page",
                    records_per_page=10,
                    declared=(field,),
                )
            except Exception:
                self.template_name = "generic/horilla_list_table.html"
                context["queryset"] = paginator_qry(
                    queryset, self._saved_filters.get("page"), self.records_per_page
                )
        else:
            context["queryset"] = paginator_qry(
                queryset, self._saved_filters.get("page"), self.records_per_page
            )

        page_object_list = getattr(
            context["queryset"], "object_list", context["queryset"]
        )
        grouped = context.get("nested_groups", context.get("groups"))
        ordered_ids = []
        try:
            if grouped is not None:
                pending = list(reversed(grouped.object_list))
                while pending:
                    group = pending.pop()
                    if group.get("children"):
                        pending.extend(reversed(group["children"]))
                    elif group.get("list") is not None:
                        ordered_ids.extend(
                            str(instance.pk) for instance in group["list"].object_list
                        )
            elif hasattr(page_object_list, "values_list"):
                ordered_ids = [
                    str(pk) for pk in page_object_list.values_list("pk", flat=True)
                ]
            else:
                ordered_ids = [str(instance.pk) for instance in page_object_list]
        except Exception:
            pass

        # Only write to the session when changed, to avoid concurrent polls hitting SQLite "database is locked".
        session_key = self.ordered_ids_key
        if self.request.session.get(session_key) != ordered_ids:
            self.request.session[session_key] = ordered_ids

        # CACHE.get(self.request.session.session_key + "cbv")[HorillaListView] = context
        export_query = {"model": f"{self.model.__module__}.{self.model.__name__}"}
        export_token = self.export_token()
        if export_token:
            export_query["scope"] = export_token
        self.export_path = (
            reverse("export-list", kwargs={"short_id": self.view_id})
            + "?"
            + urlencode(export_query)
        )
        context["export_path"] = self.export_path

        # Fixed routes serve these on any worker (see list_view_route); a class that cannot
        # be found by name still gets a route kept in this worker's memory.
        token = self.route_token()
        if self.import_fields:
            if token:
                get_import_sheet_path = f"get-import-sheet-{token}/"
                post_import_sheet_path = f"post-import-sheet-{token}/"
            else:
                session_key = session_route_key(self.request)
                get_import_sheet_path = (
                    f"get-import-sheet-{self.view_id}-{session_key}/"
                )
                post_import_sheet_path = (
                    f"post-import-sheet-{self.view_id}-{session_key}/"
                )
                register_dynamic_url(get_import_sheet_path, self.serve_import_sheet)
                register_dynamic_url(post_import_sheet_path, self.import_records)

            context["get_import_sheet_path"] = get_import_sheet_path
            context["post_import_sheet_path"] = post_import_sheet_path
        context["import_fields"] = self.import_fields
        if self.bulk_update_fields and self.bulk_update_accessibility():
            if token:
                get_bulk_path = f"get-bulk-update-{token}/"
                post_bulk_path = f"post-bulk-update-{token}/"
            else:
                session_key = session_route_key(self.request)
                get_bulk_path = f"get-bulk-update-{self.view_id}-{session_key}/"
                post_bulk_path = f"post-bulk-update-{self.view_id}-{session_key}/"
                register_dynamic_url(get_bulk_path, self.serve_bulk_form)
                register_dynamic_url(post_bulk_path, self.handle_bulk_submission)
            self.post_bulk_path = post_bulk_path
            context["bulk_update_fields"] = self.bulk_update_fields
            context["bulk_path"] = get_bulk_path
        context["export_formats"] = self.export_formats
        context["import_help"] = self.import_help
        context["import_accessibility"] = self.import_accessibility()
        return context

    def handler_permission(self, handler) -> str:
        """The permission a bulk update or an import of this list asks for."""
        action = (
            "change"
            if handler in ("serve_bulk_form", "handle_bulk_submission")
            else "add"
        )
        return f"{self.model._meta.app_label}.{action}_{self.model.__name__.lower()}"

    def work_where_allowed(self, handler):
        """Leave out the companies in which the caller does not hold the permission the
        request is let in by. Without the permission the list has a rule of its own."""
        permission = self.handler_permission(handler)
        if self.request.user.has_perm(permission):
            work_where_held(self.request.user, permission)

    def bulk_update_accessibility(self) -> bool:
        """
        Accessibility method for bulk update
        """
        return self.request.user.has_perm(
            f"{self.model._meta.app_label}.change_{self.model.__name__.lower()}"
        )

    def import_accessibility(self) -> bool:
        """
        Accessibility method for bulk importz
        """
        return self.request.user.has_perm(
            f"{self.model._meta.app_label}.add_{self.model.__name__.lower()}"
        )

    def serve_bulk_form(self, request: HttpRequest) -> HttpResponse:
        """
        Bulk form serve method
        """

        if not self.bulk_update_accessibility():
            return HttpResponse("You don't have permission")
        self.work_where_allowed("serve_bulk_form")
        ids = eval_validate(request.POST.get("instance_ids", "[]"))
        form = self.get_bulk_form()
        form.verbose_name = form.verbose_name + f" ({len((ids))} {_('Records')})"
        return render(
            request,
            self.bulk_template,
            {"form": form, "post_bulk_path": self.post_bulk_path, "instance_ids": ids},
        )

    def handle_bulk_submission(self, request: HttpRequest) -> HttpRequest:
        """
        This method to handle bulk update form submission
        """
        if not self.bulk_update_accessibility():
            return HttpResponse("You don't have permission")
        self.work_where_allowed("handle_bulk_submission")

        instance_ids = request.POST.get("instance_ids", "[]")
        instance_ids = self.bulk_scoped_ids(eval_validate(instance_ids))
        reload_state = self.bulk_reload_state(instance_ids)
        form = self.bulk_form_class(
            request.POST,
            request.FILES,
            root_model=self.model,
            bulk_update_fields=self.bulk_update_fields,
            ids=instance_ids,
            required_fields=self.bulk_update_required_fields,
        )
        if instance_ids and form.is_valid():
            form.save()
            messages.success(request, _("Selected Records updated"))

            script_id = get_short_uuid(length=3, prefix="bulk")
            return HttpResponse(
                f"""
                <script id="{script_id}">
                    $("#{script_id}").closest(".oh-modal--show").removeClass("oh-modal--show");
                    $("#{self.selected_instances_key_id}").attr("data-ids", "[]");
                    if (typeof clearSelectionsOnTabSwitch === "function") {{
                        // Reset the checkboxes and Unselect/Update/Select buttons
                        // now; the reload below only lands once the lists re-render.
                        clearSelectionsOnTabSwitch("{self.view_id}");
                    }}
                    {self.bulk_reload_script(request, instance_ids, reload_state)}
                    $("#reloadMessagesButton").click()
                </script>
                """
            )
        if not instance_ids:
            messages.info(request, _("No records selected"))
        # Same title as the form first opened with, and keep the selection.
        form.verbose_name = form.verbose_name + f" ({len(instance_ids)} {_('Records')})"
        return render(
            request,
            self.bulk_template,
            {
                "form": form,
                "post_bulk_path": self.post_bulk_path,
                "instance_ids": instance_ids,
            },
        )

    def bulk_scoped_ids(self, instance_ids):
        """
        The posted ids this view would list for the caller.

        The ids come from the browser, so they are not trusted to be rows the
        caller may change: they are intersected with the view's own queryset
        (its scoping, without the search filters that happen to be saved).
        """
        if not isinstance(instance_ids, (list, tuple)) or not instance_ids:
            return []
        saved_queryset = self.queryset
        had_filter = "filter_class" in self.__dict__
        saved_filter = self.__dict__.get("filter_class")
        self.queryset = None
        self.filter_class = None
        try:
            scoped = self.get_queryset()
            return list(scoped.filter(pk__in=instance_ids).values_list("pk", flat=True))
        except Exception:
            logger.exception("bulk update: could not scope the posted ids")
            return []
        finally:
            self.queryset = saved_queryset
            if had_filter:
                self.filter_class = saved_filter
            else:
                del self.filter_class

    def bulk_reload_state(self, instance_ids):
        """
        Snapshot taken before a bulk update is applied, handed to
        bulk_reload_script afterwards. Override when the script needs to know
        what the records looked like before they were changed.
        """
        return None

    def bulk_reload_script(self, request, instance_ids, reload_state) -> str:
        """
        JS run once a bulk update is saved, to refresh what is on screen.
        Reloads every list on the page by default; override to reload only
        the lists the update touched when reloading them all is costly.
        """
        return '$(".reload-record").click()'

    def get_bulk_form(self):
        """
        Bulk from generating method
        """
        # Bulk update feature
        return self.bulk_form_class(
            root_model=self.model,
            bulk_update_fields=self.bulk_update_fields,
            required_fields=self.bulk_update_required_fields,
        )

    def serve_import_sheet(self, request, *args, **kwargs):
        """
        Method to serve bulk import sheet
        """
        if not self.import_accessibility():
            messages.info(request, _("You don't have permission"))
            return HorillaFormView.HttpResponse()
        self.work_where_allowed("serve_import_sheet")
        ids = eval_validate(request.POST["selected_ids"])

        wb = generate_import_excel(
            self.model,
            self.import_fields,
            reference_field=self.update_reference,
            import_mapping=self.import_related_column_export_mapping,
            queryset=self.model.objects.filter(id__in=ids),
        )

        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        filename = f"{self.import_file_name}.xlsx"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        wb.save(response)
        return response

    def import_records(self, request, *args, **kwargs):
        """
        Method to import records
        """
        try:
            if not self.import_accessibility():
                messages.info(request, _("You don't have permission"))
                return HorillaFormView.HttpResponse()
            self.work_where_allowed("import_records")
            field_column_mapping = {
                field: get_verbose_name_from_field_path(
                    self.model, field, self.import_related_model_column_mapping
                )
                for field in self.import_fields
            }
            update_reference = f"{get_verbose_name_from_field_path(self.model, self.update_reference, self.import_related_model_column_mapping)} | Reference"
            update_reference_key = f"{self.update_reference}_import_reference"
            field_column_mapping[f"{self.update_reference}_import_reference"] = (
                update_reference
            )

            excel_file = request.FILES.get("file")
            if not excel_file:
                return JsonResponse({"error": "No file uploaded"}, status=400)

            df = read_sheet(excel_file, is_csv=False)

            serialized = []
            field_column_mapping_values = {}
            for _index, row in df.iterrows():
                record = {}
                for model_field, excel_col in field_column_mapping.items():
                    if excel_col in row:
                        value = row[excel_col]
                        if model_field in (
                            list(self.primary_key_mapping.keys())
                            + list(self.import_related_model_column_mapping.keys())
                        ) and not pd.isna(value):
                            field_column_mapping_values[model_field] = (
                                field_column_mapping_values.get(
                                    model_field, set({})
                                ).union({value})
                            )
                        if pd.isna(value):
                            value = None
                        if isinstance(value, str):
                            value = value.strip()
                        parts = model_field.split("__")
                        current = record
                        for part in parts[:-1]:
                            current = current.setdefault(part, {})
                        if isinstance(value, float) and value.is_integer():
                            value = int(value)
                        current[parts[-1]] = value
                serialized.append(record)
            with_ref, without_ref = split_by_import_reference(serialized)

            error_records = []

            error_records = []
            pk_values_mapping = {}
            fk_values_mapping = {}

            for mapping, values in field_column_mapping_values.items():
                related_model = self.import_related_model_column_mapping[mapping]
                if mapping in self.primary_key_mapping:
                    field = self.primary_key_mapping[mapping]
                    if hasattr(related_model.objects, "entire"):
                        existing_objects = (
                            related_model.objects.entire()
                            .filter(**{f"{field}__in": list(values)})
                            .only("pk", field)
                        )
                    else:
                        existing_objects = related_model.objects.filter(
                            **{f"{field}__in": list(values)}
                        ).only("pk", field)

                    existing_values = existing_objects.annotate(
                        field_as_str=Cast(F(field), CharField())
                    ).values_list("field_as_str", flat=True)

                    to_create = [
                        related_model(**{field: value})
                        for value in values
                        if str(value) not in existing_values
                    ]

                    if to_create:
                        pre_generic_import.send(
                            sender=related_model,
                            records=to_create,
                            view=self,
                        )
                        related_model.objects.bulk_create(to_create)
                        post_generic_import.send(
                            sender=related_model,
                            records=to_create,
                            view=self,
                        )
                    pk_values_mapping[mapping] = pk_values_mapping.get(
                        mapping, []
                    ) + list(existing_objects)
                elif mapping in self.fk_mapping:
                    field = self.fk_mapping[mapping]
                    related_model = self.import_related_model_column_mapping[mapping]
                    existing_objects = related_model.objects.filter(
                        **{f"{field}__in": list(values)}
                    ).only("pk", field)
                    existing_values = existing_objects.values_list(field, flat=True)
                    to_create = [
                        related_model(**{field: value})
                        for value in values
                        if value not in existing_values
                    ]
                    if to_create:
                        pre_generic_import.send(
                            sender=related_model,
                            records=to_create,
                            view=self,
                        )
                        related_model.objects.bulk_create(to_create)
                        post_generic_import.send(
                            sender=related_model,
                            records=to_create,
                            view=self,
                        )
                    fk_values_mapping[mapping] = fk_values_mapping.get(
                        mapping, []
                    ) + list(existing_objects)
            if without_ref:
                with transaction.atomic():
                    records_to_import = []
                    for record in without_ref:
                        try:
                            for reverse_field in (
                                list(self.reverse_model_relation_to_base_model.keys())
                                + self.fk_o2o_field_in_base_model
                            ):
                                if reverse_field in list(
                                    self.primary_key_mapping.keys()
                                ) + list(
                                    self.reverse_model_relation_to_base_model.keys()
                                ):
                                    result = assign_related(
                                        record,
                                        reverse_field,
                                        pk_values_mapping,
                                        self.primary_key_mapping,
                                    )
                                    record[reverse_field] = result
                                elif reverse_field in self.fk_mapping:
                                    record.update(
                                        {
                                            reverse_field: data
                                            for data in fk_values_mapping[reverse_field]
                                            if getattr(
                                                data,
                                                self.fk_mapping[reverse_field],
                                                None,
                                            )
                                            == record[reverse_field]
                                        }
                                    )
                            records_to_import.append(record)

                        except Exception as e:
                            error_records.append(
                                {
                                    "record": record.get(next(iter(record)), "Unknown"),
                                    "error": str(e),
                                }
                            )
                    bulk_base_fk_grouping = {}
                    bulk_create_reverse_related_grouping = {}
                    bulk_create_base_grouping = []
                    items = []

                    related_fields = list(
                        self.reverse_model_relation_to_base_model.keys()
                    )
                    fk_fields = self.fk_o2o_field_in_base_model

                    for record in records_to_import:
                        if record.get(update_reference_key):
                            del record[update_reference_key]
                        instance_record = record.copy()
                        if update_reference_key in instance_record:
                            del instance_record[update_reference_key]
                        for relation in related_fields:
                            if relation in instance_record:
                                del instance_record[relation]
                        for fk_field in self.fk_o2o_field_in_base_model:
                            if (
                                fk_field in instance_record
                                and fk_field not in self.fk_mapping
                            ):
                                del instance_record[fk_field]

                        instance = self.model(**instance_record)
                        for relation in related_fields:
                            related_record = record[relation]
                            related_record[
                                self.reverse_model_relation_to_base_model[relation]
                            ] = instance
                            related_instance = self.import_related_model_column_mapping[
                                relation
                            ](**related_record)
                            bulk_create_reverse_related_grouping[relation] = (
                                bulk_create_reverse_related_grouping.get(relation, [])
                                + [related_instance]
                            )

                        for fk_field in fk_fields:
                            fk_record = record[fk_field]
                            if isinstance(fk_record, dict):
                                fk_instance = self.import_related_model_column_mapping[
                                    fk_field
                                ](**fk_record)
                            else:
                                fk_instance = fk_record
                            bulk_base_fk_grouping[fk_field] = bulk_base_fk_grouping.get(
                                fk_field, []
                            ) + [fk_instance]
                            setattr(instance, fk_field, fk_instance)

                        bulk_create_base_grouping.append(instance)

                    for fk_field in self.fk_o2o_field_in_base_model:
                        if fk_field not in self.fk_mapping:
                            for relation, items in bulk_base_fk_grouping.items():
                                pre_generic_import.send(
                                    sender=self.import_related_model_column_mapping[
                                        fk_field
                                    ],
                                    records=items,
                                    view=self,
                                )

                                if relation not in self.fk_mapping:
                                    pre_generic_import.send(
                                        sender=self.import_related_model_column_mapping[
                                            fk_field
                                        ],
                                        records=items,
                                        view=self,
                                    )
                                    self.import_related_model_column_mapping[
                                        fk_field
                                    ].objects.bulk_create(items)
                                    post_generic_import.send(
                                        sender=self.import_related_model_column_mapping[
                                            fk_field
                                        ],
                                        records=items,
                                        view=self,
                                    )

                    if not items:
                        items = bulk_create_base_grouping
                    pre_generic_import.send(
                        sender=self.model,
                        records=items,
                        view=self,
                    )

                    self.model.objects.bulk_create(bulk_create_base_grouping)

                    post_generic_import.send(
                        sender=self.model,
                        records=items,
                        view=self,
                    )
                    for related, items in bulk_create_reverse_related_grouping.items():
                        pre_generic_import.send(
                            sender=self.import_related_model_column_mapping[related],
                            records=items,
                            view=self,
                        )
                        self.import_related_model_column_mapping[
                            related
                        ].objects.bulk_create(items)
                        post_generic_import.send(
                            sender=self.import_related_model_column_mapping[related],
                            records=items,
                            view=self,
                        )
            if with_ref:
                base_instance_ids = [item["id_import_reference"] for item in with_ref]
                fields = (
                    list(self.reverse_model_relation_to_base_model)
                    + ["pk"]
                    + self.fk_o2o_field_in_base_model
                )
                mapped_ids_queryset = (
                    self.model.objects.filter(pk__in=base_instance_ids)
                    .only(*fields)
                    .values(*fields)
                )
                mapped_ids_with_reverse = {
                    item["pk"]: {
                        key: item[key]
                        for key in list(
                            self.reverse_model_relation_to_base_model.keys()
                        )
                        + self.fk_o2o_field_in_base_model
                        if key not in self.fk_mapping
                    }
                    for item in mapped_ids_queryset
                }
                field_to_update_o2o = {}
                o2o_to_create = []
                o2o_create_base_mapping = {}
                with transaction.atomic():
                    records_to_update = []
                    for record in with_ref:
                        try:
                            for reverse_field in (
                                list(self.reverse_model_relation_to_base_model.keys())
                                + self.fk_o2o_field_in_base_model
                            ):
                                if reverse_field in list(
                                    self.primary_key_mapping.keys()
                                ) + list(
                                    self.reverse_model_relation_to_base_model.keys()
                                ):
                                    result = assign_related(
                                        record,
                                        reverse_field,
                                        pk_values_mapping,
                                        self.primary_key_mapping,
                                    )
                                    if list(result.keys())[0] not in self.fk_mapping:
                                        if (
                                            reverse_field
                                            in self.fk_o2o_field_in_base_model
                                        ):
                                            result["main_instance_id"] = record[
                                                "id_import_reference"
                                            ]
                                        record[reverse_field] = result
                                    else:
                                        record[list(result.keys())[0]] = list(
                                            result.values()
                                        )[0]
                                elif reverse_field in self.fk_mapping:
                                    record.update(
                                        {
                                            reverse_field: data
                                            for data in fk_values_mapping[reverse_field]
                                            if getattr(
                                                data,
                                                self.fk_mapping[reverse_field],
                                                None,
                                            )
                                            == record[reverse_field]
                                        }
                                    )
                            records_to_update.append(record)

                        except Exception as e:
                            logger.error(traceback.format_exc())
                            error_records.append(
                                {
                                    "record": record[list(record.keys())[0]],
                                    "error": str(e),
                                }
                            )
                    bulk_base_fk_grouping = {}
                    bulk_update_reverse_related_grouping = {}
                    bulk_create_from_update_reverse_related_grouping = {}
                    bulk_update_base_grouping = []

                    related_fields = list(
                        self.reverse_model_relation_to_base_model.keys()
                    )
                    fk_fields = self.fk_o2o_field_in_base_model
                    related_update_fields = {}
                    for record in records_to_update:
                        instance_record = record.copy()
                        for relation in related_fields:
                            if relation in instance_record:
                                del instance_record[relation]
                        for fk_field in self.fk_o2o_field_in_base_model:
                            if (
                                fk_field in instance_record
                                and fk_field not in self.fk_mapping
                            ):
                                del instance_record[fk_field]

                        instance_record["id"] = instance_record["id_import_reference"]
                        instance_record["pk"] = instance_record["id_import_reference"]
                        del instance_record["id_import_reference"]
                        instance = self.model(**instance_record)
                        for relation in related_fields:
                            related_update_fields[relation] = record[relation].keys()

                        for relation in related_fields:
                            related_record = record[relation]
                            related_record[
                                self.reverse_model_relation_to_base_model[relation]
                            ] = instance
                            related_record["id"] = mapped_ids_with_reverse[instance.id][
                                relation
                            ]
                            related_record["pk"] = mapped_ids_with_reverse[instance.id][
                                relation
                            ]
                            related_instance = self.import_related_model_column_mapping[
                                relation
                            ](**related_record)
                            if related_instance.pk is not None:
                                bulk_update_reverse_related_grouping[relation] = (
                                    bulk_update_reverse_related_grouping.get(
                                        relation, []
                                    )
                                    + [related_instance]
                                )
                            else:
                                bulk_create_from_update_reverse_related_grouping[
                                    relation
                                ] = bulk_update_reverse_related_grouping.get(
                                    relation, []
                                ) + [
                                    related_instance
                                ]

                        for fk_field in fk_fields:
                            if fk_field not in self.fk_mapping:
                                fk_record = record[fk_field]
                                pk = mapped_ids_with_reverse[
                                    fk_record["main_instance_id"]
                                ][fk_field]
                                del fk_record["main_instance_id"]
                                if pk is None:
                                    fk_record[
                                        self.o2o_related_name_mapping[fk_field]
                                    ] = self.model(pk=pk, id=pk)
                                    o2o_related_instance = (
                                        self.import_related_model_column_mapping[
                                            fk_field
                                        ](**fk_record)
                                    )
                                    setattr(instance, fk_field, o2o_related_instance)
                                    o2o_to_create.append(o2o_related_instance)
                                    continue
                                fk_record["pk"] = pk
                                fk_record["id"] = pk
                                if fk_field not in field_to_update_o2o:
                                    field_to_update_o2o[fk_field] = list(
                                        fk_record.keys()
                                    )
                                fk_instance = self.import_related_model_column_mapping[
                                    fk_field
                                ](**fk_record)
                                bulk_base_fk_grouping[fk_field] = (
                                    bulk_base_fk_grouping.get(fk_field, [])
                                    + [fk_instance]
                                )
                                setattr(instance, fk_field, fk_instance)
                        bulk_update_base_grouping.append(instance)
            if with_ref and bulk_update_base_grouping:
                for o2o_field, records in bulk_base_fk_grouping.items():
                    field_to_update_o2o = [
                        field
                        for field in field_to_update_o2o[o2o_field]
                        if field not in ["pk", "id"]
                    ]
                    related_model = self.import_related_model_column_mapping[o2o_field]
                    pre_generic_import.send(
                        sender=related_model,
                        records=records,
                        view=self,
                    )
                    if not self.individual_update:
                        related_model.objects.bulk_update(
                            records,
                            field_to_update_o2o,
                        )
                        if o2o_to_create:
                            pre_generic_import.send(
                                sender=related_model,
                                records=o2o_to_create,
                                view=self,
                            )
                            related_model.objects.bulk_create(o2o_to_create)
                            post_generic_import.send(
                                sender=related_model,
                                records=o2o_to_create,
                                view=self,
                            )
                    else:
                        if o2o_to_create:
                            pre_generic_import.send(
                                sender=related_model,
                                records=o2o_to_create,
                                view=self,
                            )
                            related_model.objects.bulk_create(o2o_to_create)
                            post_generic_import.send(
                                sender=related_model,
                                records=o2o_to_create,
                                view=self,
                            )
                        for o2o_instance in records:
                            related_model.objects.update_or_create(
                                id=o2o_instance.id,
                                defaults={
                                    field: getattr(o2o_instance, field)
                                    for field in field_to_update_o2o
                                },
                            )
                    post_generic_import.send(
                        sender=related_model,
                        records=records,
                        view=self,
                    )
                field_to_update = [
                    key for key in instance_record.keys() if key not in ["id", "pk"]
                ] + [key for key in self.o2o_related_name_mapping]
                pre_generic_import.send(
                    sender=self.model,
                    records=bulk_update_base_grouping,
                    view=self,
                )
                if not self.individual_update:
                    self.model.objects.bulk_update(
                        bulk_update_base_grouping, field_to_update
                    )
                else:
                    for model_obj in bulk_update_base_grouping:
                        self.model.objects.update_or_create(
                            id=model_obj.id,
                            defaults={
                                field: getattr(model_obj, field)
                                for field in field_to_update
                            },
                        )
                post_generic_import.send(
                    sender=self.model,
                    records=bulk_update_base_grouping,
                    view=self,
                )

            if with_ref and related_update_fields:
                for field in related_fields:
                    related_model = self.import_related_model_column_mapping[field]
                    if field in bulk_update_reverse_related_grouping:
                        update_fields = [
                            key
                            for key in related_update_fields[field]
                            if key not in ["id", "pk"]
                        ]
                        pre_generic_import.send(
                            sender=related_model,
                            records=bulk_update_reverse_related_grouping[field],
                            view=self,
                        )
                        if not self.individual_update:
                            related_model.objects.bulk_update(
                                bulk_update_reverse_related_grouping[field],
                                update_fields,
                            )
                        else:
                            for (
                                reverse_related_obj
                            ) in bulk_update_reverse_related_grouping[field]:
                                related_model.objects.update_or_create(
                                    id=reverse_related_obj.id,
                                    defaults={
                                        field: getattr(reverse_related_obj, field)
                                        for field in update_fields
                                    },
                                )
                        post_generic_import.send(
                            sender=related_model,
                            records=bulk_update_reverse_related_grouping[field],
                            view=self,
                        )

                    elif field in bulk_create_from_update_reverse_related_grouping:
                        update_fields = [
                            key
                            for key in related_update_fields[field]
                            if key not in ["id", "pk"]
                        ]
                        pre_generic_import.send(
                            sender=related_model,
                            records=bulk_create_from_update_reverse_related_grouping[
                                field
                            ],
                            view=self,
                        )
                        if not self.individual_update:
                            related_model.objects.bulk_create(
                                bulk_create_from_update_reverse_related_grouping[field]
                            )
                        else:
                            for (
                                reverse_related_obj
                            ) in bulk_create_from_update_reverse_related_grouping[
                                field
                            ]:
                                # reverse_related_obj.save()
                                related_model.objects.update_or_create(
                                    id=reverse_related_obj.id,
                                    defaults={
                                        field: getattr(reverse_related_obj, field)
                                        for field in update_fields
                                    },
                                )
                        post_generic_import.send(
                            sender=related_model,
                            records=bulk_create_from_update_reverse_related_grouping[
                                field
                            ],
                            view=self,
                        )
            status = "Success"
            if error_records:
                status = "Error Found"

            return render(
                request,
                "cbv/import_response.html",
                context={
                    "view_id": self.view_id,
                    "status": status,
                    "imported": len(without_ref),
                    "updated": len(with_ref),
                    "errors": error_records[:10],  # Optional: truncate if too large
                    "total_errors": error_records,  # Optional: truncate if too large
                    "more_error": len(error_records) > 10,
                },
            )
        except UploadRefused as refused:
            traceback_message, error = "", refused
        except Exception as e:
            traceback_message = traceback.format_exc()
            error = e
        return render(
            request,
            "cbv/import_response.html",
            context={
                "view_id": self.view_id,
                "status": "Error Found",
                "imported": 0,
                "updated": 0,
                "errors": 0,  # Optional: truncate if too large
                "error_message": error,  # Optional: truncate if too large
                "traceback_message": traceback_message,  # Optional: truncate if too large
            },
        )

    def select_all(self, *args, **kwargs):
        """
        Select all method
        """
        return json.dumps(list(self.get_queryset().values_list("id", flat=True)))


class HorillaSectionView(TemplateView):
    """
    Horilla Template View
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        request = getattr(_thread_locals, "request", None)
        self.request = request
        # update_initial_cache(request, CACHE, HorillaListView)

    nav_url: str = ""
    view_url: str = ""

    # view container id is used to wrap the component view with th id
    view_container_id: str = ""

    script_static_paths: list = []
    style_static_paths: list = []

    template_name = "generic/horilla_section.html"

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        context["nav_url"] = self.nav_url
        context["view_url"] = self.view_url
        context["view_container_id"] = self.view_container_id
        context["script_static_paths"] = self.script_static_paths
        context["style_static_paths"] = self.style_static_paths
        return context

    @classmethod
    def as_view(cls, **initkwargs):
        def view(request, *args, **kwargs):
            # Inject URL params into initkwargs
            initkwargs_with_url = {**initkwargs, **kwargs}
            self = cls(**initkwargs_with_url)
            self.request = request
            self.args = args
            self.kwargs = kwargs
            return self.dispatch(request, *args, **kwargs)

        return view


@method_decorator(hx_request_required, name="dispatch")
class HorillaDetailedView(DetailView):
    """
    HorillDetailedView
    """

    title = _("Detailed View")
    template_name = "generic/horilla_detailed_view.html"
    header: dict = {
        "title": "Horilla",
        "subtitle": "Horilla Detailed View",
        "avatar": "",
    }
    body: list = []

    action_method: list = []
    actions: list = []
    cols: dict = {}
    instance = None
    empty_template = None
    detail_note_method: str = ""

    # Opt-in: pin the title row and the action row, and give the body between
    # them a bounded height instead of letting the whole dialog scroll. Off by
    # default so every existing Detail View keeps the whole dialog as one
    # scroller; a view whose body is long or interactive (a table plus a form,
    # say) turns it on so its actions stay reachable and the title stays in
    # view.
    #
    # A view that sets this is expected to have ONE body block, and that block
    # scrolls itself -- the body area is deliberately not a scroller, so the
    # scrollbar sits beside the content that actually moves rather than running
    # a full-height track past whatever the block pins at its own top.
    sticky_chrome: bool = False

    # Set on a subclass to self-register as the related-object-link target for `model` (see related_link_registry.py).
    detail_view_url_name = None
    detail_view_permission = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if getattr(cls, "model", None) and cls.detail_view_url_name:
            register_detail_view(
                cls.model,
                url_name=cls.detail_view_url_name,
                permission=cls.detail_view_permission,
            )

    ids_key: str = "instance_ids"

    def get_object(self, queryset=None):
        try:
            self.instance = super().get_object(queryset)
        except Exception as e:
            logger.error(f"Error getting object: {e}")
        return self.instance

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        if not self.instance and self.empty_template:
            return render(request, self.empty_template, context=self.get_context_data())
        elif not self.instance:
            messages.info(request, _("No record found..."))
            return HorillaRedirect(request)
        return response

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.ordered_ids_key = f"ordered_ids_{self.model.__name__.lower()}"
        request = getattr(_thread_locals, "request", None)
        self.request = request
        # update_initial_cache(request, CACHE, HorillaDetailedView)

        # Add verbose names to fields if possible
        updated_body = []
        get_field = self.model()._meta.get_field
        for body in self.body:
            if isinstance(body, str):
                try:
                    updated_body.append((get_field(body).verbose_name, body))
                except FieldDoesNotExist:
                    updated_body.append(body)
            else:
                updated_body.append(body)

        self.body = updated_body

    def get_context_data(self, **kwargs: Any):
        context = super().get_context_data(**kwargs)
        obj = context.get("object")

        if not obj:
            return context

        pk = obj.pk
        instance_ids = []
        if self.request.GET.get(RELATED_VIEW_PARAM) != "1":
            # Skip list-driven Previous/Next when opened via a related-object link (related_link_registry.py).
            instance_ids = self.request.session.get(self.ordered_ids_key, [])
        url_info = resolve(self.request.path)
        url_name = url_info.url_name
        key = next(iter(url_info.kwargs), "pk")

        context["instance"] = obj
        context["title"] = self.title
        context["header"] = self.header
        context["body"] = self.body
        context["actions"] = self.actions
        context["action_method"] = self.action_method
        context["cols"] = self.cols
        context["sticky_chrome"] = self.sticky_chrome
        context["detail_note_method"] = self.detail_note_method

        if instance_ids:
            prev_id, next_id = closest_numbers(instance_ids, pk)
            context.update(
                {
                    "instance_ids": str(instance_ids),
                    "ids_key": self.ids_key,
                    "next_url": reverse(url_name, kwargs={key: next_id}),
                    "previous_url": reverse(url_name, kwargs={key: prev_id}),
                }
            )

            # Filter out instance_ids key from GET params
            get_params = self.request.GET.copy()
            get_params.pop(self.ids_key, None)
            context["extra_query"] = get_params.urlencode()
        else:
            context["extra_query"] = ""

        return context


@method_decorator(hx_request_required, name="dispatch")
class HorillaTabView(TemplateView):
    """
    HorillaTabView
    """

    view_id: str = ""
    template_name = "generic/horilla_tabs.html"
    show_filter_tags = False
    # Tabs pass the page they were opened from on as "referrer", which lets a
    # saved filter (and a default one) made in one tab show up in its sibling
    # tabs (see saved_filter_path_query). Right for tabs that are views of the
    # same records; wrong for tabs over different models (e.g. Asset Request
    # and Service Request), whose filters must stay in their own tab.
    share_saved_filters_across_tabs: bool = True

    tabs: list = []

    @classmethod
    def as_view(cls, **initkwargs):
        def view(request, *args, **kwargs):
            # Inject URL params into initkwargs
            initkwargs_with_url = {**initkwargs, **kwargs}
            self = cls(**initkwargs_with_url)
            self.request = request
            self.args = args
            self.kwargs = kwargs
            return self.dispatch(request, *args, **kwargs)

        return view

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        request = getattr(_thread_locals, "request", None)
        self.request = request
        self.query_params = {}
        if not self.view_id:
            self.view_id = get_short_uuid(3, "htv")
        # update_initial_cache(request, CACHE, HorillaTabView)

    def open_tab_index(self, open_tab):
        """
        The 1-based position of the tab ?open_tab= names: its number, or its
        title. A title matches as shown or as written in the code (English),
        ignoring case and spaces at either end, so a link can name the tab in
        any language and keeps working when tabs are added or moved.
        """
        open_tab = open_tab.strip()
        if open_tab.isdigit():
            return int(open_tab)
        wanted = open_tab.casefold()
        if not wanted:
            return None
        for index, tab in enumerate(self.tabs, start=1):
            title = tab.get("title", "")
            with translation.override(None):
                source = str(title)
            if wanted in (str(title).strip().casefold(), source.strip().casefold()):
                return index
        return None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.request.user:
            active_tab = models.ActiveTab.objects.filter(
                created_by=self.request.user, path=self.request.path
            ).first()
            if active_tab:
                context["active_target"] = active_tab.tab_target

        # ?open_tab= forces a tab open on first load, overriding the last-active tab.
        # No tag name in the selector: the tab is a <li> in horilla_tabs.html but a <button> in the theme override.
        index = self.open_tab_index(self.request.GET.get("open_tab", ""))
        if index:
            context["active_target"] = f'[data-target="#{self.view_id}{index}"]'

        # Must be a QueryDict, not a plain dict, or multi-valued params (e.g. nested_fields) collapse to their last value.
        extra_params = self.request.GET.copy()
        # open_tab only controls which tab opens; don't forward it as a filter.
        extra_params.pop("open_tab", None)
        if self.share_saved_filters_across_tabs:
            extra_params["referrer"] = self.request.META.get("HTTP_REFERER", "")
        else:
            extra_params.pop("referrer", None)

        for tab in self.tabs:
            # A tab that already carries exactly the query it should get (e.g.
            # only the filters its own list understands) is left as it is.
            if tab.get("query_scoped"):
                continue
            parsed = urlparse(tab.get("url", ""))
            combined_query = QueryDict(parsed.query, mutable=True)
            for key in extra_params:
                combined_query.setlist(key, extra_params.getlist(key))

            tab["url"] = urlunparse(parsed._replace(query=combined_query.urlencode()))

        context["tabs"] = self.tabs
        context["view_id"] = self.view_id

        # CACHE.get(self.request.session.session_key + "cbv")[HorillaTabView] = context

        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class HorillaTabContentShell(TemplateView):
    """
    Per-tab shell: each tab gets its own Nav plus list container.
    """

    template_name = "generic/horilla_tab_content_shell.html"
    nav_url_name = ""
    container_id = ""
    tabs_root_id = ""
    selected_instances_key_id = "selectedInstances"

    def get_context_data(self, **kwargs: Any):
        context = super().get_context_data(**kwargs)
        context["nav_url_name"] = self.nav_url_name
        context["container_id"] = self.container_id
        context["tabs_root_id"] = self.tabs_root_id
        context["selected_instances_key_id"] = self.selected_instances_key_id
        return context


@method_decorator(hx_request_required, name="dispatch")
class HorillaCardView(DeclaredGroupsMixin, ListView):
    """
    HorillaCardView
    """

    filter_class: FilterSet = None

    view_id: str = None

    template_name = "generic/horilla_card.html"
    context_object_name = "queryset"

    search_url: str = ""

    details: dict = {}
    """
    eg:
    def accessibility(
        request, instance: object = None, user_perms: PermWrapper = [], *args, **kwargs
    )->bool:
        # True if accessible to the action else False
        return True

    actions = [
        {
            "action": "Edit",
            "accessibility": "path_to_your.accessibility", # path to your accessibility method
            "attrs": '''{instance_attributes_called_like_this}''',
        },
        etc..
    ]
    """
    actions: list = []

    card_attrs: str = """"""

    show_filter_tags: bool = True
    show_quick_date_filters: bool = False
    quick_date_ranges: list = QUICK_DATE_RANGES
    quick_date_fields: tuple = ("", "", "")
    filter_keys_to_remove: list = []
    # {field: value} pairs not shown as filter tags (still applied), e.g. a default
    hidden_filter_tag_values: dict = {}

    records_per_page: int = 0
    card_status_class: str = """"""
    card_status_indications: list = []
    custom_body_template: str = ""
    custom_empty_template: str = ""
    # True on card views that don't support the grouped-accordion layout; the shared nav's group-by param is then ignored.
    disable_group_by: bool = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        request = getattr(_thread_locals, "request", None)
        self.request = request
        # update_initial_cache(request, CACHE, HorillaCardView)
        self._saved_filters = QueryDict()
        self.ordered_ids_key = f"ordered_ids_{self.model.__name__.lower()}"

        if not self.view_id:
            self.view_id = get_short_uuid(4, prefix="hcv")

    def get_queryset(self):
        if not self.queryset:
            self.queryset = super().get_queryset()
            if self.filter_class:
                query_dict = self.request.GET
                if "filter_applied" in query_dict.keys() or "search" in query_dict:
                    update_saved_filter_cache(self.request, CACHE)
                elif CACHE.get(saved_filter_cache_key(self.request)):
                    query_dict = CACHE.get(saved_filter_cache_key(self.request))[
                        "query_dict"
                    ]

                query_dict = apply_default_saved_filter(
                    self.request, query_dict, self.filter_class
                )
                self._saved_filters = query_dict
                self.request.exclude_filter_form = True
                self.queryset = self.filter_class(
                    query_dict, queryset=self.queryset, request=self.request
                ).qs

        return self.queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        queryset = self.get_queryset()

        context["view_id"] = self.view_id
        context["search_url"] = self.search_url
        context["card_attrs"] = self.card_attrs
        context["actions"] = self.actions
        context["details"] = self.details
        context["show_filter_tags"] = self.show_filter_tags
        context["show_quick_date_filters"] = self.show_quick_date_filters
        if self.show_quick_date_filters:
            context["quick_date_filters"] = get_quick_date_filters(
                self.quick_date_ranges, self.quick_date_fields
            )
        context["card_status_class"] = self.card_status_class
        context["card_status_indications"] = self.card_status_indications
        context["custom_body_template"] = self.custom_body_template
        context["custom_empty_template"] = self.custom_empty_template
        context["saved_filters"] = dedupe_single_value_params(self._saved_filters)

        if self.show_filter_tags:
            data_dict = parse_qs(self._saved_filters.urlencode())
            data_dict = {
                key: list(dict.fromkeys(values)) for key, values in data_dict.items()
            }
            data_dict = get_key_instances(
                self.model, data_dict, filter_class=self.filter_class
            )
            remove_keys = set(
                # nested_fields gets its own "Grouped by: X > Y" line instead of the generic filter-tag rendering.
                # open_tab only controls which tab opens on load; it's not a real filter.
                ["filter_applied", "nav_url", "referrer", "nested_fields", "open_tab"]
                + self.filter_keys_to_remove
            )

            keys_to_remove = [key for key in data_dict if key in remove_keys]

            for key in remove_keys:
                data_dict.pop(key, None)

            for key, hidden in self.hidden_filter_tag_values.items():
                if data_dict.get(key) == [str(hidden)]:
                    data_dict.pop(key)

            data_dict, tag_labels, tag_extras = humanize_filter_tags(
                data_dict, self.filter_class
            )
            context["filter_dict"] = data_dict
            context["filter_tag_labels"] = tag_labels
            context["filter_tag_extras"] = tag_extras
            context["keys_to_remove"] = keys_to_remove

        ordered_ids = list(queryset.values_list("id", flat=True))
        ordered_ids = []
        if self.disable_group_by or not self._saved_filters.get("field"):
            for instance in queryset:
                ordered_ids.append(str(instance.pk))
        self.request.session[self.ordered_ids_key] = ordered_ids

        # CACHE.get(self.request.session.session_key + "cbv")[HorillaCardView] = context
        context["stored_filters"] = models.SavedFilter.objects.filter(
            saved_filter_path_query(self.request), created_by=self.request.user
        ).distinct()

        # Set default pagination if not set
        if not self.records_per_page:
            self.records_per_page = get_pagination(default=50)

        # Group-by accordion support: when a `field` filter is active, build groups
        if not self.disable_group_by and self._saved_filters.get("field"):
            field = self._saved_filters.get("field")
            try:
                context["groups"] = group_by_queryset(
                    queryset,
                    field,
                    self._saved_filters.get("page"),
                    "page",
                    records_per_page=self.records_per_page,
                    declared=(field,),
                )
                context["queryset"] = queryset[:0]  # empty — groups has the data
                context["saved_filters"] = dedupe_single_value_params(
                    self._saved_filters
                )
            except Exception:
                context["queryset"] = paginator_qry(
                    queryset, self.request.GET.get("page"), self.records_per_page
                )
        else:
            context["queryset"] = paginator_qry(
                queryset, self.request.GET.get("page"), self.records_per_page
            )
        return context

    @classmethod
    def as_view(cls, **initkwargs):
        def view(request, *args, **kwargs):
            # Inject URL params into initkwargs
            initkwargs_with_url = {**initkwargs, **kwargs}
            self = cls(**initkwargs_with_url)
            self.request = request
            self.args = args
            self.kwargs = kwargs
            return self.dispatch(request, *args, **kwargs)

        view.view_class = cls
        return view


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class ReloadMessages(TemplateView):
    """
    Reload messages
    """

    template_name = "generic/messages.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        return context


def save(self: forms.ModelForm, commit=True, *args, **kwargs):
    """
    This method is used to super save the form using custom logic
    """
    request = getattr(_thread_locals, "request", None)

    dynamic_field = request.GET["dynamic_field"]
    response = None
    if commit:
        response = super(type(self), self).save(*args, **kwargs)
        new_isntance_pk = self.instance.pk
        CACHE.set(
            request.session.session_key + "cbv" + dynamic_field,
            {
                "dynamic_field": dynamic_field,
                "value": new_isntance_pk,
                "model": self._meta.model,
            },
        )
    return response


@method_decorator(hx_request_required, name="dispatch")
class HorillaFormView(FormView):
    """
    HorillaFormView
    """

    class HttpResponse:
        """
        HttpResponse
        """

        def __new__(
            self, content: str = "", targets_to_reload: list = [], script: str = ""
        ) -> HttpResponse:
            """
            __new__ method
            """
            targets_to_reload = list(set(targets_to_reload))
            targets_to_reload.append("#reloadMessagesButton")
            script_id = get_short_uuid(4)
            request = getattr(_thread_locals, "request", None)
            save_and_add_another = (
                request
                and request.method == "POST"
                and request.POST.get("save_and_add_another") == "true"
            )
            if save_and_add_another:
                query_string = request.META.get("QUERY_STRING", "")
                reopen_url = request.path
                if query_string:
                    reopen_url = f"{reopen_url}?{query_string}"
                reopen_url = json.dumps(reopen_url)
                target_id = request.META.get("HTTP_HX_TARGET", "genericModalBody")
                target_selector = json.dumps(f"#{target_id}")
                script += (
                    f"setTimeout(function(){{"
                    f"var targetSelector = {target_selector};"
                    f"if (window.htmx) {{"
                    f"htmx.ajax('GET', {reopen_url}, {{target: targetSelector, swap: 'innerHTML'}});"
                    f"}}"
                    f"}}, 50);"
                )
            close_modal_script = ""
            if not save_and_add_another:
                close_modal_script = f"$('#scriptTarget{script_id}').closest('.oh-modal--show').first().removeClass('oh-modal--show');"
            script = (
                f"<script id='scriptTarget{script_id}'>"
                + "{}".format(
                    "".join([f"$(`{target}`).click();" for target in targets_to_reload])
                )
                + close_modal_script
                + "$('.reload-record').click();"
                + "$('.reload-field').click();"
                + script
                + "</script>"
            )

            reload_response = HttpResponse(script).content

            user_response = HttpResponse(content).content
            response = HttpResponse(reload_response + user_response)
            self = response
            return response

    model: object = None
    view_id: str = get_short_uuid(4)
    hx_confirm: str = ""
    form_class: forms.ModelForm = None
    template_name = "generic/horilla_form.html"
    ids_key: str = "instance_ids"
    form_disaply_attr: str = ""
    new_display_title: str = "Add New"
    close_button_attrs: str = """"""
    submit_button_attrs: str = """"""

    restrict_company_field: bool = True

    # The rule for sending this form. Empty: ``add_<model>`` to create and
    # ``change_<model>`` to edit, unless a decorator or a mixin of the class
    # declares another rule (horilla/write_rules.py). When the view applies
    # its own rule in its code, name that rule here ("own leave request").
    write_rule: str = ""

    # NOTE: dynamic create views overwrite the form's save method.
    is_dynamic_create_view: bool = False
    # [(field_name, DynamicFormView, [other_field1, ...])] - other_fields are passed the selected field's value.
    dynamic_create_fields: list = []

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if "<locals>" not in cls.__qualname__:
            FORM_VIEW_REGISTRY[list_view_key(cls)] = cls

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        request = getattr(_thread_locals, "request", None)
        self.ordered_ids_key = f"ordered_ids_{self.model.__name__.lower()}"
        self.request = request
        if not self.success_url:
            self.success_url = self.request.path
        # update_initial_cache(request, CACHE, HorillaFormView)

        if self.form_class:
            setattr(self.form_class, "structured", structured)

    def get(
        self, request: HttpRequest, *args: str, pk=None, **kwargs: Any
    ) -> HttpResponse:
        _pk = pk
        # form.instance is never falsy (Django always creates a blank one), so check pk existence against the resolved queryset instead.
        if pk and not self.get_queryset():
            messages.error(request, _("Matching query does not exists."))
            return HorillaRedirect(request)
        response = super().get(request, *args, **kwargs)
        return response

    def write_allowed(self, request) -> bool:
        """Whether the caller may send this form: see ``write_rule``."""
        if not write_rules.is_guarded_write(request):
            return True
        if self.write_rule:
            write_rules.declare_write_rule(request, f"own rule: {self.write_rule}")
        model = getattr(getattr(self.form_class, "_meta", None), "model", None)
        return write_rules.form_write_allowed(
            request, model or self.model, self.get_queryset()
        )

    @classmethod
    def offers_dynamic_create(cls, request) -> bool:
        """
        Whether the "Create ..." choice of this small form is shown to the
        caller. A view with a role rule overrides this.
        """
        if cls.write_rule:
            return True
        return request.user.has_perm(write_rules.default_permission(cls.model))

    def post(
        self, request: HttpRequest, *args: str, pk=None, **kwargs: Any
    ) -> HttpResponse:
        _pk = pk
        if not self.write_allowed(request):
            return handle_no_permission(request)
        if pk and not self.get_queryset():
            messages.error(request, _("Matching query does not exists."))
            return HorillaRedirect(request)
        response = super().post(request, *args, **kwargs)
        return response

    def init_form(self, *args, data={}, files={}, instance=None, **kwargs):
        """
        method where first the form where initialized
        """
        self.form_class: forms.ModelForm

        form = self.form_class(
            data, files, instance=instance, initial=self.get_initial()
        )
        return form

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        self.form_class_path = (
            self.get_form().__class__.__module__ + "." + self.form.__class__.__name__
        )

        context["dynamic_create_fields"] = self.dynamic_create_fields
        context["dynamic_create_paths"] = {
            dynamic_tuple[0]: dynamic_create_path(self.request, dynamic_tuple[1])
            for dynamic_tuple in self.dynamic_create_fields
        }
        context["form_class_path"] = self.form_class_path
        context["view_id"] = self.view_id
        context["hx_confirm"] = self.hx_confirm
        context["hx_target"] = self.request.META.get("HTTP_HX_TARGET", "this")
        pk = None
        # Some custom form views may set `self.form` to a form class, not instance; guard against crashing on `.instance`.
        form_instance = getattr(self.form, "instance", None)
        if form_instance:
            pk = form_instance.pk
        if pk and self.request.GET.get(self.ids_key):
            instance_ids = self.request.session.get(self.ordered_ids_key, [])
            url = resolve(self.request.path)
            key = list(url.kwargs.keys())[0]
            url_name = url.url_name
            if instance_ids:
                previous_id, next_id = closest_numbers(instance_ids, pk)

                next_url = reverse(url_name, kwargs={key: next_id})
                previous_url = reverse(url_name, kwargs={key: previous_id})

                self.form.instance_ids = str(instance_ids)
                self.form.ids_key = self.ids_key

                self.form.next_url = next_url
                self.form.previous_url = previous_url
        return context

    def get_queryset(self):
        """
        method to get the instance for the form
        """
        pk = self.kwargs.get("pk")
        return self.model.objects.filter(pk=pk).first()

    def get_form(self, form_class=None):

        pk = self.kwargs.get("pk")
        # `form` in kwargs may be a class, not an initialized instance.
        existing_form = getattr(self, "form", None)
        if not isinstance(existing_form, forms.BaseForm):
            instance = self.get_queryset()
            data = None
            files = None
            if self.request.method == "POST":
                data = self.request.POST
                files = self.request.FILES
            form = self.init_form(data=data, files=files, instance=instance)
            if self.is_dynamic_create_view:
                # setattr(type(form), "save", save)
                from types import MethodType

                form.save = MethodType(save, form)

            if self.request.method == "GET":
                [
                    (
                        "employee_id",
                        FormView,
                    )
                ]
                for dynamic_tuple in self.dynamic_create_fields:
                    view = dynamic_tuple[1]
                    field = dynamic_tuple[0]
                    additional_data_fields = []
                    if len(dynamic_tuple) == 3:
                        additional_data_fields = dynamic_tuple[2]
                    key = self.request.session.session_key + "cbv" + field
                    value = form.initial.get(field, [])
                    try:
                        # Normal case: `field` is a real field on the
                        # form's model (FK or M2M).
                        field_instance = form.instance._meta.get_field(field)
                        if isinstance(field_instance, models.models.ManyToManyRel):
                            field_label = form.fields[field].label
                            is_multi = isinstance(
                                form.fields[field], forms.ModelMultipleChoiceField
                            )
                            if is_multi and form.instance.pk is not None:
                                value = list(
                                    getattr(form.instance, field).values_list(
                                        "id", flat=True
                                    )
                                )
                        else:
                            field_label = (
                                form.fields[field].label or field_instance.verbose_name
                            )
                            is_multi = isinstance(
                                field_instance, models.models.ManyToManyField
                            )
                            if is_multi and form.instance.pk is not None:
                                value = list(
                                    getattr(form.instance, field).values_list(
                                        "id", flat=True
                                    )
                                )
                            elif not is_multi:
                                value = getattr(
                                    getattribute(form.instance, field), "pk", value
                                )
                    except FieldDoesNotExist:
                        field_label = form.fields[field].label
                        is_multi = isinstance(
                            form.fields[field], forms.ModelMultipleChoiceField
                        )

                    view.display_title = _("Create %(label)s") % {"label": field_label}
                    form_field = (
                        forms.MultipleChoiceField if is_multi else forms.ChoiceField
                    )
                    CACHE.set(
                        key,
                        {
                            "dynamic_field": field,
                            "value": value,
                            "model": form._meta.model,
                        },
                    )

                    queryset = form.fields[field].queryset
                    choices = [(instance.id, instance) for instance in queryset]
                    choices.insert(0, ("", "Select option"))
                    if view.offers_dynamic_create(self.request):
                        choices.append(
                            (
                                "dynamic_create",
                                _("Create %(label)s") % {"label": field_label},
                            )
                        )
                    attrs = form.fields[field].widget.attrs
                    for data_field in additional_data_fields:

                        data_field_attr = form.fields[data_field].widget.attrs
                        if (
                            f"$('#modalButton{field}Form [name={data_field}]').val(this.value);"
                            not in data_field_attr.get("onchange", "")
                        ):
                            data_field_attr["onchange"] = (
                                data_field_attr.get("onchange", "")
                                + f"""
                                if(this.value != 'dynamic_create'){{
                                $('#modalButton{field}Form [name={data_field}]').val(this.value);
                                }}
                            """
                            )

                    form.fields[field] = form_field(
                        choices=choices,
                        label=form.fields[field].label,
                        required=form.fields[field].required,
                    )
                    form.fields[field].widget.option_template_name = (
                        "horilla_widgets/select_option.html",
                    )
                    form.fields[field].widget.attrs = attrs
                    form.initial[field] = value
                for dynamic_tuple in self.dynamic_create_fields:
                    field = dynamic_tuple[0]
                    onchange = form.fields[field].widget.attrs.get("onchange", "")
                    if onchange:
                        CACHE.set(
                            self.request.session.session_key
                            + "cbv"
                            + field
                            + "onchange",
                            onchange,
                        )

            if pk:
                form.instance = instance
                title = str(instance)
                if self.form_disaply_attr:
                    title = getattribute(instance, self.form_disaply_attr)
                if instance:
                    self.form_class.verbose_name = title
            else:
                self.form_class.verbose_name = self.new_display_title
            form.close_button_attrs = self.close_button_attrs
            form.submit_button_attrs = self.submit_button_attrs
            company_field = form.fields.get("company_id")
            selected_company = get_selected_company()
            # user = getattr(self.request, "user", None)
            # can_manage_company = user and (
            #     user.has_perm("base.add_company") or user.has_perm("base.change_company")
            # )
            if (
                self.restrict_company_field
                and company_field
                and selected_company
                and selected_company != "all"
                # and not can_manage_company
            ):
                if isinstance(company_field, forms.ModelMultipleChoiceField):
                    company_field.widget = forms.MultipleHiddenInput()
                    form.initial["company_id"] = [selected_company]
                else:
                    company_field.widget = forms.HiddenInput()
                    form.initial["company_id"] = selected_company
            # CACHE.get(self.request.session.session_key + "cbv")[HorillaFormView] = form
            self.form = form
        return self.form

    @classmethod
    def as_view(cls, **initkwargs):
        def view(request, *args, **kwargs):
            # Inject URL params into initkwargs
            initkwargs_with_url = {**initkwargs, **kwargs}
            self = cls(**initkwargs_with_url)
            self.request = request
            self.args = args
            self.kwargs = kwargs
            return self.dispatch(request, *args, **kwargs)

        return view


@method_decorator(hx_request_required, name="dispatch")
class HorillaNavView(TemplateView):
    """
    HorillaNavView

    filter form submit button id: applyFilter
    """

    template_name = "generic/horilla_nav.html"

    nav_title: str = ""
    search_url: str = ""
    search_swap_target: str = ""
    search_input_attrs: str = ""
    search_in: list = []
    actions: list = []
    group_by_fields: list = []
    nested_group_by_fields: list = []
    filter_form_context_name: str = "form"
    filter_instance: FilterSet = None
    filter_instance_context_name: str = ""
    filter_body_template: str = ""
    empty_inputs: list = []
    view_types: list = []
    create_attrs: str = """"""
    # A template shown beside the title (an indicator, a count) and the context it needs; nothing by default.
    nav_info_template: str = ""
    nav_info_context: dict = {}
    create_label: str = ""
    # An ion-icon name shown on the create button in place of the "+" glyph.
    create_icon: str = ""
    # Hide the search box in generic/inline_nav.html; the form (which also
    # auto-loads the list) is still rendered.
    hide_search: bool = False
    apply_first_filter = True
    default_group_by: str = ""
    # Optional multi-level default for the nested "Grouped by" bar; falls back to [default_group_by].
    default_nested_group_by: list = []
    # Opt-in redesign of the Filter dropdown's accordion sections (see horilla_nav.html's .oh-filter-modern styles).
    modern_filter: bool = False

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        NAV_VIEW_CLASSES.append(cls)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._initialize_model_and_group_fields()
        request = getattr(_thread_locals, "request", None)
        self.request = request
        # update_initial_cache(request, CACHE, HorillaNavView)

    def _initialize_model_and_group_fields(self) -> None:
        """Resolve group_by_fields/nested_group_by_fields to (field, verbose_name) tuples once filter_instance's model is known."""
        if not self.filter_instance:
            return

        model_class_ref = self.filter_instance._meta.model
        if not model_class_ref:
            return

        model_instance = model_class_ref()
        self.nav_title = self.nav_title or model_instance._meta.verbose_name_plural
        try:
            self.filter_instance = self.filter_instance.__class__()
        except:
            pass

        get_field = model_instance._meta.get_field
        if self.group_by_fields:
            self.group_by_fields = self._resolve_field_labels(
                self.group_by_fields, model_class_ref, get_field
            )
        if self.nested_group_by_fields:
            self.nested_group_by_fields = self._resolve_field_labels(
                self.nested_group_by_fields, model_class_ref, get_field
            )

    @staticmethod
    def _resolve_field_labels(fields, model_class_ref, get_field) -> list:
        """Convert plain field names into (field, verbose_name) tuples."""
        updated_fields = []
        append = updated_fields.append

        for field in fields:
            if isinstance(field, str):
                try:
                    verbose_name = get_field(field).verbose_name
                    append((field, verbose_name))
                except FieldDoesNotExist:
                    # Check for related fields (field paths with '__')
                    if "__" in field and hasattr(
                        model_class_ref, "get_verbose_name_related_field"
                    ):
                        try:
                            verbose_name = (
                                model_class_ref.get_verbose_name_related_field(field)
                            )
                            append((field, verbose_name))
                            continue
                        except Exception as e:
                            pass
                    # Fallback: walk each dotted segment's related_model, matching horilla/group_by.py's resolution.
                    if "__" in field:
                        try:
                            current_model = model_class_ref
                            field_obj = None
                            segments = field.split("__")
                            for i, segment in enumerate(segments):
                                field_obj = current_model._meta.get_field(segment)
                                if i < len(segments) - 1:
                                    current_model = field_obj.related_model
                            append((field, field_obj.verbose_name))
                            continue
                        except Exception:
                            pass
                    append(field)
            else:
                append(field)

        return updated_fields

    @staticmethod
    def _get_applied_filter_count(filterset):
        """Count genuinely-applied filter fields (plus custom_filter_rows) for the Filter trigger's badge."""
        count = 0
        if filterset.is_bound:
            for name, field in filterset.form.fields.items():
                # Use raw value(), not cleaned_data: one stale field failing validation shouldn't zero out the whole count.
                value = filterset.form[name].value()
                if value is None or value == "":
                    continue
                if hasattr(value, "__len__") and len(value) == 0:
                    continue
                if not isinstance(value, (list, tuple)):
                    # A field's "unfiltered" state may not be "" - compare against its own neutral first choice too (e.g. NullBooleanSelect's "unknown").
                    choices = list(getattr(field.widget, "choices", []) or [])
                    if choices and str(value) == str(choices[0][0]):
                        continue
                count += 1
        count += len(getattr(filterset, "custom_filter_rows", []))
        return count

    def _effective_get_params(self) -> QueryDict:
        """Get params for this nav's filter, falling back to HX-Current-Url's query string."""
        params = QueryDict(mutable=True)
        hx_current_url = (
            self.request.META.get("HTTP_HX_CURRENT_URL") if self.request else None
        )
        if hx_current_url:
            query = urlparse(hx_current_url).query
            if query:
                for key, values in QueryDict(query).lists():
                    params.setlist(key, values)
        if self.request:
            for key, values in self.request.GET.lists():
                params.setlist(key, values)
        return params

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["nav_title"] = self.nav_title
        context["nav_info_template"] = self.nav_info_template
        context.update(self.nav_info_context)
        context["search_url"] = self.search_url
        context["search_swap_target"] = self.search_swap_target
        context["search_input_attrs"] = self.search_input_attrs
        context["group_by_fields"] = self.group_by_fields
        context["nested_group_by_fields"] = self.nested_group_by_fields
        get_params = self._effective_get_params()
        nested_selected = get_params.getlist("nested_fields")
        if (
            not nested_selected
            and self.request
            and self.search_url
            and self.request.session.session_key
        ):
            nested_selected = (
                CACHE.get(
                    nested_group_by_cache_key(
                        self.request.session.session_key, self.search_url
                    )
                )
                or []
            )
        if not nested_selected:
            nested_selected = list(self.default_nested_group_by) or (
                [self.default_group_by] if self.default_group_by else [""]
            )
        context["nested_fields_selected"] = nested_selected
        context["actions"] = self.actions
        context["filter_body_template"] = self.filter_body_template
        context["modern_filter"] = self.modern_filter
        # Any FilterSet can opt into the "+ Add filter" custom-lookup builder via its own custom_filter_fields list.
        context["custom_filter_fields"] = getattr(
            self.filter_instance, "custom_filter_fields", []
        )
        # Filled in below once the request-bound filterset exists; which rows are applied depends on this request's GET data.
        context["custom_filter_rows"] = []
        context["create_attrs"] = self.create_attrs
        context["create_label"] = self.create_label
        context["create_icon"] = self.create_icon
        context["hide_search"] = self.hide_search
        context["search_in"] = self.search_in
        context["apply_first_filter"] = self.apply_first_filter
        context["default_group_by"] = self.default_group_by
        context["filter_instance_context_name"] = self.filter_instance
        last_filter = CACHE.get(
            self.request.session.session_key
            + "last-applied-filter"
            + self.request.path,
            {},
        )
        context["empty_inputs"] = self.empty_inputs + ["nav_url"]
        context["last_filter"] = dict(last_filter)
        context["applied_filter_count"] = 0
        if self.filter_instance:
            FilterClass = self.filter_instance.__class__
            filterset = FilterClass(get_params or None)
            context[self.filter_form_context_name] = filterset.form
            context[self.filter_instance_context_name] = filterset
            context["custom_filter_rows"] = getattr(filterset, "custom_filter_rows", [])
            context["applied_filter_count"] = self._get_applied_filter_count(filterset)

        active_view = models.ActiveView.objects.filter(
            path=self.request.path, created_by=self.request.user
        ).first()
        # An explicit ?view= outranks the persisted one for this render, so the toggle and rendered content agree; persisting happens elsewhere.
        requested_view = self.request.GET.get("view")
        if requested_view and (not active_view or active_view.type != requested_view):
            active_view = models.ActiveView(path=self.request.path, type=requested_view)
        context["active_view"] = active_view

        extra_params = {}

        for key in self.request.GET:
            extra_params[key] = self.request.GET.getlist(key)

        extra_params["referrer"] = urlparse(
            self.request.META.get("HTTP_REFERER", "")
        ).path

        # Update each view's URL with query parameters
        for view in self.view_types:
            parsed = urlparse(view.get("url", ""))

            combined_query = dict(parse_qsl(parsed.query))
            # combined_query.update(self.request.GET)
            combined_query.update(extra_params)

            view["url"] = urlunparse(
                parsed._replace(query=urlencode(combined_query, doseq=True))
            )

        context["view_types"] = self.view_types

        if self.search_url:
            # Update search URL with query parameters
            parsed_search = urlparse(str(self.search_url))
            parsed_search_url = dict(parse_qsl(parsed_search.query))
            # parsed_search_url.update(self.request.GET)
            parsed_search_url.update(extra_params)

            context["search_url"] = urlunparse(
                parsed_search._replace(query=urlencode(parsed_search_url, doseq=True))
            )

        # CACHE.get(self.request.session.session_key + "cbv")[HorillaNavView] = context
        return context

    @classmethod
    def as_view(cls, **initkwargs):
        def view(request, *args, **kwargs):
            # Inject URL params into initkwargs
            initkwargs_with_url = {**initkwargs, **kwargs}
            self = cls(**initkwargs_with_url)
            self.request = request
            self.args = args
            self.kwargs = kwargs
            return self.dispatch(request, *args, **kwargs)

        return view


@method_decorator(hx_request_required, name="dispatch")
class HorillaProfileView(DetailView):
    """
    GenericHorillaProfileView
    """

    template_name = "generic/horilla_profile_view.html"
    view_id: str = None
    filter_class: FilterSet = None
    push_url: str = None
    key_name: str = "pk"

    # add these method under the model
    # get_avatar --> image/profile
    # get_subtitle --> Job position

    actions: list = []

    tabs: list = []

    # record_rule(user, obj): who may open the profile of ``obj``, the same shape as
    # in RecordAccessMixin. It decides for the page and for every tab; the rule of a
    # tab only narrows it. None: the class checks the caller itself.
    record_rule = None

    # Shared across all subclasses; keys are "{subclass-name-lower}-{tab title}", consumed by the static "hzp-tab/..." route (see dispatch_profile_tab below).
    _tab_view_registry: dict = {}
    # Same keys: (profile view class, tab dict), so the route can check the tab's accessibility rule.
    _tab_meta_registry: dict = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._register_tabs()

    @classmethod
    def _register_tabs(cls) -> None:
        """Register this class's tabs without a url yet into the shared dispatch registry, computing each tab's url."""
        prefix = cls.__name__.lower()
        for tab in cls.tabs:
            if not tab.get("url"):
                key = f"{prefix}-{tab['title']}"
                HorillaProfileView._tab_view_registry[key] = tab["view"]
                HorillaProfileView._tab_meta_registry[key] = (cls, tab)
                tab["url"] = f"/hzp-tab/{key}/" + "{pk}/"

    def __init__(self, **kwargs: Any) -> None:
        self.url_prefix = str(self.__class__.__name__.lower())
        if not self.view_id:
            self.view_id = get_short_uuid(4)
        super().__init__(**kwargs)

        request = getattr(_thread_locals, "request", None)
        self.request = request
        self.ordered_ids_key = f"ordered_ids_{self.model.__name__.lower()}"
        # update_initial_cache(request, CACHE, HorillaProfileView)

        # Safety net for tabs added some other way __init_subclass__/add_tab() didn't already cover.
        self._register_tabs()

    @classmethod
    def add_tab(cls, tab: dict = None, index: int = None, tabs: list = None) -> None:
        """
        Tab adding method
        example tab arg look like
        tab = {
            "title":"About",
            "view" : views.about_tab,
            "accessibility": "path_to_your.accessibility", # path to your accessibility method

        }
        tabs = [tab,etc...]

        add_tab(tabs=tabs) / add_tab(tab=tab)
        """
        if tabs:
            cls.tabs = cls.tabs + tabs
        if tab:
            if index is None:
                cls.tabs.append(tab)
            else:
                cls.tabs.index(index, tab)
        cls._register_tabs()

    @classmethod
    def as_view(cls, **initkwargs):
        def view(request, *args, **kwargs):
            # Inject URL params into initkwargs
            initkwargs_with_url = {**initkwargs, **kwargs}
            self = cls(**initkwargs_with_url)
            self.request = request
            self.args = args
            self.kwargs = kwargs
            return self.dispatch(request, *args, **kwargs)

        return view

    @classmethod
    def record_allowed(cls, request, instance) -> bool:
        """Whether ``record_rule`` lets the caller open the profile of ``instance``."""
        return cls.record_rule is None or bool(cls.record_rule(request.user, instance))

    def dispatch(self, request, *args, **kwargs):
        """Refuse a record that ``record_rule`` does not allow."""
        if self.record_rule is not None:
            if not request.user.is_authenticated:
                return unauthenticated_response(request)
            if not self.record_allowed(request, self.get_object()):
                return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def get_status_ribbon(self, instance):
        """
        Override to show a corner ribbon, e.g. {"label": _("Rejected"), "variant": "danger"}.
        """
        return None

    def get_context_data(self, **kwargs: Any) -> dict:
        context = super().get_context_data(**kwargs)
        context["instance"] = context["object"]
        context["status_ribbon"] = self.get_status_ribbon(context["instance"])
        context["tabs"] = self.tabs
        context["view_id"] = self.view_id
        active_tab = models.ActiveTab.objects.filter(
            created_by=self.request.user, path=self.request.path
        ).first()
        if active_tab:
            context["active_target"] = active_tab.tab_target

        # ?open_tab=<tab title, in English> opens that tab on load, overriding the
        # last-active tab (e.g. a dashboard row linking to a candidate's
        # "Scheduled Interviews"). Matched against the untranslated titles so the
        # link works in any language; the button itself carries the translated one.
        open_tab = self.request.GET.get("open_tab")
        if open_tab:
            for tab in self.tabs:
                with translation.override("en"):
                    english_title = str(tab["title"])
                local_title = str(tab["title"])
                if english_title == open_tab and not re.search(r'["\`$]', local_title):
                    context["active_target"] = f'[data-tab="{local_title}"]'
                    break

        instance_ids = self.request.session.get(self.ordered_ids_key, [])

        if instance_ids:
            CACHE.set(
                f"{self.request.session.session_key}hpv-instance-ids", instance_ids
            )
        else:
            instance_ids = CACHE.get(
                f"{self.request.session.session_key}hpv-instance-ids"
            )
            instance_ids = instance_ids if instance_ids else []
        instances = self.model.objects.filter(id__in=instance_ids)
        context["instances"] = instances
        balance_count = instances.count() - 6
        if balance_count > 9:
            display_count = "9+"
        elif 1 < balance_count <= 9:
            display_count = f"{balance_count-1}+"
        else:
            display_count = None

        previous_id, next_id = closest_numbers(instance_ids, context["instance"].pk)
        url = resolve(self.request.path)
        key = list(url.kwargs.keys())[0]

        existing_instance = models.ToggleColumn.objects.filter(
            user_id=self.request.user, path=self.request.path_info
        ).first()

        from horilla_views.templatetags.generic_template_filters import (
            accessibility as tab_accessibility,
        )

        self.visible_tabs = [
            tab
            for tab in self.tabs
            if not tab.get("accessibility")
            or tab_accessibility(tab["accessibility"], context["instance"])
        ]

        self.tabs_list = [(tab["title"], tab["title"]) for tab in self.visible_tabs]

        hidden_tabs = (
            [] if not existing_instance else existing_instance.excluded_columns
        )
        self.toggle_form = ToggleColumnForm(
            self.tabs_list,
            self.tabs_list,
            hidden_tabs,
        )
        for column in self.tabs_list:
            if column[1] in hidden_tabs:
                for tab in self.visible_tabs:
                    if tab["title"] == column[1]:
                        self.visible_tabs.remove(tab)

        url_name = url.url_name
        next_url = reverse(url_name, kwargs={key: next_id})
        previous_url = reverse(url_name, kwargs={key: previous_id})
        push_url_next = reverse(self.push_url, kwargs={self.key_name: next_id})
        push_url_prev = reverse(self.push_url, kwargs={self.key_name: previous_id})
        context["instance_ids"] = str(instance_ids)
        if instance_ids:
            context["next_url"] = next_url
            context["previous_url"] = previous_url
            context["push_url_next"] = push_url_next
            context["push_url_prev"] = push_url_prev
            context["push_url"] = self.push_url

        context["display_count"] = display_count
        context["actions"] = self.actions
        context["filter_class"] = self.filter_class
        context["visible_tabs"] = self.visible_tabs
        context["toggle_form"] = self.toggle_form
        cache = {
            "instances": context["instances"],
            "instance_ids": context["instance_ids"],
            "filter_class": context["filter_class"],
            "view_id": context["view_id"],
            "object": context["object"],
        }
        CACHE.set(f"{self.request.session.session_key}search_in_instance_ids", cache)
        return context

    @classmethod
    def get_tab_instance(cls, request, pk):
        """The record a tab request is for, from the company-scoped manager."""
        if cls.model is None:
            return None
        return cls.model._default_manager.get_queryset().filter(pk=pk).first()

    @classmethod
    def default_tab_accessibility(cls, request, instance) -> bool:
        """
        Rule for a tab registered without an "accessibility" path: a
        superuser, the profile model's view permission, or, on an employee
        profile, the employee themselves or their reporting manager.
        """
        from base.methods import check_manager
        from employee.models import Employee

        user = request.user
        opts = instance._meta
        if user.is_superuser or user.has_perm(
            f"{opts.app_label}.view_{opts.model_name}"
        ):
            return True
        if not isinstance(instance, Employee):
            return False
        employee = getattr(user, "employee_get", None)
        if employee is None:
            return False
        if employee.pk == instance.pk:
            return True
        try:
            return bool(check_manager(employee, instance))
        except Exception:
            return False

    @classmethod
    def tab_accessible(cls, request, tab: dict, instance) -> bool:
        """
        Whether the user may open ``tab`` of ``instance``: the same rule that
        decides whether the tab is shown. A rule that fails counts as a no.
        """
        from horilla_views.cbv_methods import record_rule_allows

        rule = tab.get("accessibility")
        if not rule:
            return cls.default_tab_accessibility(request, instance)
        return record_rule_allows(request, rule, instance)


def dispatch_profile_tab(request, tab_key: str, pk: int, *args, **kwargs):
    """
    Resolve any HorillaProfileView tab through one static route, looking the view up in _tab_view_registry (avoids racy per-tab URL registration across worker processes).

    The ``record_rule`` of the profile and the tab's "accessibility" rule are both
    enforced here for the record named by <pk>, so a tab opens only for a person
    who may open the profile and is shown the tab.
    """
    if not request.user.is_authenticated:
        return unauthenticated_response(request)
    view_func = HorillaProfileView._tab_view_registry.get(tab_key)
    meta = HorillaProfileView._tab_meta_registry.get(tab_key)
    if view_func is None or meta is None:
        raise Http404(f"No profile tab registered for '{tab_key}'")
    profile_class, tab = meta
    instance = profile_class.get_tab_instance(request, pk)
    if instance is None:
        raise Http404
    if not profile_class.record_allowed(
        request, instance
    ) or not profile_class.tab_accessible(request, tab, instance):
        return handle_no_permission(request)
    return view_func(request, *args, pk=pk, **kwargs)
