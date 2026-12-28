"""
This page handles the cbv methods for existing process
"""

import json
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlparse

from django import forms
from django.apps import apps
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.html import escape, escapejs
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views import View

from base.context_processors import intial_notice_period
from base.methods import eval_validate
from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own
from horilla.http.response import HorillaRedirect
from horilla.methods import (
    get_horilla_model_class,
    handle_no_permission,
    pin_posted_choice,
)
from horilla_views.cbv_methods import (
    RecordAccessMixin,
    hx_request_required,
    login_required,
    permission_required,
)
from horilla_views.generic.cbv.kanban import HorillaKanbanView
from horilla_views.generic.cbv.pipeline import Pipeline
from horilla_views.generic.cbv.views import (
    HorillaDetailedView,
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    HorillaSectionView,
    HorillaTabView,
    TemplateView,
)
from horilla_views.models import ActiveView
from notifications.signals import notify
from offboarding.cbv_decorators import (
    any_manager_can_enter,
    offboarding_manager_can_enter,
    offboarding_or_stage_manager_can_enter,
)
from offboarding.filters import (
    EmployeeTaskListFilter,
    PipelineEmployeeFilter,
    PipelineFilter,
    PipelineStageFilter,
)
from offboarding.forms import (
    PIPELINE_STEP_OK,
    OffboardingEmployeeForm,
    OffboardingForm,
    OffboardingStageForm,
    TaskForm,
    create_pipeline,
    update_pipeline,
)
from offboarding.models import (
    EmployeeTask,
    Offboarding,
    OffboardingEmployee,
    OffboardingStage,
    OffboardingTask,
)
from offboarding.scope import (
    CHANGE_PERM,
    can_add_to_offboarding,
    can_offboard_employee,
    can_view_offboarding,
    can_view_offboarding_employee,
    managed_offboarding_ids,
    manages_offboarding,
    manages_offboarding_task,
    may_cross_archived_stage,
    moving_to_stage,
    scope_stage_move,
    visible_offboarding_employees,
    visible_offboardings,
)


class OffboardingBoardMixin(RecordAccessMixin):
    """The pages of one offboarding, for the people who may open its board."""

    record_model = Offboarding
    record_rule = staticmethod(can_view_offboarding)
    refuse_missing = True


