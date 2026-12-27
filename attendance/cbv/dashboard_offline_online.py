"""
this page handles the cbv methods for online and offline employee list in dashboard
"""

from datetime import date
from typing import Any

from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from base.decorators import manager_can_enter
from base.methods import filtersubordinatesemployeemodel
from employee.filters import EmployeeFilter
from employee.models import Employee
from horilla_views.cbv_methods import login_required
from horilla_views.generic.cbv.views import HorillaListView


def people_in_scope(request, employees):
    """
    The employees whose presence the caller is shown: all of them with the
    permission to view employees or attendance, otherwise their reports.
    """
    perm = "employee.view_employee"
    if request.user.has_perm("attendance.view_attendance"):
        perm = "attendance.view_attendance"
    return filtersubordinatesemployeemodel(request, employees, perm)


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("employee.view_employee"), name="dispatch")
class DashboardOfflineEmployees(HorillaListView):
    """
    list view for offline employees in dashboard
    """

    model = Employee
    filter_class = EmployeeFilter
    view_id = "offlineEmployees"
    records_per_page = 10
    show_toggle_form = False
    bulk_select_option = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("not-in-yet")

    def get_queryset(self):
        queryset = super().get_queryset()
        queryset = (
            EmployeeFilter({"not_in_yet": date.today()})
            .qs.exclude(employee_work_info__isnull=True)
            .filter(is_active=True)
        )

        return people_in_scope(self.request, queryset)

    columns = [
        (_("Employee"), "get_full_name", "get_avatar"),
        (_("Work Status"), "get_leave_status"),
        (_("Actions"), "send_mail_button"),
    ]
    header_attrs = {
        "get_full_name": """
        style="width:200px !important;"
        """,
        "send_mail_button": """
        style="width:80px !important;"
        """,
    }


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("employee.view_employee"), name="dispatch")
class DashboardOnlineEmployees(HorillaListView):
    """
    list view for online employees in dashboard
    """

    model = Employee
    filter_class = EmployeeFilter
    view_id = "onlineEmployees"
    records_per_page = 10
    bulk_select_option = False
    show_toggle_form = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("not-out-yet")

    def get_queryset(self):
        queryset = super().get_queryset()
        queryset = (
            EmployeeFilter({"not_out_yet": date.today()})
            .qs.exclude(employee_work_info__isnull=True)
            .filter(is_active=True)
        )

        return people_in_scope(self.request, queryset)

    columns = [
        (_("Employee"), "get_full_name", "get_avatar"),
        (_("Work Status"), "get_custom_forecasted_info_col"),
    ]

    header_attrs = {
        "employee_id__get_full_name": """ style="width:200px !important" """,
        "get_custom_forecasted_info_col": """ style="width:180px !important" """,
    }
