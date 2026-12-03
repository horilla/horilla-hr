"""Filters of the Punch Restrictions pages: by employee and by the groups an employee is in."""

import django_filters
from django import forms
from django.utils.translation import gettext_lazy as _

from base.models import (
    Company,
    Department,
    EmployeeShift,
    JobPosition,
    JobRole,
    PunchTreatment,
    WorkType,
)
from employee.models import Employee
from horilla.filters import HorillaFilterSet, filter_name_or_badge_terms


def _choice(model, path):
    return django_filters.ModelMultipleChoiceFilter(
        field_name=path, queryset=model.objects.all(), widget=forms.SelectMultiple()
    )


class PunchEmployeeFilter(HorillaFilterSet):
    """
    The employees to look at, by name or badge and by department, job position, job role, shift, work type and
    company. The location and network lists use it to show what reaches those employees.
    """

    name_or_badge = django_filters.CharFilter(
        method="filter_name_or_badge", label=_("Name or Badge ID")
    )
    search = django_filters.CharFilter(method="filter_name_or_badge")
    employee_id = django_filters.ModelMultipleChoiceFilter(
        queryset=Employee.objects.all(),
        label=_("Employee"),
        method="filter_employee_ids",
    )
    employee_work_info__department_id = _choice(
        Department, "employee_work_info__department_id"
    )
    employee_work_info__job_position_id = _choice(
        JobPosition, "employee_work_info__job_position_id"
    )
    employee_work_info__job_role_id = _choice(
        JobRole, "employee_work_info__job_role_id"
    )
    employee_work_info__shift_id = _choice(
        EmployeeShift, "employee_work_info__shift_id"
    )
    employee_work_info__work_type_id = _choice(
        WorkType, "employee_work_info__work_type_id"
    )
    employee_work_info__company_id = _choice(Company, "employee_work_info__company_id")

    # every pick list is searched on the server as you type, none is drawn with all its options up front
    ajax_fields = {
        "employee_id": {
            "key": "punch-employee",
            "queryset_fn": lambda request: Employee.objects.filter(
                is_active=True, employee_work_info__company_id__isnull=False
            ),
            "display_fn": lambda obj: obj.get_full_name(),
            "search_fields": ["employee_first_name", "employee_last_name", "badge_id"],
            "placeholder": _("Search employee..."),
        },
        "employee_work_info__company_id": {
            "key": "punch-company",
            "queryset_fn": lambda request: Company.objects.all(),
            "display_fn": lambda obj: obj.company,
            "search_fields": ["company"],
            "placeholder": _("Select company..."),
        },
        "employee_work_info__department_id": {
            "key": "punch-department",
            "queryset_fn": lambda request: Department.objects.all(),
            "display_fn": lambda obj: obj.department,
            "search_fields": ["department"],
            "placeholder": _("Select department..."),
        },
        "employee_work_info__job_position_id": {
            "key": "punch-job-position",
            "queryset_fn": lambda request: JobPosition.objects.select_related(
                "department_id"
            ).all(),
            "display_fn": lambda obj: str(obj),
            "search_fields": ["job_position", "department_id__department"],
            "placeholder": _("Select job position..."),
        },
        "employee_work_info__job_role_id": {
            "key": "punch-job-role",
            "queryset_fn": lambda request: JobRole.objects.all(),
            "display_fn": lambda obj: obj.job_role,
            "search_fields": ["job_role"],
            "placeholder": _("Select job role..."),
        },
        "employee_work_info__shift_id": {
            "key": "punch-shift",
            "queryset_fn": lambda request: EmployeeShift.objects.all(),
            "display_fn": lambda obj: obj.employee_shift,
            "search_fields": ["employee_shift"],
            "placeholder": _("Select shift..."),
        },
        "employee_work_info__work_type_id": {
            "key": "punch-work-type",
            "queryset_fn": lambda request: WorkType.objects.all(),
            "display_fn": lambda obj: obj.work_type,
            "search_fields": ["work_type"],
            "placeholder": _("Select work type..."),
        },
    }

    class Meta:
        model = Employee
        fields = []

    def filter_employee_ids(self, queryset, name, value):
        if not value:
            return queryset
        return queryset.filter(pk__in=[employee.pk for employee in value])

    def filter_name_or_badge(self, queryset, name, value):
        return filter_name_or_badge_terms(
            queryset, value, "employee_first_name", "employee_last_name", "badge_id"
        )


class PunchTreatmentFilter(PunchEmployeeFilter):
    """Also by the treatment an employee has (employees with none have the default one)."""

    treatment = django_filters.ChoiceFilter(
        choices=PunchTreatment.MODE_CHOICES,
        method="filter_treatment",
        label=_("Treatment"),
        empty_label=_("Any"),
    )

    def filter_treatment(self, queryset, name, value):
        from django.db.models import Q

        if value == PunchTreatment.DEFAULT_MODE:
            return queryset.filter(
                Q(punch_treatment__isnull=True) | Q(punch_treatment__mode=value)
            )
        return queryset.filter(punch_treatment__mode=value)
