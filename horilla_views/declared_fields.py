"""
The columns a list may be grouped, sorted, searched and exported by.

A list takes these column names from the address (``field``, ``nested_fields``,
``sortby``, ``search_field``) or from the export form. A name is used only when a view
declares it: as a column or a sort key of the list, or as a group-by or "search in"
option of a nav bar for the same model. The nav bars register themselves here, so an app
declares nothing twice. Any other name is ignored and the plain list is shown.

``horilla.field_paths`` stays behind this as the safety net for every name.
"""

import logging
from urllib.parse import urlparse

from django.urls import Resolver404, resolve

logger = logging.getLogger(__name__)

# Every nav view class, filled as the classes are defined (see HorillaNavView).
NAV_VIEW_CLASSES: list = []

# Group-by options of the older, function based pages (the ReGroup classes in the
# filters modules) that no nav view offers.
_EXTRA_GROUP_FIELDS = {
    "attendance.attendance": {
        "batch_attendance_id",
        "employee_id__employee_work_info__shift_id",
        "employee_id__employee_work_info__work_type_id",
    },
    "base.rotatingshiftassign": {"employee_id__employee_work_info__job_role_id"},
    "base.rotatingworktypeassign": {"employee_id__employee_work_info__job_role_id"},
}

# Sort links of the older, function based pages (templates that link to
# ?orderby= or ?sortby=).
OLDER_SORT_FIELDS = frozenset(
    {
        "ad_to_encash",
        "amount",
        "asset_category_id__asset_category_name",
        "asset_id__asset_name",
        "asset_request_date",
        "asset_request_status",
        "assigned_date",
        "assigned_to_employee_id",
        "assigned_to_employee_id__employee_first_name",
        "at_work_second",
        "attendance_clock_in_date",
        "attendance_clock_out",
        "attendance_clock_out_date",
        "attendance_date",
        "attendance_id__at_work_second",
        "attendance_id__attendance_clock_in_date",
        "attendance_id__attendance_clock_out_date",
        "attendance_id__attendance_date",
        "attendance_overtime",
        "available_days",
        "badge_id",
        "batch_attendance_id__title",
        "bonus_to_encash",
        "carryforward_days",
        "cfd_to_encash",
        "clock_in_date",
        "clock_out_date",
        "contract_end_date",
        "contract_start_date",
        "created_at",
        "created_by",
        "date_joining",
        "deduction",
        "department",
        "employee_first_name",
        "employee_id",
        "employee_id__employee_first_name",
        "employee_work_info__date_joining",
        "employee_work_info__reporting_manager_id",
        "end_date",
        "gross_pay",
        "hour_account_second",
        "installment_start_date",
        "installments",
        "interview_date",
        "joining_date",
        "leave_type_id",
        "leave_type_id__name",
        "loan_amount",
        "month",
        "name",
        "net_pay",
        "next_change_date",
        "overtime_second",
        "planned_to_leave_on",
        "probation_end",
        "provided_date",
        "reallocate_to__employee_first_name",
        "requested_date",
        "requested_days",
        "requested_employee_id",
        "requested_till",
        "return_date",
        "start_date",
        "status",
        "ticket_type__title",
        "title",
        "total_leave_days",
        "type",
        "vacancy",
        "wage",
        "year",
    }
)

# The model of a nav view whose class does not name it, once it is known.
_nav_models: dict = {}


def field_names(options) -> set:
    """The field names of a list of names or of (name, label) pairs."""
    if not isinstance(options, (list, tuple)):
        return set()  # nothing, or a property that only a built view can answer
    names = {
        option[0] if isinstance(option, (list, tuple)) else option
        for option in options
        if option
    }
    return {name for name in names if isinstance(name, str) and name}


def column_names(columns) -> set:
    """The attribute names of ``columns``: names or (label, name, ...) tuples."""
    if not isinstance(columns, (list, tuple)):
        return set()  # nothing, or a property that only a built view can answer
    names = {
        column[1] if isinstance(column, (list, tuple)) and len(column) > 1 else column
        for column in columns
    }
    return {name for name in names if isinstance(name, str) and name}


