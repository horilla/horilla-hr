"""
this page handles cbv methods of payslip page
"""

import json
from typing import Any

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop

from base.methods import has_export_access, joining_date, parse_id_list
from employee import views as employee_view
from employee.cbv.employee_profile import EmployeeProfileView
from horilla.company_scope import holds_everywhere, rows_or_own
from horilla.http.response import HorillaRedirect
from horilla.methods import is_choice
from horilla_views.cbv_methods import (
    hx_request_required,
    login_required,
    permission_required,
    record_rule_required,
)
from horilla_views.generic.cbv.views import (
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    TemplateView,
)
from notifications.signals import notify
from payroll.cbv.allowance_deduction import AllowanceDeductionTabView
from payroll.filters import PayslipFilter
from payroll.forms import component_forms as forms
from payroll.methods.methods import payslip_fields, save_payslip
from payroll.methods.payroll_run import payroll_calculation
from payroll.methods.payslip_rules import PayslipClosed, that_may_move
from payroll.methods.tax_calc import TaxComputationError
from payroll.models.models import Contract, Payslip


@method_decorator(login_required, name="dispatch")
class PayslipView(TemplateView):
    """
    payslip page
    """

    def get_context_data(self, **kwargs: Any):
        """
        Return context for rendering payslip generation forms.
        """
        context = super().get_context_data(**kwargs)
        # The forms list every employee with a contract.
        if self.request.user.has_perm("payroll.add_payslip"):
            bulk_form = forms.GeneratePayslipForm()
            context["individual_form"] = forms.PayslipForm()
            context["group_name"] = bulk_form["group_name"]
            context["bulk_form"] = bulk_form
        return context

    template_name = "cbv/payslip/payslip_home.html"


@method_decorator(login_required, name="dispatch")
class PayslipList(HorillaListView):
    """
    list view
    """

    selected_instances_key_id = "selectedInstances"
    quick_export = False
    bulk_update_fields = [
        "status",
    ]
    bulk_update_required_fields = ["status"]

    def handle_bulk_submission(self, request):
        """Bulk status changes skip the payslips that may not go to the status."""
        ids = parse_id_list(request.POST.get("instance_ids"))
        status = request.POST.get("status")
        with transaction.atomic():
            if is_choice(Payslip, "status", status):  # else the form says so
                listed = Payslip.objects.filter(id__in=ids)
                allowed = that_may_move(listed, status)
                left = listed.count() - len(allowed)
                ids = allowed
                if left:
                    messages.warning(
                        request,
                        _(
                            "%(count)s payslips were left as they are: they are paid, "
                            "or their batch is approved or paid."
                        )
                        % {"count": left},
                    )
            post = request.POST.copy()
            post["instance_ids"] = json.dumps(ids)
            request.POST = post
            return super().handle_bulk_submission(request)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("payslip-list")
        self.view_id = "payslip-div"

    def get_queryset(self):
        """
        Return the queryset of Payslip objects based on user permissions.
        """
        queryset = super().get_queryset().select_related("payroll_batch")
        everything = queryset
        if not holds_everywhere(self.request.user, "payroll.view_payslip"):
            queryset = queryset.filter(employee_id__employee_user_id=self.request.user)
            queryset = rows_or_own(
                self.request.user, everything, queryset, "payroll.view_payslip"
            )
        return queryset

    model = Payslip
    filter_class = PayslipFilter
    columns = [
        (_("Employee"), "employee_id", "employee_id__get_avatar"),
        (_("Start date"), "start_date"),
        (_("End Date"), "end_date"),
        (_("Batch"), "group_name"),
        (_("Gross Pay"), "gross_pay_display"),
        (_("Deduction"), "deduction_display"),
        (_("Net Pay"), "net_pay_display"),
        (_("Status"), "custom_status_col"),
    ]

    header_attrs = {
        "gross_pay_display": 'style="text-align: right;"',
        "deduction_display": 'style="text-align: right;"',
        "net_pay_display": 'style="text-align: right;"',
    }

    sortby_mapping = [
        (_("Employee"), "employee_id__get_full_name", "employee_id__get_avatar"),
        (_("Start date"), "start_date"),
        (_("End Date"), "end_date"),
        (_("Gross Pay"), "gross_pay_display"),
        (_("Deduction"), "deduction_display"),
        (_("Net Pay"), "net_pay_display"),
        (_("Status"), "custom_status_col"),
    ]
    action_method = "custom_actions_col"

    row_status_indications = [
        (
            "draft--dot",
            _("Draft"),
            """
            onclick="
            $('#applyFilter').closest('form').find('[name=status]').val('draft');
            $('[name=review_ongoing]').val('unknown').change();
            $('[name=confirmed]').val('unknown').change();
            $('[name=paid]').val('unknown').change();
            $('#applyFilter').click();
            "
            """,
        ),
        (
            "review_ongoing--dot",
            _("Review Ongoing"),
            """
            onclick="
            $('#applyFilter').closest('form').find('[name=status]').val('review_ongoing');
            $('[name=draft]').val('unknown').change();
            $('[name=confirmed]').val('unknown').change();
            $('[name=paid]').val('unknown').change();
            $('#applyFilter').click();
            "
            """,
        ),
        (
            "confirmed--dot",
            _("Confirmed"),
            """
            onclick="
            $('#applyFilter').closest('form').find('[name=status]').val('confirmed');
            $('[name=draft]').val('unknown').change();
            $('[name=review_ongoing]').val('unknown').change();
            $('[name=paid]').val('unknown').change();
            $('#applyFilter').click();
            "
            """,
        ),
        (
            "paid--dot",
            _("Paid"),
            """
            onclick="
            $('#applyFilter').closest('form').find('[name=status]').val('paid');
            $('[name=draft]').val('unknown').change();
            $('[name=review_ongoing]').val('unknown').change();
            $('[name=confirmed]').val('unknown').change();
            $('#applyFilter').click();
            "
            """,
        ),
    ]

    row_attrs = """

                onclick="
                event.stopPropagation();
                window.location.href='{get_individual_payslip}'"

                """

    row_status_class = "status-{status} sent_to_employee-{sent_to_employee}"
    # Mirrors PayslipNav.nested_group_by_fields -- needed here too since
    # this (List) and Nav are separate classes; see the same split in
    # employee/cbv/employees.py's EmployeesList/EmployeeNav.
    nested_group_by_fields = [
        ("employee_id", _("Employee")),
        ("group_name", _("Pay Slip Batch")),
        ("start_date", _("Start date")),
        ("end_date", _("End Date")),
        ("basic_pay", _("Basic Pay")),
        ("gross_pay", _("Gross Pay")),
        ("net_pay", _("Net Pay")),
        ("status", _("Status")),
        ("employee_id__employee_work_info__department_id", _("Department")),
        ("employee_id__employee_work_info__job_position_id", _("Job Position")),
        ("employee_id__employee_work_info__job_role_id", _("Job Role")),
        ("employee_id__employee_work_info__company_id", _("Company")),
    ]