def offboarding_pipeline_modal_success_response(
    request, reload_page=False
) -> HttpResponse:
    """
    Close modals and refresh the Exit Process pipeline area without a full-page reload.

    Uses the pipeline nav filter form's apply button when present (preserves filters
    and active list/card view); otherwise falls back to HTMX-loading the tabs view.

    With reload_page=True (offboarding created/updated, so the tab bar itself
    changes) the whole Exit Process page content is re-fetched the same way the
    sidebar link does it, instead of refreshing only the active tab.
    """
    if reload_page:
        page_url_lit = f'"{escapejs(reverse("offboarding-pipeline"))}"'
        snippet = rf"""
<script>
(function () {{
  document.querySelectorAll(".oh-modal--show").forEach(function (el) {{
    el.classList.remove("oh-modal--show");
  }});
  if (typeof htmx !== "undefined") {{
    htmx.ajax("GET", {page_url_lit}, {{
      target: "#ohMainContent",
      select: "#ohMainContent > *",
      swap: "innerHTML show:window:top",
    }});
  }} else {{
    window.location.reload();
  }}
  var msgBtn = document.getElementById("reloadMessagesButton");
  if (msgBtn) {{
    msgBtn.click();
  }}
}})();
</script>
"""
        return HttpResponse(snippet)

    qs = urlparse(request.headers.get("HX-Current-URL", "") or "").query
    tab_url = reverse("get-offboarding-tab")
    if qs:
        tab_url = f"{tab_url}?{qs}"

    # json.dumps escapes quotes but NOT "</script>", so a crafted value
    # could close the script block that this literal is embedded in.
    # escapejs encodes angle brackets as \u003C/\u003E.
    tab_url_lit = f'"{escapejs(tab_url)}"'

    snippet = rf"""
<script>
(function () {{
  document.querySelectorAll(".oh-modal--show").forEach(function (el) {{
    el.classList.remove("oh-modal--show");
  }});
  var applyBtn =
    document.querySelector("#filterForm button#applyFilter") ||
    document.querySelector("#filterForm #applyFilter") ||
    document.getElementById("applyFilter");
  if (applyBtn) {{
    applyBtn.click();
  }} else if (typeof htmx !== "undefined") {{
    htmx.ajax("GET", {tab_url_lit}, {{ target: "#pipelineTabStrip", swap: "innerHTML" }});
  }}
  var msgBtn = document.getElementById("reloadMessagesButton");
  if (msgBtn) {{
    msgBtn.click();
  }}
}})();
</script>
"""
    return HttpResponse(snippet)


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    offboarding_manager_can_enter("offboarding.add_offboardingstage"), name="dispatch"
)
class OffboardingStageFormView(HorillaFormView):
    """
    form view for create button
    """

    form_class = OffboardingStageForm
    model = OffboardingStage
    new_display_title = _("Create Offboarding Stage")

    def dispatch(self, request, *args, **kwargs):
        # Creating a new stage requires knowing which offboarding process it
        # belongs to; with no pk (editing an existing stage) and no
        # offboarding_id, there's nothing sensible to show.
        if (
            request.method == "GET"
            and not kwargs.get("pk")
            and not request.GET.get("offboarding_id")
        ):
            return HttpResponse()
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        offboarding_id = self.request.GET.get("offboarding_id")
        if offboarding_id:
            self.form.fields["offboarding_id"].initial = offboarding_id
        self.form.fields["offboarding_id"].widget = forms.HiddenInput()
        if self.form.instance.pk:
            self.form_class.verbose_name = _("Update Offboarding Stage")
        return context

    def form_valid(self, form: OffboardingStageForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                message = _("Offboarding Stage Updated Successfully")
            else:
                message = _("Offboarding Stage Created Successfully")
            form.save()

            messages.success(self.request, message)
            return offboarding_pipeline_modal_success_response(self.request)

        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    any_manager_can_enter("offboarding.add_offboardingemployee"), name="dispatch"
)
class OffboardingStageAddEmployeeForm(HorillaFormView):
    """
    form view for create button
    """

    form_class = OffboardingEmployeeForm
    model = OffboardingEmployee
    new_display_title = _("Add Employee")

    def dispatch(self, request, *args, **kwargs):
        # Adding a new employee requires knowing which stage to add them to;
        # with no pk (editing an existing entry) and no stage_id, there's
        # nothing sensible to show.
        if (
            request.method == "GET"
            and not kwargs.get("pk")
            and not request.GET.get("stage_id")
        ):
            return HttpResponse()
        return super().dispatch(request, *args, **kwargs)

    def _requested_stage(self):
        return OffboardingStage.objects.filter(
            pk=self.request.GET.get("stage_id") or None
        ).first()

    def _may_manage(self, stage):
        """The caller may add to (or edit an entry in) ``stage``'s offboarding."""
        return stage is not None and can_add_to_offboarding(
            self.request.user, stage.offboarding_id
        )

    def get(self, request, *args, **kwargs):
        stage = self._requested_stage()
        existing = (
            OffboardingEmployee.objects.filter(pk=kwargs.get("pk")).first()
            if kwargs.get("pk")
            else None
        )
        if (stage is not None and not self._may_manage(stage)) or (
            existing is not None and not self._may_manage(existing.stage_id)
        ):
            messages.info(request, _("You don't have permission."))
            return HttpResponse(status=403)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        default_notice_period = (
            intial_notice_period(self.request)["get_initial_notice_period"]
            if intial_notice_period(self.request)["get_initial_notice_period"]
            else 0
        )
        end_date = datetime.today() + timedelta(days=default_notice_period)
        stage_id = self.request.GET["stage_id"]
        self.form.fields["stage_id"].initial = stage_id
        self.form.fields["notice_period_ends"].initial = end_date
        if self.form.instance.pk:
            self.form_class.verbose_name = _("Update Employee")
        return context

    def form_valid(self, form: OffboardingEmployeeForm) -> HttpResponse:
        stage_id = self.request.GET["stage_id"]
        stage = OffboardingStage.objects.get(id=stage_id)
        if form.is_valid():
            # Authorise what will be saved: the posted stage, the stage named
            # in the URL and, for an edit, the stage the entry is in now.
            stages = {stage, form.cleaned_data.get("stage_id")}
            if form.instance.pk:
                original = OffboardingEmployee.objects.filter(
                    pk=form.instance.pk
                ).first()
                stages.add(original.stage_id if original else None)
            stages.discard(None)
            if not all(self._may_manage(s) for s in stages):
                form.add_error(None, _("You do not manage this offboarding."))
                return self.form_invalid(form)
            if not can_offboard_employee(
                self.request.user, form.cleaned_data.get("employee_id")
            ):
                form.add_error(
                    "employee_id",
                    _(
                        "You cannot offboard an account with more privileges than yours."
                    ),
                )
                return self.form_invalid(form)
            if form.instance.pk:
                target = form.cleaned_data.get("stage_id")
                if original is None or not may_cross_archived_stage(
                    self.request.user, original, target
                ):
                    form.add_error(None, _("You don't have permission."))
                    return self.form_invalid(form)
                with moving_to_stage(
                    OffboardingEmployee.objects.filter(pk=original.pk), target
                ):
                    form.save()
                message = _("Updated Employee")
            else:
                message = _("Added Employee")
                instance = form.save()
                notify.send(
                    self.request.user.employee_get,
                    recipient=instance.employee_id.employee_user_id,
                    verb=gettext_noop(
                        "You have been added to the %(stage)s of %(offboarding_id)s"
                    ),
                    verb_params={
                        "stage": str(stage),
                        "offboarding_id": str(stage.offboarding_id),
                    },
                    redirect=reverse("offboarding-pipeline"),
                    icon="information",
                )
            messages.success(self.request, message)
            return offboarding_pipeline_modal_success_response(self.request)


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("offboarding.add_offboarding"), name="dispatch")
class OffboardingCreateFormView(HorillaFormView):
    """
    form view for create and edit offboarding
    """

    form_class = OffboardingForm
    model = Offboarding
    new_display_title = _("Create Offboarding")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.form.instance.pk:
            self.form_class.verbose_name = _("Update Offboarding")

        return context

    def form_valid(self, form: OffboardingForm) -> HttpResponse:
        if form.is_valid():
            if self.request.POST.get("validate_step") == "1":
                # "Next" on the first step of the wizard: the details are
                # valid, nothing is saved until the pipeline step is submitted.
                return HttpResponse(PIPELINE_STEP_OK)
            is_create = not form.instance.pk
            try:
                with transaction.atomic():
                    offboarding = form.save()
                    if is_create:
                        create_pipeline(offboarding, form.pipeline_stage_list)
                    elif form.pipeline_stage_list is not None:
                        update_pipeline(offboarding, form.pipeline_stage_list)
            except ProtectedError:
                form.add_error(
                    "pipeline_stages",
                    _("A stage that is still in use cannot be deleted."),
                )
                return self.form_invalid(form)
            message = _("Offboarding saved") if is_create else _("Offboarding Updated")

            messages.success(self.request, message)
            return offboarding_pipeline_modal_success_response(
                self.request, reload_page=True
            )

        return super().form_valid(form)

    def form_invalid(self, form):
        return self.render_to_response(self.get_context_data(form=form))