def _open_nav(nav_class):
    """The nav view as this request would build it, or None when it cannot be built."""
    try:
        return nav_class()
    except Exception:  # needs arguments of its own address
        logger.debug("Nav view %s could not be built", nav_class, exc_info=True)
        return None


def _filter_model(nav):
    meta = getattr(getattr(nav, "filter_instance", None), "_meta", None)
    return getattr(meta, "model", None)


def _model_of(nav_class):
    """The model a nav view filters, or lists at its search address."""
    model = _filter_model(nav_class) or _nav_models.get(nav_class)
    if model is not None:
        return model
    nav = _open_nav(nav_class)
    if nav is None:
        return None
    model = _filter_model(nav)
    if model is None and nav.search_url:
        try:
            view = resolve(urlparse(str(nav.search_url)).path).func
        except Resolver404:
            view = None
        model = getattr(getattr(view, "view_class", None), "model", None)
    if model is not None:
        _nav_models[nav_class] = model
    return model


def group_fields_of(model) -> set:
    """The group-by options the nav bars of ``model`` offer."""
    names = set(_EXTRA_GROUP_FIELDS.get(model._meta.label_lower, ()))
    for nav_class in NAV_VIEW_CLASSES:
        options = field_names(nav_class.group_by_fields) | field_names(
            nav_class.nested_group_by_fields
        )
        if options and _model_of(nav_class) is model:
            names |= options
    return names


def search_fields_of(model) -> set:
    """The "search in" options the nav bars of ``model`` offer in this request."""
    names = set()
    for nav_class in NAV_VIEW_CLASSES:
        if _model_of(nav_class) is not model:
            continue
        # most nav views fill ``search_in`` when they are built
        names |= field_names((_open_nav(nav_class) or nav_class).search_in)
    return names


def view_group_fields(view) -> set:
    """The columns the list or card view ``view`` may be grouped by."""
    return (
        column_names(getattr(view, "columns", None))
        | field_names(getattr(view, "nested_group_by_fields", None))
        | group_fields_of(view.model)
    )


def view_sort_fields(view) -> set:
    """The columns the list view ``view`` may be sorted by."""
    return column_names(view.columns) | column_names(view.sortby_mapping)


def view_export_fields(view) -> set:
    """The columns the quick export of the list view ``view`` may contain."""
    return (
        column_names(view.columns)
        | column_names(view.export_columns)
        | column_names(view.export_fields)
    )


def export_fields_of(model) -> set:
    """The columns any list view of ``model`` declares for the quick export."""
    from horilla_views.generic.cbv.views import LIST_VIEW_REGISTRY

    names = set()
    for view_class in list(LIST_VIEW_REGISTRY.values()):
        if view_class.model is model:
            names |= view_export_fields(view_class)
    return names


def keep_declared_groups(view, query_dict):
    """``query_dict`` without the group-by columns that ``view`` does not declare."""
    requested = {
        key: query_dict.getlist(key)
        for key in ("field", "nested_fields")
        if any(query_dict.getlist(key))
    }
    if not requested:
        return query_dict
    declared = view_group_fields(view)
    if all(
        not value or value in declared
        for values in requested.values()
        for value in values
    ):
        return query_dict
    query_dict = query_dict.copy()
    for key, values in requested.items():
        kept = [value for value in values if not value or value in declared]
        if kept:
            query_dict.setlist(key, kept)
        else:
            del query_dict[key]
    return query_dict


class DeclaredGroupsMixin:
    """
    Keeps the filters of a list or card view free of group-by columns it does not declare.

    ``_saved_filters`` holds what the address or a remembered filter asked for. A view
    that sets a group of its own in it afterwards keeps that group.
    """

    @property
    def _saved_filters(self):
        try:
            return self.__dict__["_saved_filters"]
        except KeyError:
            raise AttributeError("_saved_filters") from None

    @_saved_filters.setter
    def _saved_filters(self, query_dict):
        self.__dict__["_saved_filters"] = keep_declared_groups(self, query_dict)