@method_decorator(login_required, name="dispatch")
class PayslipNav(HorillaNavView):
    """
    navbar
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("payslip-list")
        self.search_in = [
            ("employee_id", _("Employee")),
            ("group_name", _("Pay Slip Batch")),
            ("employee_id__employee_work_info__department_id", _("Department")),
            ("employee_id__employee_work_info__job_position_id", _("Job Position")),
            ("employee_id__employee_work_info__job_role_id", _("Job Role")),
            ("employee_id__employee_work_info__company_id", _("Company")),
        ]
        self.actions = []
        # Both exports ask for the change permission and follow the export setting.
        can_export = self.request.user.has_perm(
            "payroll.change_payslip"
        ) and has_export_access(self.request, Payslip)
        if self.request.user.has_perm("payroll.add_payslip"):
            # self.create_attrs = f"""
            #     data-target="#genericModal"
            #     data-toggle="oh-modal-toggle"
            #     hx-get="{reverse('payroll-create-form-view')}"
            #     hx-target="#genericModalBody"
            # """
            # Both of these used to open #bulkPayslipModal, which generated
            # payslips straight from a name and two dates with nothing
            # checked first. They go to the run wizard instead -- a run that
            # is scoped, reviewed and recorded. The old modal's view is still
            # reachable by URL; nothing in the UI points at it.
            self.create_attrs = f"""
                onclick="window.location.href='{reverse('payroll-batch-scope')}'"
                style="cursor:pointer;"
            """

            if can_export:
                self.actions.append(
                    {
                        "action": _("Payslip Report"),
                        "attrs": f"""
                            data-toggle = "oh-modal-toggle"
                            data-target = "#genericModal"
                            hx-target="#genericModalBody"
                            hx-get ="{reverse('payslip-detailed-export')}"
                            style="cursor: pointer;"
                """,
                    }
                )
            self.actions.append(
                {
                    "action": _("Send Via Mail"),
                    "attrs": """
                   onclick="bulkSendViaMail()"
                    style="cursor: pointer;"
                """,
                }
            )
        else:
            self.create_attrs = None

        if can_export:
            self.actions.append(
                {
                    "action": _("Export"),
                    "attrs": f"""
                    data-toggle = "oh-modal-toggle"
                    data-target = "#payslipExport"
                    hx-target="#payslipExportForm"
                    hx-get ="{reverse('payslip-bulk-export-data')}"
                    style="cursor: pointer;"
                """,
                }
            )

        if self.request.user.has_perm("payroll.add_payslip"):
            self.actions.append(
                {
                    "action": _("Delete"),
                    "attrs": """
                            onclick="payslipBulkDelete()"
                            data-action ="delete"
                            style="cursor: pointer; color:red !important"
                             """,
                }
            )

    nav_title = _("Payslip")
    # The button opens the run wizard, so it says what it does.
    create_label = _("Generate")
    create_icon = "play-outline"
    filter_body_template = "cbv/payslip/payslip_filter.html"
    filter_instance = PayslipFilter()
    filter_form_context_name = "form"
    search_swap_target = "#listContainer"
    # Modern slide-over filter panel (generic/horilla_nav.html's own
    # {% if modern_filter %} branch) -- same treatment as every other
    # panel this session. PayslipFilter.ajax_fields carries the
    # AJAX-loaded Employee combobox this needs.
    modern_filter = True

    group_by_fields = [
        ("employee_id", _("Employee")),
        ("group_name", _("Pay Slip Batch")),
        ("start_date", _("Start date")),
        ("end_date", _("End Date")),
        ("basic_pay", _("Basic Pay")),
        ("gross_pay", _("Gross Pay")),
        ("net_pay", _("Net Pay")),
        ("status", _("Status")),
        ("employee_id__employee_work_info__department_id", _("Department")),
        ("employee_id__employee_work_info__job_position_id", _("Job Position")),
        ("employee_id__employee_work_info__job_role_id", _("Job Role")),
        ("employee_id__employee_work_info__company_id", _("Company")),
    ]
    # Mirrors PayslipList.nested_group_by_fields below -- List and Nav are
    # separate classes/templates (see employee/cbv/employees.py's
    # EmployeesList/EmployeeNav for the same split), so the inline
    # "add/change field" dropdowns in the "Grouped by" breadcrumb
    # (nested_group_by_table.html, rendered by the List view) need this
    # here too, not just the currently-active fields it already had access
    # to via nested_fields_active.
    nested_group_by_fields = [
        ("employee_id", _("Employee")),
        ("group_name", _("Pay Slip Batch")),
        ("start_date", _("Start date")),
        ("end_date", _("End Date")),
        ("basic_pay", _("Basic Pay")),
        ("gross_pay", _("Gross Pay")),
        ("net_pay", _("Net Pay")),
        ("status", _("Status")),
        ("employee_id__employee_work_info__department_id", _("Department")),
        ("employee_id__employee_work_info__job_position_id", _("Job Position")),
        ("employee_id__employee_work_info__job_role_id", _("Job Role")),
        ("employee_id__employee_work_info__company_id", _("Company")),
    ]