@method_decorator(login_required, name="dispatch")
@method_decorator(
    offboarding_or_stage_manager_can_enter("offboarding.add_offboardingtask"),
    name="dispatch",
)
class OffboardingTaskFormView(HorillaFormView):
    """
    form view for create and edit offboarding tasks
    """

    model = OffboardingTask
    form_class = TaskForm
    new_display_title = _("Create Task")

    def dispatch(self, request, *args, **kwargs):
        # This endpoint returns only the modal form fragment; a genuine
        # top-level browser navigation/reload should land on the real
        # Offboarding Pipeline page instead of showing the raw fragment.
        if request.headers.get("Sec-Fetch-Mode") == "navigate":
            return redirect(reverse("offboarding-pipeline"))
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self) -> dict:
        initial = super().get_initial()
        stage_id = self.request.GET.get("stage_id")
        employees = OffboardingEmployee.objects.filter(stage_id=stage_id)
        if stage_id:
            initial["stage_id"] = stage_id
            initial["tasks_to"] = employees
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        stage_id = self.request.GET.get("stage_id")
        employees = OffboardingEmployee.objects.filter(stage_id=stage_id)
        if self.form.instance.pk:
            self.form.fields["stage_id"].initial = stage_id
            self.form.fields["tasks_to"].initial = employees
            self.form.fields["tasks_to"].queryset = employees

            self.form_class.verbose_name = _("Update Task")

        return context

    def form_valid(self, form: TaskForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                message = _("Task Updated")
            else:
                message = _("Task Added")
            form.save()

            messages.success(self.request, message)
            return offboarding_pipeline_modal_success_response(self.request)
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
class ExitProcessDetailView(HorillaDetailedView):
    """
    detail view
    """

    model = OffboardingEmployee
    title = _("Details")
    header = {
        "title": "employee_id__get_full_name",
        "subtitle": "detail_subtitle",
        "avatar": "employee_id__get_avatar",
    }
    empty_template = "cbv/exit_process/detailed_page_empty.html"
    action_method = "detail_action_col"

    def dispatch(self, request, *args, **kwargs):
        record = (
            OffboardingEmployee.objects.filter(pk=kwargs.get("pk"))
            .select_related("stage_id")
            .first()
        )
        if record is not None and not can_view_offboarding_employee(
            request.user, record
        ):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    body = [
        (_("Email"), "employee_id__employee_work_info__email"),
        (_("Job Position"), "employee_id__employee_work_info__job_position_id"),
        (_("Contact"), "employee_id__phone"),
        (_("Notice Period start Date"), "notice_period_starts"),
        (_("Notice Period end Date"), "notice_period_ends"),
        (_("Stage"), "get_stage_col"),
        (_("Tasks"), "detail_view_task_custom", "custom_template"),
    ]
    cols = {
        "detail_view_task_custom": 12,
    }


def offboarding_view_type(request):
    """
    Return the requested list/card view type, else the saved one, else "list".
    """
    view_type = request.GET.get("view")
    if not view_type and request.user.is_authenticated:
        active_view = ActiveView.objects.filter(
            created_by=request.user, path=reverse("offboarding-pipeline-nav")
        ).first()
        view_type = active_view.type if active_view else None
    return view_type or "list"


def offboarding_content_url(offboarding_id, view_type, params):
    """
    Return the URL of an offboarding's board (stage lists or kanban) carrying
    the filter query from params.
    """
    query = params.copy()
    for key in ("referrer", "open_tab", "view"):
        query.pop(key, None)
    if view_type == "list":
        path = reverse(
            "get-offboarding-stage", kwargs={"offboarding_id": offboarding_id}
        )
    else:
        path = reverse("get-offboarding-kanban-stage", kwargs={"pk": offboarding_id})
    return f"{path}?{query.urlencode()}"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    any_manager_can_enter(
        "offboarding.view_offboarding", offboarding_employee_can_enter=True
    ),
    name="dispatch",
)
class OffboardingPipelineView(HorillaSectionView):
    """
    Offboarding Pipeline View
    """

    template_name = "cbv/exit_process/pipeline_view.html"
    view_url = reverse_lazy("get-offboarding-tab")
    view_container_id = "pipelineContainer"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    any_manager_can_enter(
        "offboarding.view_offboarding", offboarding_employee_can_enter=True
    ),
    name="dispatch",
)
class OffboardingPipelineNav(HorillaNavView):
    """
    Search, view type, filter and Create for the offboarding pipeline page.
    """

    nav_title = _("Exit Process")
    search_swap_target = "#pipelineTabStrip"
    search_url = reverse_lazy("get-offboarding-tab")
    filter_body_template = "cbv/exit_process/pipeline_filter.html"
    modern_filter = True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        if self.request.user.has_perm("offboarding.add_offboarding"):
            self.create_attrs = f"""
                hx-get="{reverse_lazy("create-offboarding")}"
                hx-target="#genericModalBody"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
            """

        self.view_types = [
            {
                "type": "list",
                "icon": "list-outline",
                "url": f'{reverse_lazy("get-offboarding-tab")}?view=list',
                "attrs": """
                    title ='List'
                """,
            },
            {
                "type": "card",
                "icon": "grid-outline",
                "url": f'{reverse_lazy("get-offboarding-tab")}?view=card',
                "attrs": """
                    title ='Card'
                """,
            },
        ]

    deep_link_keys = ("stage_type", "stage_type_exclude", "employee_id", "exit_reason")

    def get_context_data(self, **kwargs):

        context = super().get_context_data(**kwargs)
        params = self._effective_get_params()
        employee_filter = PipelineEmployeeFilter(params)
        pipeline_filter = PipelineFilter(params)
        stage_filter = PipelineStageFilter(params)
        context["deep_link_params"] = {
            key: params.get(key, "") for key in self.deep_link_keys
        }
        context["employee_filter"] = employee_filter
        context["pipeline_filter"] = pipeline_filter
        context["stage_filter"] = stage_filter

        # This Nav has no single filter_instance of its own (all three
        # filtersets above are combined into one panel), so the generic
        # custom_filter_fields/custom_filter_rows context
        # (HorillaNavView.get_context_data) is never populated -- expose
        # each filterset's own registry/restore-rows under its own key
        # instead, matching the namespaced builder each accordion uses
        # in the template.
        context["employee_custom_filter_fields"] = getattr(
            employee_filter, "custom_filter_fields", []
        )
        context["employee_custom_filter_rows"] = getattr(
            employee_filter, "custom_filter_rows", []
        )
        context["pipeline_custom_filter_fields"] = getattr(
            pipeline_filter, "custom_filter_fields", []
        )
        context["pipeline_custom_filter_rows"] = getattr(
            pipeline_filter, "custom_filter_rows", []
        )
        context["stage_custom_filter_fields"] = getattr(
            stage_filter, "custom_filter_fields", []
        )
        context["stage_custom_filter_rows"] = getattr(
            stage_filter, "custom_filter_rows", []
        )

        return context


