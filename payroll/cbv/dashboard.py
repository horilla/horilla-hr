"""
This page handles the cbv methods for payroll dashboard
"""

import calendar
from typing import Any

from django.db.models import F, Sum, Value
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from base.filters import DepartmentViewFilter
from base.models import Department
from horilla_views.cbv_methods import login_required, permission_required
from horilla_views.generic.cbv.views import HorillaListView
from payroll.filters import ContractFilter
from payroll.models.models import Contract, Payslip


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("payroll.view_payslip"), name="dispatch")
class DashboardDepartmentPayslip(HorillaListView):
    """
    list view for total department payslip
    """

    model = Department
    filter_class = DepartmentViewFilter
    show_filter_tags = False
    bulk_select_option = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("dashboard-department-chart")
        self.view_id = "dashboadDepartment"

    def dispatch(self, request, *args, **kwargs):
        # This endpoint returns only the chart's list/export fragment; a
        # genuine top-level browser navigation/reload should land on the
        # real Payroll Dashboard page instead of showing the raw fragment.
        if request.headers.get("Sec-Fetch-Mode") == "navigate":
            return redirect(reverse("view-payroll-dashboard"))
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self):

        month_year = self.request.GET.get("monthYearField")
        if not month_year:
            today = timezone.now()
            month_year = f"{today.year}-{today.month}"
        current_year = month_year.split("-")[0]
        current_month = month_year.split("-")[1]

        month_name = calendar.month_name[int(current_month)]
        queryset = (
            super()
            .get_queryset()
            .filter(
                employeeworkinformation__employee_id__payslip__in=Payslip.objects.all(),
                employeeworkinformation__employee_id__payslip__start_date__year=current_year,
                employeeworkinformation__employee_id__payslip__start_date__month=current_month,
            )
            .annotate(
                total_net_pay=Sum(
                    "employeeworkinformation__employee_id__payslip__net_pay"
                ),
                department_id=F("employeeworkinformation__department_id__department"),
                month=Value(current_month),
            )
        )
        return queryset

    columns = [
        (_("Department"), "department_id"),
        (_("Total Net Pay"), "total_net_pay"),
    ]

    row_attrs = """
                data-url="/payroll/view-payslip/?department={department_id}&month={month}&department={department_id}"
                onclick="window.location.href=this.dataset.url"
                """


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("payroll.view_contract"), name="dispatch")
class DashboardContractList(HorillaListView):
    """
    list view for contract ending this month
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("dashboard-contract-ending")

    def dispatch(self, request, *args, **kwargs):
        # This endpoint returns only the chart's list/export fragment; a
        # genuine top-level browser navigation/reload should land on the
        # real Payroll Dashboard page instead of showing the raw fragment.
        if request.headers.get("Sec-Fetch-Mode") == "navigate":
            return redirect(reverse("view-payroll-dashboard"))
        return super().dispatch(request, *args, **kwargs)

    model = Contract
    filter_class = ContractFilter
    show_filter_tags = None
    bulk_select_option = False
    template_name = "cbv/dashboard/contract_ending.html"
    show_toggle_form = False

    def get_queryset(self):
        queryset = super().get_queryset()
        month_year = self.request.GET.get("monthYearField")
        current_date = timezone.now()
        current_year = current_date.year
        current_month = current_date.month
        if not month_year:
            month_year = f"{current_year}-{current_month}"
        year = month_year.split("-")[0]
        month = month_year.split("-")[1]
        input_month_year = (int(year), int(month))
        current_month_year = (current_year, current_month)

        if input_month_year < current_month_year:
            month = current_month
            year = current_year
        queryset = queryset.filter(
            contract_end_date__month=int(month), contract_end_date__year=int(year)
        )
        return queryset

    columns = [
        (_("Contract"), "contract_name"),
        (_("Ending Date"), "contract_end_date"),
    ]

    header_attrs = {
        "contract_name": """
                              style="width:200px !important;"
                              """
    }
    row_attrs = """
                hx-get='{contracts_detail}?instance_ids={ordered_ids}'
                hx-target="#genericModalBody"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
                """


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("payroll.view_contract"), name="dispatch")
class DashboardContractListExpired(HorillaListView):
    """
    list view for contract ending this month
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("dashboard-contract-expired")

    def dispatch(self, request, *args, **kwargs):
        # This endpoint returns only the chart's list/export fragment; a
        # genuine top-level browser navigation/reload should land on the
        # real Payroll Dashboard page instead of showing the raw fragment.
        if request.headers.get("Sec-Fetch-Mode") == "navigate":
            return redirect(reverse("view-payroll-dashboard"))
        return super().dispatch(request, *args, **kwargs)

    model = Contract
    filter_class = ContractFilter
    show_filter_tags = None
    bulk_select_option = False
    template_name = "cbv/dashboard/contract_expired.html"
    show_toggle_form = False

    def get_queryset(self):
        queryset = super().get_queryset()
        month_year = self.request.GET.get("monthYearField")
        current_date = timezone.now()
        current_year = current_date.year
        current_month = current_date.month
        if not month_year:
            month_year = f"{current_year}-{current_month}"
        year = month_year.split("-")[0]
        month = month_year.split("-")[1]
        input_month_year = (int(year), int(month))
        current_month_year = (current_year, current_month)
        if input_month_year >= current_month_year:
            if current_month == 1:
                month = 12
                year = current_year - 1
            else:
                month = current_month - 1
                year = current_year
        queryset = queryset.filter(
            contract_end_date__month=int(month), contract_end_date__year=int(year)
        )
        return queryset

    columns = [
        (_("Contract"), "contract_name"),
        (_("Expired Date"), "contract_end_date"),
    ]

    header_attrs = {
        "contract_name": """
                              style="width:200px !important;"
                              """
    }
    row_attrs = """
                hx-get='{contracts_detail}?instance_ids={ordered_ids}'
                hx-target="#genericModalBody"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
                """
