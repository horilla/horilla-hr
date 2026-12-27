from collections import Counter

from django.db.models import BooleanField, Q
from django.http import QueryDict
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination

from employee.models import EmployeeWorkInformation
from horilla.field_paths import FieldPathError, validate_field_path
from horilla_views.declared_fields import group_fields_of


def get_filter_url(current_url, request):
    url_parts = current_url.split("?")
    base_url = request.path
    query_params = QueryDict(url_parts[1], mutable=True)
    query_params.pop("groupby_field", None)
    return base_url + "?" + query_params.urlencode()


def check_api_group(model, field_name):
    """
    A list is grouped by a group-by option of the model's pages, or by a relation,
    a choice or a yes/no field of the model itself. Free text and dates that the
    pages do not offer are refused.
    """
    if field_name in group_fields_of(model):
        return
    if "__" not in field_name and field_name != "pk":
        field = model._meta.get_field(field_name)
        if (
            field.is_relation
            or getattr(field, "choices", None)
            or isinstance(field, BooleanField)
        ):
            return
    raise FieldPathError("This list cannot be grouped by that field.")


def groupby_queryset(request, url, field_name, queryset):
    try:
        validate_field_path(
            queryset.model, field_name, user=getattr(request, "user", None)
        )
        check_api_group(queryset.model, field_name)
    except FieldPathError as error:
        raise ValidationError(
            {"groupby_field": "This field cannot be grouped by."}
        ) from error
    queryset_with_counts = queryset.values(field_name)

    counts = Counter(item[field_name] for item in queryset_with_counts)

    result_list = []
    for i in counts:
        result_list.append({field_name: i, "count": counts[i]})

    counts_and_objects = []
    url = get_filter_url(url, request)
    for item in result_list:
        count = item["count"]
        related_fields = field_name.split("__")
        if item[field_name]:
            related_obj = queryset.filter(**{field_name: item[field_name]}).first()
            for field in related_fields:
                related_obj = getattr(related_obj, field)
            counts_and_objects.append(
                {
                    "count": count,
                    "name": str(related_obj),
                    "filter_url": f"{url}&{field_name}={item[field_name]}",
                }
            )
    pagination = PageNumberPagination()
    page = pagination.paginate_queryset(counts_and_objects, request)
    return pagination.get_paginated_response(page)


def permission_based_queryset(user, perm, queryset, user_obj=None):
    # Handle AnonymousUser during schema generation
    if not user.is_authenticated:
        return queryset.none()

    if user.has_perm(perm):
        return queryset

    employee = user.employee_get

    # Every narrowing branch below filters on employee_id, but 30 of the
    # models routed through this helper have no such field -- LinkedInAccount,
    # Recruitment, Objective, Project and the onboarding/offboarding stage
    # and task models among them. Those filters raise FieldError, so a user
    # *without* the permission got a 500 instead of a restricted list. There
    # is no per-employee predicate to apply on such a model, and returning
    # the unfiltered queryset would hand a permissionless caller everything,
    # so the correct answer is an empty queryset.
    if not any(f.name == "employee_id" for f in queryset.model._meta.fields):
        return queryset.none()

    is_manager = EmployeeWorkInformation.objects.filter(
        reporting_manager_id=employee
    ).exists()
    if is_manager:
        if user_obj:
            return queryset.filter(
                Q(employee_id=employee)
                | Q(employee_id__employee_work_info__reporting_manager_id=employee)
            )
        manager_filter = Q(employee_id=employee)
        subordinates_filter = Q(
            employee_id__employee_work_info__reporting_manager_id=employee
        )
        merged_filter = manager_filter | subordinates_filter
        merged_queryset = queryset.filter(merged_filter)
        return merged_queryset

    return queryset.filter(employee_id=employee)


def reject_reason_from(request):
    """
    The optional ``reason`` a reject call carries, trimmed, or None.

    Reject endpoints took no reason at all, so an employee learned only that
    a request was rejected, never why. Optional, so existing clients that
    send no body keep working unchanged.
    """
    reason = request.data.get("reason") if hasattr(request, "data") else None
    if not isinstance(reason, str):
        return None
    reason = reason.strip()
    return reason[:1000] or None


def scoped_object(request, model, perm, pk):
    """The record ``pk`` if the caller may see it (own, a report's, or ``perm``
    holder), else None. Same scope as the list built by
    ``permission_based_queryset``, so a detail route cannot read what the list
    hides."""
    queryset = permission_based_queryset(
        request.user, perm, model.objects.all(), user_obj=True
    )
    return queryset.filter(pk=pk).first()