def offboarding_pipeline_actions(request, offboarding):
    """
    Offboarding-level actions (Add Stage/Manage Stage Order/Edit/Delete)
    for the given offboarding - shared between PipeLineTabView (which used
    to put these in the tab bar's kebab) and OffboardingPipelineContentShell
    (which renders them inline in the pipeline content's own header instead).
    """
    actions = []
    if manages_offboarding(
        request.user, offboarding, "offboarding.add_offboardingstage"
    ):
        actions.append(
            {
                "action": _("Add Stage"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-get="{reverse("create-offboarding-stage")}?offboarding_id={offboarding.pk}"
                    hx-target="#genericModalBody"
                    style="cursor: pointer;"
                """,
            }
        )
        actions.append(
            {
                "action": _("Manage Stage Order"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-get="{reverse("update-stage-sequence",kwargs={"pk": offboarding.pk})}"
                    hx-target="#genericModalBody"
                    style="cursor: pointer;"
                """,
            }
        )
    if manages_offboarding(request.user, offboarding, "offboarding.change_offboarding"):
        actions.append(
            {
                "action": _("Edit"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-get="{reverse("update-offboarding", kwargs={"pk": offboarding.pk})}"
                    hx-target="#genericModalBody"
                    style="cursor: pointer;"
                """,
            }
        )
    if holds_permission_on(request.user, "offboarding.delete_offboarding", offboarding):
        actions.append(
            {
                "action": _("Delete"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#deleteConfirmation"
                    hx-get="{reverse('generic-delete')}?{urlencode({
                        'model': 'offboarding.Offboarding',
                        'pk': str(offboarding.pk),
                        'reload_target': '#applyFilter',
                    })}"
                    hx-target="#deleteConfirmationBody"
                    style="cursor: pointer;"
                """,
            }
        )
    return actions


@method_decorator(login_required, name="dispatch")
@method_decorator(
    any_manager_can_enter(
        "offboarding.view_offboarding", offboarding_employee_can_enter=True
    ),
    name="dispatch",
)
class PipeLineTabView(HorillaTabView):
    """
    Pipeline Tab View
    """

    filter_class = PipelineFilter
    template_name = "cbv/exit_process/offboarding_tabs.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        offboardings = visible_offboardings(
            self.request.user,
            self.filter_class(self.request.GET).qs.filter(is_active=True),
        )
        view_type = offboarding_view_type(self.request)
        self.tabs = []
        # Employees on each offboarding's board, not how many stages it has.
        # Run through PipelineEmployeeFilter too (same fields the per-stage
        # breakdown underneath already filters by -- stage_type, search, ...)
        # so a deep link like the dashboard's pipeline-stage tiles
        # (?stage_type=handover) narrows this tab badge the same way it
        # narrows every stage count on the board, instead of leaving it at
        # the full, unfiltered total no matter what's actually showing.
        employee_qs = PipelineEmployeeFilter(
            self.request.GET,
            queryset=visible_offboarding_employees(
                self.request.user,
                OffboardingEmployee.objects.filter(
                    stage_id__offboarding_id__in=offboardings.values_list(
                        "pk", flat=True
                    ),
                    stage_id__is_active=True,
                ),
            ),
        ).qs
        employee_counts = dict(
            employee_qs.values("stage_id__offboarding_id")
            .annotate(total=Count("id"))
            .values_list("stage_id__offboarding_id", "total")
        )
        for offboarding in offboardings:
            tab = {}
            tab["title"] = offboarding.title
            url = reverse("offboarding-pipeline-shell", kwargs={"pk": offboarding.pk})

            tab_params = self.request.GET.copy()
            tab_params["view"] = view_type
            tab["url"] = f"{url}?{tab_params.urlencode()}"
            tab["offboarding_id"] = offboarding.pk
            tab["content_url"] = offboarding_content_url(
                offboarding.pk, view_type, self.request.GET
            )

            tab["badge_label"] = _("Employees")
            tab["badge"] = employee_counts.get(offboarding.pk, 0)
            self.tabs.append(tab)

        context["tabs"] = self.tabs
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(
    any_manager_can_enter(
        "offboarding.view_offboarding", offboarding_employee_can_enter=True
    ),
    name="dispatch",
)
class OffboardingPipelineContentShell(OffboardingBoardMixin, TemplateView):
    """
    Shell rendered for a single offboarding's pipeline tab - shows the
    offboarding-level actions (previously the tab bar's own kebab) above
    an htmx-loaded embed of the existing list/kanban content.
    """

    template_name = "cbv/exit_process/offboarding_pipeline_shell.html"

    def dispatch(self, request, *args, **kwargs):
        if not Offboarding.objects.filter(pk=kwargs.get("pk")).exists():
            messages.error(request, _("No Offboarding found matching the query."))
            return HorillaRedirect(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        offboarding = Offboarding.objects.filter(pk=self.kwargs.get("pk")).first()
        view_type = offboarding_view_type(self.request)
        context["content_url"] = offboarding_content_url(
            offboarding.pk, view_type, self.request.GET
        )
        context["offboarding"] = offboarding
        context["nav_url"] = reverse(
            "offboarding-pipeline-tab-nav", kwargs={"pk": offboarding.pk}
        )
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(
    any_manager_can_enter(
        "offboarding.view_offboarding", offboarding_employee_can_enter=True
    ),
    name="dispatch",
)
class OffboardingPipelineTabNav(OffboardingBoardMixin, HorillaNavView):
    """
    Navbar of an offboarding's pipeline tab with the Add employee button and the
    offboarding actions.
    """

    template_name = "generic/inline_nav.html"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        offboarding_id = self.request.resolver_match.kwargs.get("pk")
        self.search_swap_target = f"#pipelineTabContent{offboarding_id}"
        offboarding = Offboarding.objects.filter(pk=offboarding_id).first()
        if offboarding:
            self.nav_title = offboarding.title

        if can_add_to_offboarding(self.request.user, offboarding):
            first_stage = (
                OffboardingStage.objects.filter(
                    offboarding_id=offboarding_id, is_active=True
                )
                .order_by("sequence")
                .first()
            )
            if first_stage:
                self.create_label = _("Add")
                self.create_attrs = f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-get="{first_stage.get_add_employee_url()}"
                    hx-target="#genericModalBody"
                """

        if offboarding:
            self.actions = offboarding_pipeline_actions(self.request, offboarding)


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    any_manager_can_enter(
        "offboarding.view_offboarding", offboarding_employee_can_enter=True
    ),
    name="dispatch",
)
class OffboardingPipelineStage(OffboardingBoardMixin, Pipeline):
    """
    Offboarding Pipeline Stage
    """

    record_kwarg = "offboarding_id"

    model = OffboardingEmployee
    filter_class = PipelineEmployeeFilter
    grouper = "stage_id"
    selected_instances_key_name = "OffboardingEmployeeRecords"
    template_name = "cbv/exit_process/stages.html"
    allowed_fields = [
        {
            "field": "stage_id",
            "model": OffboardingStage,
            "filter": PipelineStageFilter,
            "url": reverse_lazy("get-offboarding-employees-cbv"),
            "parameters": [
                "offboarding_stage_id={pk}",
                "offboarding_id={offboarding_id__pk}",
            ],
            "actions": [
                {
                    "action": _("Edit"),
                    "accessibility": "offboarding.cbv.accessibility.edit_stage_accessibility",
                    "attrs": """
                        hx-target="#genericModalBody"
                        hx-get="{get_update_url}"
                        data-toggle="oh-modal-toggle"
                        data-target="#genericModal"
                    """,
                },
                {
                    "action": _("Delete"),
                    "accessibility": "offboarding.cbv.accessibility.delete_stage_accessibility",
                    "attrs": """
                        data-target="#deleteConfirmation"
                        data-toggle="oh-modal-toggle"
                        hx-get="{get_delete_url}"
                        hx-target="#deleteConfirmationBody"
                    """,
                },
            ],
        }
    ]

    def get_queryset(self):
        queryset = super().get_queryset()
        # Only the leavers the reader may see are counted.
        visible = visible_offboarding_employees(
            self.request.user, OffboardingEmployee.objects.all()
        )
        queryset = queryset.annotate(
            employee_count=Count(
                "offboardingemployee",
                filter=Q(offboardingemployee__in=visible.values("pk")),
                distinct=True,
            )
        )
        self.queryset = queryset.order_by("sequence")
        return self.queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Deep links (dashboard cards/charts/notice-tracker rows, or this
        # tab's own Employee/Advanced filter panel) narrow which employees
        # match via PipelineEmployeeFilter -- when one of those is active,
        # only the stage(s) that actually contain a match should render
        # open, instead of every stage auto-expanding like a plain,
        # unfiltered visit does.
        is_filtered = bool(self.request.GET.get("custom_field")) or any(
            self.request.GET.get(name) for name in PipelineEmployeeFilter.base_filters
        )
        visible = visible_offboarding_employees(
            self.request.user, OffboardingEmployee.objects.all()
        )
        for stage in context["groups"]:
            stage_employees = PipelineEmployeeFilter(
                self.request.GET,
                queryset=visible.filter(stage_id=stage.pk),
            ).qs
            # get_queryset()'s own employee_count annotation counts every
            # employee in the stage, unfiltered -- PipelineStageFilter (this
            # grouper's own field_filter_class) has no stage_type/search/etc.
            # fields, so a deep link like the dashboard's pipeline-stage
            # tiles (?stage_type=handover) never touched it: every stage
            # kept showing its full, unfiltered count even once collapsed as
            # empty, instead of the 0 its own "no records" body agreed with.
            if is_filtered:
                stage.employee_count = stage_employees.count()
            stage.pipeline_open = not is_filtered or stage_employees.exists()
        return context


@method_decorator(login_required, name="dispatch")
class OffboardingKanbanView(OffboardingBoardMixin, HorillaKanbanView):
    """
    Offboarding Kanban View
    """

    model = OffboardingEmployee
    filter_class = PipelineEmployeeFilter
    group_filter_class = PipelineStageFilter
    group_key = "stage_id"
    records_per_page = 10
    show_kanban_confirmation = False
    # The tab badge counts employees (set server-side), not stage columns
    records_count_in_tab = False
    pre_move_check_url = reverse_lazy("offboarding-kanban-required-task-check")

    kanban_attrs = """
        hx-get='{get_individual_url}'
        hx-target='#genericModalBody'
        data-toggle = 'oh-modal-toggle'
        data-target="#genericModal"
        data-group-order='{ordered_group_json}'
    """

    group_actions = [
        {
            "action": "Edit",
            "accessibility": "offboarding.cbv.accessibility.edit_stage_accessibility",
            "attrs": """
                hx-target="#genericModalBody"
                hx-get="{get_update_url}"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
            """,
        },
        {
            "action": "Delete",
            "accessibility": "offboarding.cbv.accessibility.delete_stage_accessibility",
            "attrs": """
                data-target="#deleteConfirmation"
                data-toggle="oh-modal-toggle"
                hx-get="{get_delete_url}"
                hx-target="#deleteConfirmationBody"
            """,
        },
    ]

    details = {
        "image_src": "{employee_id__get_avatar}",
        "title": "{employee_id__get_full_name}",
        "Notice period start": "{notice_period_starts}",
        "Notice period end": "{notice_period_ends}",
    }

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.actions = [
            {
                "action": "Send Mail",
                "accessibility": "offboarding.cbv.accessibility.add_employee_accessibility",
                "attrs": """
                    data-target="#sendMailModal"
                    data-toggle="oh-modal-toggle"
                    hx-get="{get_mail_send_url}"
                    hx-target="#mail-content"
                """,
            },
            {
                "action": "Notes",
                "attrs": """
                    data-target="#genericSidebar"
                    data-toggle="oh-modal-toggle"
                    hx-get="{get_notes_url}"
                    hx-target="#genericOffCanvas"
                    onclick="$('#genericSidebar').addClass('oh-activity-sidebar--show')"
                """,
            },
            {
                "action": "get_archive_title",
                "accessibility": "offboarding.cbv.accessibility.archive_employee_accessibility",
                "attrs": """
                    data-target="#objectDetailsModal"
                    data-toggle="oh-modal-toggle"
                    hx-post="{get_archive_url}"
                    hx-target="#objectDetailsModalTarget"
                """,
            },
            {
                "action": "Edit",
                "accessibility": "offboarding.cbv.accessibility.edit_employee_accessibility",
                "attrs": """
                    data-target="#objectDetailsModal"
                    data-toggle="oh-modal-toggle"
                    hx-get="{get_edit_url}"
                    hx-target="#objectDetailsModalTarget"
                """,
            },
            {
                "action": "managing records",
                "accessibility": "offboarding.cbv.accessibility.edit_employee_accessibility",
                "attrs": """
                    data-target="#objectDetailsModal"
                    data-toggle="oh-modal-toggle"
                    hx-post="{get_managing_record_url}"
                    hx-target="#objectDetailsModalTarget"
                """,
            },
        ]

        if self.request.user.has_perm("offboarding.delete_offboardingemployee"):
            self.actions.append(
                {
                    "action": "Delete",
                    "accessibility": "offboarding.cbv.accessibility.add_employee_accessibility",
                    "attrs": f"""
                        hx-confirm="Do you want to delete this offboarding user?"
                        hx-post="{{get_delete_url}}"
                        hx-swap="none"
                        hx-on-htmx-after-request = "$(`#{self.view_id}`).find('.reload-record').click()"
                    """,
                },
            )

    def get_related_groups(self, *args, **kwargs):
        related_groups = super().get_related_groups(*args, **kwargs)
        off_id = self.kwargs.get("pk")
        if off_id:
            related_groups = related_groups.filter(offboarding_id=off_id)

        return related_groups

    def get_queryset(self):
        """The leavers the reader may see (as the list view does)."""
        self.queryset = visible_offboarding_employees(
            self.request.user, super().get_queryset()
        )
        return self.queryset

    def has_kanban_change_permission(self):
        # Scoped per offboarding in kanban_move_item (scope_stage_move).
        return True

    def get_kanban_writable_queryset(self):
        queryset = self.get_queryset()
        if holds_everywhere(self.request.user, CHANGE_PERM):
            return queryset
        return rows_or_own(
            self.request.user,
            queryset,
            queryset.filter(
                stage_id__offboarding_id__in=managed_offboarding_ids(self.request.user)
            ),
            CHANGE_PERM,
        )

    def kanban_move_item(self):
        """Move leavers between the stages of their offboarding. Same rules as
        the pipeline's stage change: the caller must manage that offboarding
        (or hold change_offboarding), archiving needs the permission and an
        account not above the caller's, and required tasks block a forward move."""
        from offboarding.views import _blocked_required_tasks_message, _movable_to_stage

        stage = self.resolve_kanban_group(self.request.POST.get("groupId"))
        if stage is None:
            messages.error(self.request, _("Invalid group."))
            return JsonResponse({"error": "Invalid group."}, status=400)
        order = self.get_kanban_order()
        if not order:
            messages.error(self.request, _("Missing order."))
            return JsonResponse({"error": "Missing order."}, status=400)
        employees = self.get_queryset().filter(pk__in=order)
        employees, refused = scope_stage_move(self.request.user, employees, stage)
        employees = _movable_to_stage(self.request, employees, stage)
        if refused or employees.count() != len(set(order)):
            messages.warning(
                self.request,
                _("Some employees were not moved: you do not manage that change."),
            )
        blocked = _blocked_required_tasks_message(employees, stage)
        if blocked:
            messages.error(self.request, blocked)
            return JsonResponse({"error": blocked}, status=409)
        with moving_to_stage(employees, stage):
            updated = self.assign_kanban_values(employees, order, group=stage)
        messages.success(self.request, _("Stage updated"))
        return JsonResponse({"status": "success", "updated": updated})


@method_decorator(login_required, name="dispatch")
class OffboardingKanbanRequiredTaskCheck(View):
    """
    Pre-move check for the offboarding kanban drag-and-drop: blocks forward
    stage moves while required tasks in the employee's current stage are
    incomplete. Wired up generically via OffboardingKanbanView.pre_move_check_url.
    """

    def get(self, request, *args, **kwargs):
        employee_pk = request.GET.get("objectId")
        target_stage_id = request.GET.get("groupId")
        offboarding_employee = OffboardingEmployee.objects.filter(
            pk=employee_pk
        ).first()
        target_stage = OffboardingStage.objects.filter(pk=target_stage_id).first()
        if not offboarding_employee or not target_stage:
            return JsonResponse({"blocked": False})
        if not can_view_offboarding_employee(request.user, offboarding_employee):
            return handle_no_permission(request)

        current_stage = offboarding_employee.stage_id
        if (
            not current_stage
            or current_stage.sequence is None
            or target_stage.sequence is None
        ):
            return JsonResponse({"blocked": False})

        pending_tasks = offboarding_employee.pending_required_tasks(current_stage)
        if pending_tasks.exists():
            task_titles = ", ".join(pending_tasks.values_list("title", flat=True))
            message = str(
                _(
                    "Complete the following required task(s) before "
                    "moving to the next stage: %(tasks)s"
                )
                % {"tasks": task_titles}
            )
            return JsonResponse({"blocked": True, "message": message})

        return JsonResponse({"blocked": False})


@method_decorator(login_required, name="dispatch")
class OffboardingEmployeeList(HorillaListView):
    """
    Offboarding Employee List View
    """

    model = OffboardingEmployee
    filter_class = PipelineEmployeeFilter
    filter_keys_to_remove = ["offboarding_stage_id", "offboarding_id"]
    next_prev = False
    quick_export = False
    filter_selected = False
    records_per_page = 10
    records_count_in_tab = False
    template_name = "cbv/exit_process/employee_list.html"
    custom_empty_template = "cbv/pipeline/empty.html"
    columns = [
        (_("Employee"), "employee_id", "employee_id__get_avatar"),
        (_("Notice Period"), "get_notice_period_col"),
        (_("Start Date"), "notice_period_starts"),
        (_("End Date"), "notice_period_ends"),
        (_("Stage"), "get_stage_col"),
        (_("Created At"), "get_created_at_date"),
        (_("Task Status"), "get_task_status_col"),
    ]

    action_method = """get_action_col"""

    header_attrs = {
        "action": """ style="width:180px !important;" """,
        "add_task_action": """ style="width:110px !important;" """,
        "get_stage_col": """ style="width:160px !important;" """,
    }

    row_attrs = """
        class = "fw-bold"
        hx-get='{get_individual_url}'
        hx-target='#genericModalBody'
        data-toggle = 'oh-modal-toggle'
        data-target="#genericModal"
    """
    bulk_update_fields = ["stage_id"]

    def dispatch(self, request, *args, **kwargs):
        # This endpoint returns only the pipeline's list/export fragment; a
        # genuine top-level browser navigation/reload should land on the
        # real Offboarding Pipeline page instead of showing the raw fragment.
        if request.headers.get("Sec-Fetch-Mode") == "navigate":
            return redirect(reverse("offboarding-pipeline"))
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        self.selected_instances_key_id = (
            f"OffboardingEmployeeRecords{self.request.GET.get('offboarding_stage_id')}"
        )
        return super().get(request, *args, **kwargs)

    def get_queryset(self, queryset=None, filtered=False, *args, **kwargs):
        if not getattr(self, "queryset", None):
            # The caller's company only, and only the offboardings they may see
            # (not every offboarding once they manage any one of them).
            qs = visible_offboarding_employees(
                self.request.user, OffboardingEmployee.objects.all()
            )
            self.queryset = super().get_queryset(qs, filtered, *args, **kwargs)
        return self.queryset

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.view_id = (
            f"offboardingStageContainer{self.request.GET.get('offboarding_stage_id')}"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        self.managing_offboarding_tasks = OffboardingTask.objects.filter(
            managers__employee_user_id=self.request.user
        ).values_list("pk", flat=True)
        self.request.managing_offboarding_tasks = self.managing_offboarding_tasks

        self.managing_offboarding_stages = OffboardingStage.objects.filter(
            managers__employee_user_id=self.request.user
        ).values_list("pk", flat=True)
        self.request.managing_offboarding_stages = self.managing_offboarding_stages

        self.managing_offboardings = Offboarding.objects.filter(
            managers__employee_user_id=self.request.user
        ).values_list("pk", flat=True)
        self.request.managing_offboardings = self.managing_offboardings

        stage = self.requested_stage()
        if stage and not can_view_offboarding(self.request.user, stage.offboarding_id):
            stage = None
        stage_id = stage.pk if stage else None
        context["stage"] = stage
        tasks = (
            OffboardingTask.objects.filter(stage_id=stage)
            if stage
            else OffboardingTask.objects.none()
        )
        header_attrs = dict(context.get("header_attrs") or {})
        for task in tasks:
            col_key = f"get_{task.pk}_task"
            col_width = max(150, len(task.title) * 7 + 130)
            header_attrs[col_key] = f'style="width:{col_width}px !important;"'
            context["columns"].append(
                (
                    f"""
                        <div class="group w-full flex items-center justify-between transition duration-300">
                            <span class="px-2 py-1 text-xs">
                                {escape(task.title)}
                            </span>
                            <div class="flex items-center transition duration-300 gap-1 p-1 rounded z-10 bg-white"
                                onclick="event.stopPropagation()"
                            >
                                <button
                                    hx-get="{reverse("offboarding-update-task",kwargs={"pk":task.pk})}"
                                    hx-target="#genericModalBody"
                                    data-toggle="oh-modal-toggle"
                                    data-target="#genericModal"
                                    class="oh-hover-btn__small"
                                    title="{_('Edit')}"
                                >
                                    <ion-icon name="create-outline"></ion-icon>
                                </button>
                                <a
                                    hx-get="{reverse("generic-delete")}?model=offboarding.OffboardingTask&pk={task.id}"
                                    hx-target="#deleteConfirmationBody"
                                    data-target="#deleteConfirmation"
                                    data-toggle="oh-modal-toggle"
                                    class="oh-hover-btn__small"
                                    title="{_('Delete')}"
                                >
                                    <ion-icon name="trash-outline"></ion-icon>
                                </a>
                            </div>
                        </div>
                    """,
                    col_key,
                )
            )
        context["header_attrs"] = header_attrs
        if stage and (
            holds_permission_on(
                self.request.user, "offboarding.add_offboardingtask", stage
            )
            or stage.offboarding_id_id in managed_offboarding_ids(self.request.user)
        ):
            context["columns"].append(
                (
                    f"""
                        <button
                            class="px-3 py-1.5 bg-primary-100 text-primary-600 text-xs font-medium rounded-md inline-flex items-center gap-1 hover:bg-primary-600 hover:text-white transition duration-300"
                            data-toggle="oh-modal-toggle"
                            data-target="#genericModal"
                            hx-get="{reverse('offboarding-add-task')}?stage_id={stage_id}"
                            hx-target="#genericModalBody"
                            >
                            <ion-icon name="add-outline"></ion-icon>
                            {_('Task')}
                        </button>
                        <script>
                            (function() {{
                                var span = document.currentScript.closest('span.w-max');
                                if (span) {{
                                    span.style.width = '100%';
                                    span.style.justifyContent = 'center';
                                }}
                            }})();
                        </script>
                        """,
                    "add_task_action",
                )
            )
        return context

    def requested_stage(self):
        """The stage named by the address of this list."""
        stage_id = self.request.GET.get("offboarding_stage_id") or ""
        if not stage_id.isdigit():
            return None
        return OffboardingStage.objects.filter(pk=stage_id).first()

    def may_move_employees(self, stage):
        user = self.request.user
        return holds_permission_on(
            user, CHANGE_PERM, stage
        ) or stage.offboarding_id_id in managed_offboarding_ids(user)

    def updatable_tasks(self, stage):
        """The tasks of ``stage`` whose status the caller may set."""
        user = self.request.user
        tasks = OffboardingTask.objects.filter(stage_id=stage)
        if holds_permission_on(user, CHANGE_PERM, stage) or holds_permission_on(
            user, "offboarding.change_employeetask", stage
        ):
            return list(tasks)
        return [task for task in tasks if manages_offboarding_task(user, task)]

    def bulk_update_accessibility(self):
        """Asked for the stage of the address: its leavers may be moved, or the
        status of one of its tasks may be set."""
        stage = self.requested_stage()
        return stage is not None and bool(
            self.may_move_employees(stage) or self.updatable_tasks(stage)
        )

    def get_bulk_form(self):
        form = super().get_bulk_form()
        stage = self.requested_stage()
        form.fields["stage_id"].queryset = form.fields["stage_id"].queryset.filter(
            offboarding_id=stage.offboarding_id
        )

        for task in self.updatable_tasks(stage):
            form.fields[f"bulk_task_status_{task.pk}"] = forms.ChoiceField(
                choices=[
                    ("", "----------"),
                ]
                + list(EmployeeTask.statuses),
                label=task.title,
                required=False,
                widget=forms.Select(attrs={"class": "oh-select oh-select-2 w-100"}),
            )

        if not self.may_move_employees(stage):
            del form.fields["stage_id"]

        return form

    def handle_bulk_submission(self, request):
        if not self.bulk_update_accessibility():
            return super().handle_bulk_submission(request)
        from offboarding.views import _blocked_required_tasks_message, _movable_to_stage

        # The stage is resolved once, before anything is written, and the form
        # gets back the stage that was checked.
        stage = self.requested_stage()
        try:
            target, post = pin_posted_choice(
                request.POST,
                "stage_id",
                OffboardingStage.objects.filter(offboarding_id=stage.offboarding_id),
            )
        except ValidationError:
            messages.error(request, _("Stage not found"))
            return HorillaFormView.HttpResponse()
        if target and not self.may_move_employees(stage):
            target = None
            del post["stage_id"]

        # Only the leavers of the stage the caller was authorised on are
        # touched, whatever ids were posted.
        instance_ids = eval_validate(request.POST.get("instance_ids", "[]"))
        employees = visible_offboarding_employees(
            request.user,
            OffboardingEmployee.objects.filter(pk__in=instance_ids, stage_id=stage),
        )
        instance_ids = list(employees.values_list("pk", flat=True))
        valid_status = dict(EmployeeTask.statuses)
        for task in self.updatable_tasks(stage):
            status = request.POST.get(f"bulk_task_status_{task.pk}")
            if status in valid_status:
                EmployeeTask.objects.filter(
                    employee_id__in=instance_ids, task_id=task
                ).update(status=status)

        # Moving follows the same rules as the board and the stage menu.
        if target:
            employees, refused = scope_stage_move(request.user, employees, target)
            if refused:
                messages.warning(
                    request,
                    _("Some employees were not moved: you do not manage that change."),
                )
            employees = _movable_to_stage(request, employees, target)
            blocked = _blocked_required_tasks_message(employees, target)
            if blocked:
                messages.error(request, blocked)
                employees = employees.none()
            instance_ids = list(employees.values_list("pk", flat=True))
        post["instance_ids"] = json.dumps(instance_ids)
        request.POST = post
        if target is None:
            return super().handle_bulk_submission(request)
        with moving_to_stage(employees, target):
            return super().handle_bulk_submission(request)


@method_decorator(login_required, name="dispatch")
class DashboardTaskListview(HorillaListView):
    """
    For dashboard task status table
    """

    # view_id = "view-container"

    model = OffboardingEmployee
    filter_class = PipelineEmployeeFilter
    bulk_select_option = False
    view_id = "dashboard_task_status"
    show_toggle_form = False

    def get_queryset(self):
        """
        Returns a filtered queryset of records assigned to a specific employee
        """

        qs = visible_offboarding_employees(
            self.request.user, OffboardingEmployee.objects.all()
        )
        queryset = super().get_queryset(queryset=qs)
        return queryset

    columns = [
        ("Employee", "employee_id", "employee_id__get_avatar"),
        ("Stage", "stage_id"),
        ("Task Status", "get_task_status_col"),
    ]


def visible_employee_tasks(request):
    """
    Employee tasks the requesting user is allowed to see
    """
    queryset = EmployeeTask.objects.all()
    if holds_everywhere(request.user, "offboarding.view_offboarding"):
        return queryset
    employee = request.user.employee_get
    return rows_or_own(
        request.user,
        queryset,
        queryset.filter(
            Q(task_id__managers=employee)
            | Q(task_id__stage_id__managers=employee)
            | Q(task_id__stage_id__offboarding_id__managers=employee)
        ).distinct(),
        "offboarding.view_offboarding",
    )


@method_decorator(login_required, name="dispatch")
@method_decorator(
    any_manager_can_enter("offboarding.view_offboarding"), name="dispatch"
)
class EmployeeTasksPage(TemplateView):
    """
    Page shell for the offboarding task list
    """

    template_name = "cbv/employee_tasks/employee_tasks.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    any_manager_can_enter("offboarding.view_offboarding"), name="dispatch"
)
class EmployeeTasksNav(HorillaNavView):
    """
    Search and filter bar of the offboarding task list
    """

    nav_title = _("Offboarding Tasks")
    filter_instance = EmployeeTaskListFilter()
    filter_form_context_name = "form"
    filter_body_template = "cbv/employee_tasks/employee_task_filter.html"
    search_swap_target = "#listContainer"
    modern_filter = True

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("employee-tasks-list")


@method_decorator(login_required, name="dispatch")
@method_decorator(
    any_manager_can_enter("offboarding.view_offboarding"), name="dispatch"
)
class EmployeeTasksList(HorillaListView):
    """
    List of offboarding employee tasks
    """

    model = EmployeeTask
    filter_class = EmployeeTaskListFilter
    view_id = "employeeTasksContainer"
    filter_selected = False
    bulk_select_option = False
    bulk_update = False
    quick_export = False

    columns = [
        (
            _("Employee"),
            "employee_id__employee_id",
            "employee_id__employee_id__get_avatar",
        ),
        (_("Task"), "task_id__title"),
        (_("Stage"), "task_id__stage_id__title"),
        (_("Offboarding"), "task_id__stage_id__offboarding_id__title"),
        (_("Status"), "get_status_display"),
    ]

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("employee-tasks-list")

    def get_queryset(self, queryset=None, filtered=False, *args, **kwargs):
        qs = super().get_queryset(queryset, filtered, *args, **kwargs)
        return qs.filter(pk__in=visible_employee_tasks(self.request).values("pk"))


if apps.is_installed("asset"):

    @method_decorator(login_required, name="dispatch")
    @method_decorator(
        any_manager_can_enter("offboarding.view_offboarding"), name="dispatch"
    )
    class DashboardNotReturndAsssets(HorillaListView):
        """
        For dashboard task status table
        """

        bulk_select_option = False
        view_id = "dashboard_task_status"
        show_toggle_form = False

        def __init__(self, *args, **kwargs):
            AssetAssignment = get_horilla_model_class(
                app_label="asset", model="assetassignment"
            )
            self.model = AssetAssignment  # 809
            super().__init__(*args, **kwargs)

        def get_queryset(self):
            """
            Returns a filtered queryset of records assigned to a specific employee
            """

            offboarding_employees = visible_offboarding_employees(
                self.request.user, OffboardingEmployee.objects.all()
            ).values("employee_id")
            qs = self.model.objects.filter(
                return_status__isnull=True,
                assigned_to_employee_id__in=offboarding_employees,
            )
            queryset = (
                super().get_queryset().filter(id__in=qs.values_list("id", flat=True))
            )
            return queryset

        columns = [
            (
                "Employee",
                "assigned_to_employee_id__get_full_name",
                "assigned_to_employee_id__get_avatar",
            ),
            ("Asset", "asset_id__asset_name"),
            ("Reminder", "get_send_mail_employee_link"),
        ]

        row_attrs = """
                    onclick="
                    localStorage.setItem('activeTabAsset','#tab_2');
                    window.location.href='{get_asset_of_offboarding_employee}'"
                    """


if apps.is_installed("pms"):

    @method_decorator(login_required, name="dispatch")
    @method_decorator(
        any_manager_can_enter("offboarding.view_offboarding"), name="dispatch"
    )
    class DashboardFeedbackView(HorillaListView):
        """
        For dashboard task status table
        """

        bulk_select_option = False
        view_id = "dashboard_task_status"
        show_toggle_form = False

        columns = [
            ("Employee", "employee_id__get_full_name", "employee_id__get_avatar"),
            ("Feedback", "review_cycle"),
            ("Status", "status"),
        ]

        def __init__(self, *args, **kwargs):
            self.Feedback = get_horilla_model_class(app_label="pms", model="feedback")
            self.model = self.Feedback  # 809
            super().__init__(*args, **kwargs)

        def get_queryset(self):
            """
            Returns a filtered queryset of records assigned to a specific employee
            """
            offboarding_employees = visible_offboarding_employees(
                self.request.user, OffboardingEmployee.objects.all()
            )
            qs = self.model.objects.filter(
                employee_id__in=offboarding_employees.values("employee_id")
            ).exclude(status="Closed")
            queryset = (
                super().get_queryset().filter(id__in=qs.values_list("id", flat=True))
            )
            return queryset