@method_decorator(login_required, name="dispatch")
class PayslipRunList(PayslipList):
    """
    The payslip list, scoped to one payroll run (the run's own page).

    The run comes from the URL, not from a filter, so it cannot be cleared
    away. Like every list, it leaves out employees who are no longer active.
    """

    columns = [col for col in PayslipList.columns if col[0] != _("Batch")]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse(
            "payslip-run-list",
            kwargs={"batch_id": self.request.resolver_match.kwargs["batch_id"]},
        )

    def get_queryset(self, queryset=None, *args, **kwargs):
        if self.queryset:
            return self.queryset
        base = self.model.objects.select_related("payroll_batch").filter(
            payroll_batch_id=self.request.resolver_match.kwargs["batch_id"]
        )
        everything = base
        if not holds_everywhere(self.request.user, "payroll.view_payslip"):
            base = base.filter(employee_id__employee_user_id=self.request.user)
            base = rows_or_own(
                self.request.user, everything, base, "payroll.view_payslip"
            )
        return HorillaListView.get_queryset(self, base, *args, **kwargs)


@method_decorator(login_required, name="dispatch")
class PayslipRunNav(PayslipNav):
    """Search, filter and actions of the payslip list on a run's page."""

    # The run's own page already carries the title; an empty one would fall
    # back to the model name, so a non-breaking space holds the place.
    nav_title = " "

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse(
            "payslip-run-list",
            kwargs={"batch_id": self.request.resolver_match.kwargs["batch_id"]},
        )
        # Generating and the runs page are the page around this one.
        self.create_attrs = None
        self.actions = [
            action
            for action in self.actions
            if action["action"] not in (_("Generate"), _("Payroll Batches"))
        ]


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(permission_required("payroll.change_payslip"), name="dispatch")
class PayslipBulkExport(TemplateView):
    """
    bulk export
    """

    template_name = "cbv/payslip/payslip_export.html"

    def get(self, request, *args, **kwargs):
        if not has_export_access(request, Payslip):
            return HorillaRedirect(
                request, message=_("You don't have access to export this data")
            )
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any):
        """
        Override the get_context_data method to add Payslip export related data to the context
        Args:
            **kwargs (Dict[str, Any]): Keyword arguments passed to the method
        Returns:
            Dict[str, Any]: Updated context dictionary containing export form and filter.
        """
        payslip = Payslip.objects.all()
        export_column = forms.PayslipExportColumnForm(user=self.request.user)
        export_filter = PayslipFilter(queryset=payslip)
        context = super().get_context_data(**kwargs)
        context["export_column"] = export_column
        context["export_filter"] = export_filter
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("payroll.add_payslip"), name="dispatch")
class PayrollCreateFormView(HorillaFormView):
    """
    form view for creating payslip
    """

    model = Payslip
    form_class = forms.PayslipForm
    new_display_title = _("Create Payslip")
    template_name = "cbv/payslip/payslip_inherit_form.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["view_id"] = "payslipCreate"

        return context

    def form_invalid(self, form: Any) -> HttpResponse:
        """
        form invalid function
        """
        if not form.is_valid():
            errors = form.errors.as_data()
            return render(
                self.request, self.template_name, {"form": form, "errors": errors}
            )
        return super().form_invalid(form)

    def form_valid(self, form: forms.PayslipForm) -> HttpResponse:
        """
        form valid function
        """
        if form.is_valid():
            employee = form.cleaned_data["employee_id"]
            start_date = form.cleaned_data["start_date"]
            end_date = form.cleaned_data["end_date"]
            payslip = Payslip.objects.filter(
                employee_id=employee, start_date=start_date, end_date=end_date
            ).first()
            contract = Contract.objects.filter(
                employee_id=employee, contract_status="active"
            ).first()
            if start_date < contract.contract_start_date:
                start_date = contract.contract_start_date
            joined = joining_date(employee)
            if joined and start_date < joined:
                start_date = joined  # the days before the employee joined are not paid
            try:
                payslip_data = payroll_calculation(employee, start_date, end_date)
            except TaxComputationError as exc:
                # Surface it on the form rather than saving a payslip whose tax
                # silently computed to 0.
                form.add_error(None, str(exc))
                return self.form_invalid(form)
            payslip_data["payslip"] = payslip
            try:
                payslip_data["instance"] = save_payslip(
                    **payslip_fields(payslip_data, employee, status="draft")
                )
            except PayslipClosed as exc:
                form.add_error(None, str(exc))
                return self.form_invalid(form)
            form = forms.PayslipForm()
            messages.success(self.request, _("Payslip Saved"))
            payslip = payslip_data["instance"]
            notify.send(
                self.request.user.employee_get,
                recipient=employee.employee_user_id,
                verb=gettext_noop("Payslip has been generated for you."),
                redirect=reverse(
                    "view-created-payslip", kwargs={"payslip_id": payslip.pk}
                ),
                icon="close",
            )
            # form.save()
            return self.HttpResponse()
        return super().form_valid(form)


