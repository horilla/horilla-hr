"""
this page is handling the cbv methods for the payroll settings page,
which lists payslip auto generation as a tab
"""

from typing import Any

from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from horilla.decorators import any_permission_required
from horilla_views.cbv_methods import (
    hx_request_required,
    login_required,
    permission_required,
)
from horilla_views.generic.cbv.views import HorillaTabView, TemplateView
from payroll.cbv.allowances import AllowanceListView
from payroll.cbv.deduction import DeductionListView
from payroll.cbv.pay_adjustments import PayAdjustmentListView
from payroll.cbv.payslip_automation import PaySlipAutomationListView
from payroll.cbv.salary_structure import SalaryStructureListView


# The settings page opens for whoever may view at least one of its tabs.
SETTINGS_PERMISSIONS = (
    "payroll.view_salarystructure",
    "payroll.view_allowance",
    "payroll.view_deduction",
    "payroll.view_payadjustment",
    "payroll.view_payslipautogenerate",
)
# The standard pay items are allowances and deductions in one list.
STANDARD_ITEM_PERMISSIONS = ("payroll.view_allowance", "payroll.view_deduction")


def always_applied_rows(kind):
    """
    The standard pay items of one kind ("allowance" or "deduction"), for the "System Defaults"
    tab. They apply to everybody, whenever the event happens, so they are not rows of the
    Allowances and Deductions lists; the tab is where they are listed, and where their tax
    treatment is still reached.
    """
    from payroll.models.models import Allowance, Deduction
    from payroll.system_components import BY_KEY

    model = Allowance if kind == "allowance" else Deduction
    rows = []
    for item in (
        model.objects.entire().filter(is_system=True).order_by("sequence", "pk")
    ):
        if kind == "allowance":
            type_label = _("Earning")
            treatment = _("Taxable") if item.is_taxable else _("Not Taxable")
        elif item.is_tax:
            type_label = _("Tax")
            treatment = "—"
        elif item.is_pretax:
            type_label = _("Pre-Tax Deduction")
            treatment = _("Pre-Tax")
        else:
            type_label = _("Deduction")
            treatment = _("Post-Tax")
        rows.append(
            {
                "kind": kind,
                "pk": item.pk,
                "title": item.title,
                "code": item.code,
                "summary": (BY_KEY.get(item.system_key) or {}).get("summary", ""),
                "type_label": type_label,
                "treatment": treatment,
            }
        )
    return rows


def all_always_applied_rows():
    """Both kinds in one list: the earnings first, then the deductions."""
    return always_applied_rows("allowance") + always_applied_rows("deduction")


def viewable_always_applied_rows(user):
    """The standard pay items of the kinds this user may view."""
    return [
        row
        for row in all_always_applied_rows()
        if user.has_perm(f"payroll.view_{row['kind']}")
    ]


def _payroll_settings_tab_badge_count(request, view_cls):
    """Same queryset rules as the tab's HorillaListView (filters, permissions)."""
    view = view_cls()
    view.request = request
    view.args = ()
    view.kwargs = {}
    view.queryset = None
    return view.get_queryset().count()


@method_decorator(login_required, name="dispatch")
@method_decorator(any_permission_required(SETTINGS_PERMISSIONS), name="dispatch")
class PayrollSettingsView(TemplateView):
    """
    page for payroll settings (Payslip Auto Generation tab)
    """

    template_name = "cbv/payroll_settings/payroll_settings_main.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(any_permission_required(SETTINGS_PERMISSIONS), name="dispatch")
