from typing import Any

from django.contrib import messages
from django.http import HttpResponse
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from horilla_views.cbv_methods import login_required, permission_required
from horilla_views.generic.cbv.views import (
    HorillaCardView,
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    TemplateView,
)
from payroll.filters import DeductionFilter
from payroll.forms.component_forms import DeductionForm
from payroll.models.models import Deduction
from payroll.views.component_formula_views import library_return_to


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required(perm="payroll.view_deduction"), name="dispatch")
class DeductionView(TemplateView):

    template_name = "cbv/deduction/deduction.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required(perm="payroll.view_deduction"), name="dispatch")
class DeductionNav(HorillaNavView):
    """
    Nav bar
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("deduction-view-list")
        if self.request.user.has_perm("payroll.add_deduction"):
            self.create_attrs = f"""
                            hx-get="{reverse('create-deduction')}"
                            data-toggle="oh-modal-toggle"
                            data-target="#objectCreateModal"
                            hx-target="#objectCreateModalTarget"
                            hx-swap="innerHTML"
                            """
            # Which page this nav is embedded in, so loading a
            # component returns there rather than always landing on
            # Allowances. Both standalone pages and the two
            # payroll-settings tabs share these navs.
            library_from = library_return_to(self.request, "deduction")
            # Same chooser as the Allowances nav -- it covers both kinds, and
            # a deduction like PF or GOSI is the more error-prone half.
            self.actions = [
                {
                    "action": _("Add from library"),
                    "attrs": f"""
                        data-toggle="oh-modal-toggle"
                        data-target="#objectCreateModal"
                        hx-get="{reverse('component-library')}?from={library_from}"
                        hx-target="#objectCreateModalTarget"
                        hx-swap="innerHTML"
                        """,
                },
            ]
        self.view_types = [
            {
                "type": "list",
                "icon": "list-outline",
                "url": reverse("deduction-view-list"),
                "attrs": f"""
                            title='{_("List")}'
                            """,
            },
            {
                "type": "card",
                "icon": "grid-outline",
                "url": reverse("deduction-view-card"),
                "attrs": f"""
                            title='{_("Card")}'
                            """,
            },
        ]

    nav_title = _("Deductions")
    filter_body_template = "cbv/deduction/filter.html"
    filter_instance = DeductionFilter()
    filter_form_context_name = "form"
    search_swap_target = "#deductionListContainer"
    # The page embeds this nav above an empty #listContainer and never fetches
    # into it. apply_first_filter=True (the default) tells the nav "whoever
    # embedded me already fetched the content", so nothing did -- the list
    # stayed blank until a save or a filter happened to trigger a reload.
    apply_first_filter = False
    template_name = "generic/inline_nav.html"
    # Modern slide-over filter panel (generic/inline_nav.html's own
    # {% if modern_filter %} branch) -- same treatment as every other
    # panel this session. DeductionFilter has no FK/M2M fields, so no
    # ajax_fields are needed here.
    modern_filter = True


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required(perm="payroll.view_deduction"), name="dispatch")
class DeductionListView(HorillaListView):
    """
    list view for deduction tab
    """

    model = Deduction
    filter_class = DeductionFilter

    # See AllowanceListView's matching attribute: "from" tracks which page
    # embeds this list's nav, not a real filter.
    filter_keys_to_remove = ["from"]

    bulk_update_fields = [
        "specific_employees",
        "exclude_employees",
        "is_pretax",
        "is_fixed",
        "amount",
        "based_on",
        "rate",
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "deduct-container"
        if self.request.user.has_perm(
            "payroll.change_deduction"
        ) or self.request.user.has_perm("payroll.delete_deduction"):
            self.action_method = "deduct_actions"
        else:
            self.action_method = None
        self.search_url = reverse("deduction-view-list")

    row_attrs = """
                {diff_cell}
                hx-get="{get_update_url}"
                hx-target="#objectUpdateModalTarget"
                data-target="#objectUpdateModal"
                data-toggle="oh-modal-toggle"
                hx-swap="innerHTML"
                """

    row_status_indications = [
        (
            "pretax--dot",
            _("Pretax"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=is_pretax]').val('true');
                $('[name=is_fixed]').val('unknown').change();
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "fixed--dot",
            _("Fixed"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=is_fixed]').val('true');
                $('[name=is_pretax]').val('unknown').change();
                $('#applyFilter').click();

            "
            """,
        ),
        (
            "not-fixed--dot",
            _("Not Fixed"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=is_fixed]').val('false');
                $('[name=is_pretax]').val('unknown').change();
                $('#applyFilter').click();

            "
            """,
        ),
    ]

    # row_status_class = "pretax-{is_pretax} fixed-{is_fixed}"

    columns = [
        (_("Deduction"), "title"),
        (_("Code"), "code"),
        (_("Type"), "get_type_col"),
        (_("Calculation"), "get_calculation_col"),
        (_("Applied To"), "get_applied_to_col"),
    ]

    header_attrs = {
        "title": """style="width:180px !important;" """,
        "excluded_employees_col": """ style="width:180px !important;" """,
    }

    sortby_mapping = [
        (_("Deduction"), "title"),
        (_("Amount"), "amount"),
    ]

    def get_queryset(self):
        queryset = super().get_queryset()
        # queryset = queryset.exclude(only_show_under_employee=True)
        return queryset.exclude(only_show_under_employee=True).exclude(is_system=True)


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required(perm="payroll.view_deduction"), name="dispatch")
class DeductionCardView(HorillaCardView):
    """
    card view
    """

    model = Deduction
    filter_class = DeductionFilter

    # See AllowanceListView's matching attribute: "from" tracks which page
    # embeds this list's nav, not a real filter.
    filter_keys_to_remove = ["from"]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "deduct-container"
        # if self.request.user.has_perm(
        #     "payroll.change_deduction"
        # ) or self.request.user.has_perm("payroll.change_deduction"):
        #     self.action_method = "deduct_actions"
        # else:
        #     self.action_method = None
        # self.search_url = reverse("deduction-view-card")

    def get_queryset(self):
        queryset = super().get_queryset()
        # Generated lines belong to one employee and the standard pay items are always applied: neither is a component to configure, so neither is listed.
        queryset = queryset.exclude(only_show_under_employee=True).exclude(
            is_system=True
        )
        return queryset

    details = {
        "image_src": "get_avatar",
        "title": "{title}",
        "subtitle": "Amount : <br> {amount_col} <br> Is Pretax : {get_is_pretax_display} <br> One Time deduction : {get_one_time_deduction}",
    }

    card_status_indications = [
        (
            "pretax--dot",
            _("Pretax"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=is_pretax]').val('true');
                $('[name=is_fixed]').val('unknown').change();
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "fixed--dot",
            _("Fixed"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=is_fixed]').val('true');
                $('[name=is_pretax]').val('unknown').change();
                $('#applyFilter').click();

            "
            """,
        ),
        (
            "not-fixed--dot",
            _("Not Fixed"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=is_fixed]').val('false');
                $('[name=is_pretax]').val('unknown').change();
                $('#applyFilter').click();

            "
            """,
        ),
    ]

    card_attrs = """
                hx-get="{get_update_url}"
                data-toggle="oh-modal-toggle"
                data-target="#objectUpdateModal"
                hx-target="#objectUpdateModalTarget"
                hx-swap="innerHTML"
                """

    actions = [
        {
            "action": _("Edit"),
            "attrs": """
            class="oh-dropdown__link"
            data-toggle="oh-modal-toggle"
            data-target="#objectUpdateModal"
            hx-target="#objectUpdateModalTarget"
            hx-get="{get_update_url}"
            hx-swap="innerHTML"
            """,
        },
        {
            "action": _("Delete"),
            "attrs": """
                    onclick="event.stopPropagation()"
                    hx-get="{get_delete_url}?model=payroll.Deduction&pk={pk}"
                    data-toggle="oh-modal-toggle"
                    data-target="#deleteConfirmation"
                    hx-target="#deleteConfirmationBody"
                    class="oh-dropdown__link"
                    style="cursor: pointer;"

                    """,
        },
    ]


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("payroll.add_deduction"), name="dispatch")
class DeductionFormView(HorillaFormView):
    """
    Form view for Deduction creation and update.
    """

    model = Deduction
    form_class = DeductionForm
    new_display_title = _("Create Deduction")
    template_name = "payroll/deduction/deduction_form.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Section layout, formula chips and any saved extra conditions. Built
        # in payroll/forms/component_layout.py so both component forms lay out
        # the same way and a new field cannot go unrendered.
        from payroll.forms.component_layout import form_context

        context.update(form_context(self.form, Deduction))
        return context

    def form_valid(self, form: DeductionForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                msg = _("Deduction updated.")
            else:
                msg = _("Deduction created.")
            form.save()
            messages.success(self.request, msg)
            return self.HttpResponse(targets_to_reload=["#applyFilter"])
        return super().form_valid(form)