# The profile tab's accessibility rule, also on this route (see dispatch_profile_tab).
@method_decorator(
    record_rule_required("payroll.cbv.accessibility.payroll_accessibility"),
    name="dispatch",
)
class PayrollTab(PayslipList):
    """
    class for rendering payroll tab in employee profile
    """

    show_saved_filters = False
    row_status_indications = []

    def get_queryset(self):
        queryset = super().get_queryset()
        pk = self.kwargs.get("pk")
        queryset = self.model.objects.filter(employee_id=pk)
        return queryset

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        pk = self.request.resolver_match.kwargs.get("pk")
        self.search_url = reverse("individual-payslip-tab-list", kwargs={"pk": pk})

    columns = [col for col in PayslipList.columns if col[0] != _("Status")]
    columns.append((_("Status"), "get_status"))

    action_method = "get_download_url"


EmployeeProfileView.add_tab(
    tabs=[
        {
            "title": _("Payroll"),
            "view": PayrollTab.as_view(),
            "accessibility": "payroll.cbv.accessibility.payroll_accessibility",
        },
        {
            "title": _("Allowance & Deduction"),
            "view": AllowanceDeductionTabView.as_view(),
            # "view": views.allowances_deductions_tab,
            "accessibility": "payroll.cbv.accessibility.allowance_and_deduction_accessibility",
        },
        {
            "title": _("Bonus Points"),
            "view": employee_view.bonus_points_tab,
            "accessibility": "payroll.cbv.accessibility.bonus_accessibility",
        },
    ]
)