class PayrollSettingsTabView(HorillaTabView):
    """
    tab view for payroll settings, shows payslip auto generation as a tab
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

        def entry(title, url_name, view_class, *permissions):
            return {
                "title": title,
                "url": reverse(url_name),
                "view_class": view_class,
                "permissions": permissions,
            }

        user = self.request.user
        # Only the tabs the user may open. view_class is the list the badge
        # counts; the System Defaults tab is not a list, its count is its rows.
        self.tabs = [
            tab
            for tab in (
                entry(
                    _("Salary Structures"),
                    "payroll-settings-salary-structure-tab",
                    SalaryStructureListView,
                    "payroll.view_salarystructure",
                ),
                entry(
                    _("Allowances"),
                    "payroll-settings-allowance-tab",
                    AllowanceListView,
                    "payroll.view_allowance",
                ),
                entry(
                    _("Deductions"),
                    "payroll-settings-deduction-tab",
                    DeductionListView,
                    "payroll.view_deduction",
                ),
                entry(
                    _("System Defaults"),
                    "payroll-settings-always-applied-tab",
                    None,
                    *STANDARD_ITEM_PERMISSIONS,
                ),
                entry(
                    _("Arrears & Recovery"),
                    "payroll-settings-pay-adjustment-tab",
                    PayAdjustmentListView,
                    "payroll.view_payadjustment",
                ),
                entry(
                    _("Payslip Auto Generation"),
                    "payroll-settings-auto-payslip-tab",
                    PaySlipAutomationListView,
                    "payroll.view_payslipautogenerate",
                ),
            )
            if any(user.has_perm(permission) for permission in tab["permissions"])
        ]

    def get_context_data(self, **kwargs: Any):
        """
        Eagerly compute each tab's real record count so its badge shows the
        right number on first load — lazy-loaded (non-active) tabs don't run
        the count-updating script embedded in their list template until the
        user actually clicks them, so without this they'd sit at "0".
        """
        context = super().get_context_data(**kwargs)
        for tab in self.tabs:
            if tab["view_class"] is None:
                tab["badge"] = len(viewable_always_applied_rows(self.request.user))
            else:
                tab["badge"] = _payroll_settings_tab_badge_count(
                    self.request, tab["view_class"]
                )
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(permission_required("payroll.view_salarystructure"), name="dispatch")
class PayrollSettingsSalaryStructureTab(TemplateView):
    """
    salary structure tab content, embeds the nav + list
    """

    template_name = "cbv/payroll_settings/salary_structure_tab.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(permission_required("payroll.view_allowance"), name="dispatch")
class PayrollSettingsAllowanceTab(TemplateView):
    """
    payslip auto generation tab content, embeds the existing nav + list
    """

    template_name = "cbv/payroll_settings/allowance_tab.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(permission_required("payroll.view_deduction"), name="dispatch")
class PayrollSettingsDeductionTab(TemplateView):
    """
    payslip auto generation tab content, embeds the existing nav + list
    """

    template_name = "cbv/payroll_settings/deduction_tab.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(any_permission_required(STANDARD_ITEM_PERMISSIONS), name="dispatch")
class PayrollSettingsAlwaysAppliedTab(TemplateView):
    """
    The standard pay items, earnings and deductions together: on for everybody, whenever the
    event happens, so listed apart from the Allowances and Deductions tabs.
    """

    template_name = "cbv/payroll_settings/always_applied_tab.html"

    def get_context_data(self, **kwargs: Any):
        context = super().get_context_data(**kwargs)
        context["rows"] = viewable_always_applied_rows(self.request.user)
        context["headings"] = [_("Component"), _("Type"), _("Tax"), _("Applies")]
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(permission_required("payroll.view_payadjustment"), name="dispatch")
class PayrollSettingsPayAdjustmentTab(TemplateView):
    """
    The arrears and recovery tab: embeds the nav, which loads the list.
    """

    template_name = "cbv/payroll_settings/pay_adjustment_tab.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    permission_required("payroll.view_payslipautogenerate"), name="dispatch"
)
class PayrollSettingsAutoPayslipTab(TemplateView):
    """
    payslip auto generation tab content, embeds the existing nav + list
    """

    template_name = "cbv/payroll_settings/auto_payslip_tab.html"
