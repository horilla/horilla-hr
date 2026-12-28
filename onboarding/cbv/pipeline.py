"""
onboarding/cbv/pipeline.py
"""

import json
import re
from typing import Any

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.html import escape
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView

from base.methods import eval_validate
from horilla.company_scope import (
    holds_everywhere,
    holds_permission_on,
    rows_or_own,
    work_where_held,
)
from horilla.http.response import HorillaRedirect
from horilla.methods import handle_no_permission, pin_posted_choice
from horilla_views.cbv_methods import (
    RecordAccessMixin,
    hx_request_required,
    login_required,
    render_template,
)
from horilla_views.generic.cbv.kanban import HorillaKanbanView
from horilla_views.generic.cbv.pipeline import Pipeline
from horilla_views.generic.cbv.views import (
    HorillaDetailedView,
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    HorillaTabView,
)
from horilla_views.models import ActiveView
from onboarding import filters as onboarding_filters
from onboarding import forms
from onboarding import models as onboarding_models
from onboarding.access import (
    can_view_onboarding_candidate,
    can_view_onboarding_recruitment,
    manages_candidate,
    manages_stage,
    manages_task,
    visible_onboarding_candidates,
    visible_onboarding_recruitments,
)
from onboarding.cbv_decorators import all_manager_can_enter, stage_manager_can_enter
from onboarding.templatetags.onboardingfilters import stage_manages
from recruitment import models as recruitment_models
from recruitment.methods import recruitment_manages


class OnboardingRecruitmentMixin(RecordAccessMixin):
    """The onboarding pages of one recruitment, for the people who may read it."""

    record_model = recruitment_models.Recruitment
    record_kwarg = "rec_id"
    record_rule = staticmethod(can_view_onboarding_recruitment)
    refuse_missing = True


def onboarding_view_type(request):
    """
    Return the requested list/card view type, else the saved one, else "list".
    """
    view_type = request.GET.get("view")
    if not view_type and request.user.is_authenticated:
        active_view = ActiveView.objects.filter(
            created_by=request.user, path=reverse("cbv-pipeline-nav-onboarding")
        ).first()
        view_type = active_view.type if active_view else None
    return view_type or "list"


def onboarding_content_url(rec_id, view_type, params):
    """
    Return the URL of a recruitment's onboarding board (stage lists or
    kanban) carrying the filter query from params.
    """
    query = params.copy()
    for key in ("referrer", "open_tab", "view"):
        query.pop(key, None)
    if view_type == "card":
        path = reverse("candidate-card-cbv-onboarding", kwargs={"pk": rec_id})
    else:
        path = reverse("get-stages-onboarding", kwargs={"recruitment_id": rec_id})
    return f"{path}?{query.urlencode()}"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class PipelineView(TemplateView):
    """
    PipelineView
    """

    template_name = "cbv/pipeline/onboarding/pipeline.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class PipelineNav(HorillaNavView):
    """
    Search, view type and filter for the onboarding pipeline page.
    """

    search_url = reverse_lazy("cbv-pipeline-tab-onboarding")
    nav_title = _("Onboarding Tasks")
    search_swap_target = "#pipelineTabStrip"
    filter_body_template = "cbv/pipeline/onboarding/filters.html"
    filter_instance = onboarding_filters.RecruitmentFilter()
    filter_form_context_name = "form"
    modern_filter = True

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)

        self.view_types = [
            {
                "type": "list",
                "icon": "list-outline",
                "url": f'{reverse_lazy("cbv-pipeline-tab-onboarding")}?view=list',
                "attrs": """
                    title ='List'
                """,
            },
            {
                "type": "card",
                "icon": "grid-outline",
                "url": f'{reverse_lazy("cbv-pipeline-tab-onboarding")}?view=card',
                "attrs": """
                    title ='Card'
                """,
            },
        ]

    def get_context_data(self, **kwargs):
        """
        context data
        """
        context = super().get_context_data(**kwargs)
        params = self._effective_get_params()
        pipeline_candidate_filter = onboarding_filters.PipelineCandidateFilter(params)
        context["stage_filter_obj"] = onboarding_filters.OnboardingStageFilter(params)
        context["candidate_filter_obj"] = onboarding_filters.OnboardingCandidateFilter(
            params
        )
        context["pipeline_candidate_filter"] = pipeline_candidate_filter
        context["candidate_custom_filter_fields"] = getattr(
            pipeline_candidate_filter, "custom_filter_fields", []
        )
        context["candidate_custom_filter_rows"] = getattr(
            pipeline_candidate_filter, "custom_filter_rows", []
        )
        return context


def recruitment_pipeline_actions_onboarding(request, rec):
    """
    Recruitment-level actions (Add Stage/Manage Stage Order)
    for the given recruitment's onboarding pipeline - shared between
    RecruitmentTabView (which used to put these in the tab bar's kebab)
    and RecruitmentPipelineContentShell (which renders them inline in the
    pipeline content's own header instead).
    """
    actions = []
    if holds_permission_on(
        request.user, "onboarding.add_onboardingstage", rec
    ) or recruitment_manages(request, rec):
        actions.append(
            {
                "action": _("Add Stage"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-get="{reverse("stage-creation", kwargs={"obj_id": rec.pk})}"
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
                    hx-get="{reverse("onboarding-stage-sequence-update", kwargs={"pk": rec.pk})}"
                    hx-target="#genericModalBody"
                    style="cursor: pointer;"
                """,
            }
        )
    return actions


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class RecruitmentTabView(HorillaTabView):
    """
    RecruitmentTabView
    """

    template_name = "cbv/pipeline/onboarding/recruitment_tabs.html"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        recruitments = visible_onboarding_recruitments(
            self.request.user,
            onboarding_filters.RecruitmentFilter(self.request.GET).qs.filter(
                is_active=True
            ),
        )
        view_type = onboarding_view_type(self.request)
        self.tabs = []
        candidate_stage_qs = onboarding_filters.PipelineCandidateFilter(
            self.request.GET,
            queryset=onboarding_models.CandidateStage.objects.filter(
                onboarding_stage_id__recruitment_id__in=recruitments.values_list(
                    "pk", flat=True
                ),
                onboarding_stage_id__is_active=True,
            ),
        ).qs
        candidate_counts = dict(
            candidate_stage_qs.order_by()
            .values("onboarding_stage_id__recruitment_id")
            .annotate(total=Count("candidate_id", distinct=True))
            .values_list("onboarding_stage_id__recruitment_id", "total")
        )
        for rec in recruitments:
            tab = {}
            tab["title"] = rec
            url = reverse("onboarding-pipeline-shell", kwargs={"rec_id": rec.pk})
            tab["url"] = f"{url}?view={view_type}"
            tab["rec_id"] = rec.pk
            tab["content_url"] = onboarding_content_url(
                rec.pk, view_type, self.request.GET
            )

            tab["badge_label"] = _("Candidates")
            tab["badge"] = candidate_counts.get(rec.pk, 0)
            self.tabs.append(tab)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class RecruitmentCandidateNav(OnboardingRecruitmentMixin, HorillaNavView):
    """
    Bar of a recruitment's onboarding tab with the recruitment actions.
    """

    template_name = "generic/inline_nav.html"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        rec_id = self.request.resolver_match.kwargs.get("rec_id")
        self.search_swap_target = f"#pipelineTabContent{rec_id}"

        rec = recruitment_models.Recruitment.objects.filter(pk=rec_id).first()
        if rec:
            self.nav_title = str(rec)
            self.actions = recruitment_pipeline_actions_onboarding(self.request, rec)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class RecruitmentPipelineContentShell(OnboardingRecruitmentMixin, TemplateView):
    """
    Shell rendered for a single recruitment's onboarding pipeline tab: its
    own bar (RecruitmentCandidateNav) and an htmx-loaded list/kanban board.
    """

    template_name = "cbv/pipeline/onboarding/recruitment_pipeline_shell.html"

    refuse_missing = False  # get_context_data answers for an unknown id

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except Http404:
            return HorillaRedirect(
                request, message=_("Requested object does not exist")
            )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rec = get_object_or_404(
            recruitment_models.Recruitment, pk=self.kwargs.get("rec_id")
        )
        view_type = onboarding_view_type(self.request)
        context["content_url"] = onboarding_content_url(
            rec.pk, view_type, self.request.GET
        )
        context["rec_id"] = rec.pk
        context["nav_url"] = reverse(
            "onboarding-pipeline-tab-nav", kwargs={"rec_id": rec.pk}
        )
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class CandidatePipeline(OnboardingRecruitmentMixin, Pipeline):
    """
    CandidatePipeline
    """

    record_kwarg = "recruitment_id"

    model = onboarding_models.CandidateStage
    filter_class = onboarding_filters.OnboardingCandidateFilter
    grouper = "onboarding_stage_id"
    selected_instances_key_name = "selectedCandidateRecords"
    template_name = "cbv/pipeline/onboarding/stages_v2.html"
    allowed_fields = [
        {
            "field": "onboarding_stage_id",
            "model": onboarding_models.OnboardingStage,
            "filter": onboarding_filters.OnboardingStageFilter,
            "url": reverse_lazy("candidate-lists-cbv-onboarding"),
            "parameters": [
                "onboarding_stage_id={pk}",
                "recruitment_id={recruitment_id__pk}",
            ],
            "actions": [
                {
                    "action": _("Edit"),
                    "accessibility": "onboarding.cbv.accessibility.edit_stage_accessibility",
                    "attrs": """
                    hx-target="#genericModalBody"
                    hx-get="{edit_stage_path}"
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                """,
                },
                {
                    "action": _("Bulk Mail"),
                    "attrs": """
                    hx-target="#objectCreateModalTarget"
                    hx-get="{bulk_send_mail_path}"
                    data-toggle="oh-modal-toggle"
                    data-target="#objectCreateModal"
                """,
                },
                {
                    "action": _("Delete"),
                    "accessibility": "onboarding.cbv.accessibility.delete_stage_accessibility",
                    "attrs": """
                    data-target="#deleteConfirmation"
                    data-toggle="oh-modal-toggle"
                    hx-get="{generic_delete_path}"
                    hx-target="#deleteConfirmationBody"
                """,
                },
            ],
        },
    ]

    def get_queryset(self):
        queryset = super().get_queryset()
        # OnboardingStageFilter (this grouper's own field_filter_class) has no
        # task_status field, so a deep link like the dashboard's Stuck Tasks
        # tile (?task_status=stuck) never touched this count: every stage kept
        # showing its total candidate count regardless, and a stage with zero
        # *matching* candidates stayed expanded instead of auto-collapsing,
        # since that decision reads this same number. The nested candidate
        # list a few lines of HTML down does filter correctly (via
        # PipelineCandidateFilter), so the badge looked wrong only until its
        # own JS later patched it from that list's real count.
        task_status = self.request.GET.get("task_status")
        count_filter = (
            Q(candidate__candidate_id__candidate_task__status=task_status)
            if task_status
            else Q()
        )
        queryset = queryset.annotate(
            candidate_count=Count("candidate", filter=count_filter, distinct=True)
        )
        self.queryset = queryset.order_by("sequence")
        return self.queryset


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class CandidateOnboardingDetail(RecordAccessMixin, HorillaDetailedView):
    """
    Candidate detail view of the onboarding pipeline
    """

    record_rule = staticmethod(can_view_onboarding_candidate)

    title = _("Candidate Details")
    model = onboarding_models.OnboardingCandidate
    header = {"title": "get_full_name", "subtitle": "get_email", "avatar": "get_avatar"}

    body = [
        (_("Gender"), "gender"),
        (_("Phone"), "mobile"),
        (_("Stage"), "stage_drop_down"),
        (_("Rating"), "rating_bar"),
        (_("Recruitment"), "recruitment_id"),
        (_("Job Position"), "job_position_id__job_position"),
        (_("Tasks"), "task_fetch", True),
    ]

    cols = {"task_fetch": 12}
    action_method = ""

    actions = [
        {
            "action": _("Allocations"),
            "icon": "clipboard-outline",
            "attrs": """
                    class="oh-btn oh-btn--light-bkg"
                    hx-get = "{onboarding_stage__allocation_path}"
                    data-toggle="oh-modal-toggle"
                    data-target="#allocationModal"
                    hx-target="#allocationModalBody"
                """,
        },
        {
            "action": _("Send Mail"),
            "icon": "mail-open-outline",
            "attrs": """
                    class="oh-btn oh-btn--light-bkg"
                    hx-get = "{get_send_mail}"
                    data-toggle="oh-modal-toggle"
                    data-target="#objectDetailsModal"
                    hx-target="#objectDetailsModalTarget"
                """,
        },
        {
            "action": _("View Note"),
            "icon": "newspaper-outline",
            "attrs": """
                    class="oh-btn oh-btn--light-bkg oh-activity-sidebar__open"
                    hx-get="{get_view_note_url}"
                    data-target="#activitySidebar"
                    hx-target="#activitySidebar"
                    onclick="$('#activitySidebar').addClass('oh-activity-sidebar--show')"
                """,
        },
    ]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.ordered_ids_key = (
            f"ordered_ids_{recruitment_models.Candidate.__name__.lower()}"
        )

    def get(self, request, *args, **kwargs):
        instance = self.get_object()
        if instance and instance.onboarding_stage:
            self.ordered_ids_key = (
                f"ordered_ids_{recruitment_models.Candidate.__name__.lower()}"
                f"{instance.onboarding_stage.onboarding_stage_id.pk}"
            )
        response = super().get(request, *args, **kwargs)
        return response


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class CandidateList(HorillaListView):
    """
    CandidateList
    """

    model = onboarding_models.CandidateStage
    filter_class = onboarding_filters.PipelineCandidateFilter
    filter_selected = False
    quick_export = False
    next_prev = False
    records_per_page = 10
    filter_keys_to_remove = ["onboarding_stage_id", "rec_id", "recruitment_id"]
    template_name = "cbv/pipeline/onboarding/candidate_list.html"
    custom_empty_template = "cbv/pipeline/empty.html"
    header_attrs = {
        "action": "style='width:120px;'",
        "stage_drop_down": "style='width:100px;'",
        "add_task_action": "style='width:110px;'",
    }
    columns = [
        (_("Name"), "candidate_id__candidate_name", "candidate_id__get_avatar"),
        (_("Email"), "candidate_id__mail_indication"),
        (_("Contact"), "candidate_id__mobile"),
        (_("Stage"), "stage_drop_down"),
        (_("Rating"), "candidate_id__rating_bar"),
        (_("Job Position"), "candidate_id__job_position_id__job_position"),
    ]

    default_columns = [
        (_("Name"), "candidate_id__candidate_name", "candidate_id__get_avatar"),
        (_("Email"), "candidate_id__mail_indication"),
        (_("Stage"), "stage_drop_down"),
    ]

    bulk_update_fields = [
        "onboarding_stage_id",
    ]

    row_attrs = """
                hx-get='{get_detail_url_pipeline}'
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-target="#genericModalBody"
                """

    actions = [
        {
            "action": _("Allocations"),
            "icon": "clipboard-outline",
            "attrs": """
                    class="oh-btn oh-btn--light-bkg oh-btn--sq-sm"
                    hx-get = "{allocation_path}"
                    data-toggle="oh-modal-toggle"
                    data-target="#allocationModal"
                    hx-target="#allocationModalBody"
                """,
        },
        {
            "action": _("Send Mail"),
            "icon": "mail-open-outline",
            "attrs": """
                    class="oh-btn oh-btn--light-bkg oh-btn--sq-sm"
                    hx-get = "{candidate_id__get_send_mail}"
                    data-toggle="oh-modal-toggle"
                    data-target="#objectDetailsModal"
                    hx-target="#objectDetailsModalTarget"
                """,
        },
        {
            "action": _("View Note"),
            "icon": "newspaper-outline",
            "attrs": """
                    class="oh-btn oh-btn--light-bkg oh-btn--sq-sm oh-activity-sidebar__open"
                    hx-get="{candidate_id__get_view_note_url}"
                    data-target="#activitySidebar"
                    hx-target="#activitySidebar"
                    onclick="$('#activitySidebar').addClass('oh-activity-sidebar--show')"
                """,
        },
        # {
        #     "action": _("Document Request"),
        #     "icon": "document-attach-outline",
        #     "attrs": """
        #             hx-get="{candidate_id__get_document_request}"
        #             data-target="#genericModal"
        #             hx-target="#genericModalBody"
        #             class="oh-btn oh-btn--danger-outline oh-btn--light-bkg"
        #             data-toggle="oh-modal-toggle"
        #         """,
        # },
    ]
    records_count_in_tab = False

    def get(self, request, *args, **kwargs):
        self.selected_instances_key_id = (
            f"selectedCandidateRecords{self.request.GET.get('onboarding_stage_id')}"
        )
        return super().get(request, *args, **kwargs)

    def get_queryset(self, queryset=None, filtered=False, *args, **kwargs):
        if queryset is None and self.queryset is None:
            # only the candidates of the recruitments the caller may see
            queryset = visible_onboarding_candidates(
                self.request.user,
                onboarding_models.CandidateStage.objects.all(),
                prefix="candidate_id__",
            )
        return super().get_queryset(queryset, filtered, *args, **kwargs)

    def bulk_update_accessibility(self):
        """
        Check has perm to update candidate stage
        """
        if self.request.method == "GET":
            return True
        # Authorise on the stage that will be written to, and require it to
        # belong to the recruitment the caller named.
        stage = onboarding_models.OnboardingStage.objects.filter(
            pk=self.request.GET.get("onboarding_stage_id")
        ).first()
        recruitment = onboarding_models.Recruitment.objects.filter(
            pk=self.request.GET.get("recruitment_id")
        ).first()
        if stage is None or recruitment is None:
            return False
        if stage.recruitment_id_id != recruitment.pk:
            return False
        user = self.request.user
        return (
            manages_stage(user, stage, "onboarding.change_candidatestage")
            or holds_permission_on(user, "recruitment.change_recruitment", recruitment)
            or recruitment_manages(self.request, recruitment)
            or stage_manages(user, stage)
        )

    def get_bulk_form(self):
        form = super().get_bulk_form()
        recruitment_id = self.request.GET["recruitment_id"]
        stage_id = self.request.GET["onboarding_stage_id"]
        form.fields["onboarding_stage_id"].queryset = form.fields[
            "onboarding_stage_id"
        ].queryset.filter(recruitment_id=recruitment_id)
        tasks = onboarding_models.OnboardingTask.objects.filter(stage_id__pk=stage_id)

        for task in tasks:
            form.fields[f"bulk_task_status_{task.pk}"] = forms.forms.ChoiceField(
                choices=[
                    ("", "----------"),
                ]
                + list(onboarding_models.CandidateTask.choice),
                label=task.task_title,
                required=False,
                widget=forms.forms.Select(
                    attrs={"class": "oh-select oh-select-2 w-100"}
                ),
            )
        if not self.bulk_update_accessibility():
            del form["onboarding_stage_id"]
        return form

    def handle_bulk_submission(self, request):
        if not self.bulk_update_accessibility():
            return super().handle_bulk_submission(request)
        # A candidate stays in the recruitment the caller was authorised on.
        try:
            _stage, post = pin_posted_choice(
                request.POST,
                "onboarding_stage_id",
                onboarding_models.OnboardingStage.objects.filter(
                    recruitment_id=request.GET.get("recruitment_id")
                ),
            )
        except ValidationError:
            messages.error(request, _("Stage not found."))
            return HorillaFormView.HttpResponse()
        # Only the candidates of the stage the caller was authorised on are
        # touched, whatever ids were posted.
        instance_ids = eval_validate(request.POST.get("instance_ids", "[]"))
        instance_ids = list(
            onboarding_models.CandidateStage.objects.filter(
                pk__in=instance_ids,
                onboarding_stage_id=request.GET.get("onboarding_stage_id"),
            ).values_list("pk", flat=True)
        )
        post["instance_ids"] = json.dumps(instance_ids)
        request.POST = post
        response = super().handle_bulk_submission(request)
        mapped_data = {
            int(re.search(r"bulk_task_status_(\d+)", key).group(1)): value
            for key, value in request.POST.items()
            if re.search(r"bulk_task_status_(\d+)", key)
        }
        valid_status = dict(onboarding_models.CandidateTask.choice)
        for pk, status in mapped_data.items():
            if status not in valid_status:
                continue
            onboarding_models.CandidateTask.objects.filter(
                candidate_id__onboarding_stage__in=instance_ids,
                onboarding_task_id=pk,
                onboarding_task_id__stage_id=request.GET.get("onboarding_stage_id"),
            ).update(status=status)
        return response

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.managing_onboarding_tasks = []
        self.managing_onboarding_stages = []
        self.managing_recruitments = []

    def dispatch(self, request, *args, **kwargs):

        if not request.user.is_authenticated:
            messages.error(request, _("You are not logged in."))
            return HorillaRedirect(request)

        self.ordered_ids_key = (
            f"ordered_ids_{recruitment_models.Candidate.__name__.lower()}"
            f"{request.GET.get('onboarding_stage_id')}"
        )
        self.search_url = request.path

        self.managing_onboarding_tasks = (
            onboarding_models.OnboardingTask.objects.filter(
                employee_id__employee_user_id=request.user
            ).values_list("pk", flat=True)
        )
        request.managing_onboarding_tasks = self.managing_onboarding_tasks

        self.managing_onboarding_stages = (
            onboarding_models.OnboardingStage.objects.filter(
                employee_id__employee_user_id=request.user
            ).values_list("pk", flat=True)
        )
        request.managing_onboarding_stages = self.managing_onboarding_stages

        self.managing_recruitments = recruitment_models.Recruitment.objects.filter(
            recruitment_managers__employee_user_id=request.user
        ).values_list("pk", flat=True)
        request.managing_recruitments = self.managing_recruitments

        stage_id = request.GET.get("onboarding_stage_id")

        if not stage_id:
            return HorillaRedirect(
                request, message=_("No stage found matching the query.")
            )
        stage = onboarding_models.OnboardingStage.find(stage_id)
        if stage and not can_view_onboarding_recruitment(
            request.user, stage.recruitment_id
        ):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        stage_id = self.request.GET["onboarding_stage_id"]
        tasks = onboarding_models.OnboardingTask.objects.filter(stage_id=stage_id)

        # Per-stage task columns (one per OnboardingTask, plus "+ Task")
        # used to be appended straight onto context["columns"] AFTER
        # super().get_context_data() had already built self.toggle_form
        # from the static `columns` list above -- so they never got a
        # checkbox in the "Columns" show/hide panel, and (since they were
        # added after self.visible_column's hidden-column filtering too)
        # couldn't be hidden even if they had one. Building these tuples
        # and folding them into self.columns/self.default_columns BEFORE
        # calling super() makes the base HorillaListView machinery treat
        # them exactly like any other column, `columns` is a plain class
        # attribute (not a queryset), and ListView.as_view() gives each
        # request its own view instance, so this reassignment is
        # request-local and never leaks between requests.
        dynamic_columns = []
        dynamic_toggle_labels = {}
        dynamic_header_attrs = {}
        for task in tasks:
            col_key = f"get_{task.pk}_task"
            dynamic_toggle_labels[col_key] = task.task_title
            col_width = max(150, len(task.task_title) * 7 + 130)
            dynamic_header_attrs[col_key] = f'style="width:{col_width}px !important;"'
            dynamic_columns.append(
                (
                    f"""
                        <div class="group w-full flex items-center justify-between transition duration-300">
                            <span class="px-2 py-1 text-xs">
                                {escape(task.task_title)}
                            </span>
                            <div class="flex items-center transition duration-300 gap-1 p-1 rounded z-10 bg-white"
                                onclick="event.stopPropagation()"
                            >
                                <button
                                    hx-get="{reverse("task-update",kwargs={"pk":task.pk})}"
                                    hx-target="#genericModalBody"
                                    data-toggle="oh-modal-toggle"
                                    data-target="#genericModal"
                                    class="oh-hover-btn__small"
                                    title="{_('Edit')}"
                                >
                                    <ion-icon name="create-outline"></ion-icon>
                                </button>
                                <a
                                    hx-get="{reverse("generic-delete")}?model=onboarding.OnboardingTask&pk={task.id}"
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
        dynamic_columns.append(
            (
                f"""
                    <button
                        class="px-3 py-1.5 bg-primary-100 text-primary-600 text-xs font-medium rounded-md inline-flex items-center gap-1 hover:bg-primary-600 hover:text-white transition duration-300"
                        data-toggle="oh-modal-toggle"
                        data-target="#genericModal"
                        hx-get="{reverse('task-creation',kwargs={'obj_id':stage_id})}"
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
        dynamic_toggle_labels["add_task_action"] = _("Add Task")
        self.columns = self.columns + dynamic_columns
        self.default_columns = self.default_columns + dynamic_columns
        self.toggle_labels = {**self.toggle_labels, **dynamic_toggle_labels}
        self.header_attrs = {**self.header_attrs, **dynamic_header_attrs}

        context = super().get_context_data(**kwargs)
        context["stage"] = onboarding_models.OnboardingStage.objects.filter(
            pk=stage_id
        ).first()
        self.request.session[self.ordered_ids_key] = list(
            self.queryset.values_list("candidate_id__pk", flat=True)
        )
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class CandidateKanbanView(OnboardingRecruitmentMixin, HorillaKanbanView):
    """
    CandidateKanbanView
    """

    record_kwarg = "pk"

    model = onboarding_models.OnboardingCandidate
    group_key = "onboarding_stage__onboarding_stage_id"
    records_per_page = 10
    show_kanban_confirmation = False
    # The tab badge counts candidates (set server-side), not stage columns
    records_count_in_tab = False
    filter_keys_to_remove = ["onboarding_stage_id", "rec_id", "recruitment_id"]
    filter_class = onboarding_filters.KanbanCandidateFilter
    group_filter_class = onboarding_filters.OnboardingStageFilter
    instance_order_by = "onboarding_stage__sequence"

    def get_queryset(self):
        queryset = super().get_queryset()
        self.queryset = visible_onboarding_candidates(self.request.user, queryset)
        return self.queryset

    group_label_key = "stage_title"
    empty_group_label = _("stages")
    pre_move_check_url = reverse_lazy("onboarding-kanban-required-task-check")

    details = {
        "image_src": "{get_avatar}",
        "title": "{get_full_name}",
        "Email": "{email}",
        "Phone Number": "{phone}",
    }

    kanban_attrs = """
        hx-get='{get_detail_url_pipeline}'
        data-toggle="oh-modal-toggle"
        data-target="#genericModal"
        hx-target="#genericModalBody"
    """

    actions = [
        {
            "action": _("Allocations"),
            "attrs": """
                hx-get = "{onboarding_stage__allocation_path}"
                data-toggle="oh-modal-toggle"
                data-target="#allocationModal"
                hx-target="#allocationModalBody"
            """,
        },
        {
            "action": _("Send Mail"),
            "attrs": """
                hx-get = "{get_send_mail}"
                data-toggle="oh-modal-toggle"
                data-target="#objectDetailsModal"
                hx-target="#objectDetailsModalTarget"
            """,
        },
        {
            "action": _("View Note"),
            "attrs": """
                hx-get="{get_view_note_url}"
                data-target="#activitySidebar"
                hx-target="#activitySidebar"
                onclick="$('#activitySidebar').addClass('oh-activity-sidebar--show')"
            """,
        },
        {
            "action": _("Document Request"),
            "attrs": """
                hx-get="{get_document_request}"
                data-target="#genericModal"
                hx-target="#genericModalBody"
                data-toggle="oh-modal-toggle"
            """,
        },
    ]

    group_actions = [
        {
            "action": "Edit",
            "accessibility": "onboarding.cbv.accessibility.edit_stage_accessibility",
            "attrs": """
                hx-target="#genericModalBody"
                hx-get="{edit_stage_path}"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
            """,
        },
        {
            "action": "Bulk Mail",
            "attrs": """
                hx-target="#objectCreateModalTarget"
                hx-get="{bulk_send_mail_path}"
                data-toggle="oh-modal-toggle"
                data-target="#objectCreateModal"
            """,
        },
        {
            "action": "Delete",
            "accessibility": "onboarding.cbv.accessibility.delete_stage_accessibility",
            "attrs": """
                data-target="#deleteConfirmation"
                data-toggle="oh-modal-toggle"
                hx-get="{generic_delete_path}"
                hx-target="#deleteConfirmationBody"
            """,
        },
    ]

    def get_related_groups(self, *args, **kwargs):
        related_groups = super().get_related_groups(*args, **kwargs)
        onboarding_id = self.kwargs.get("pk")
        if onboarding_id:
            related_groups = related_groups.filter(recruitment_id=onboarding_id)

        return related_groups

    def get_queryset(self):
        """Candidates of the recruitments, onboarding stages or tasks the user
        manages; holders of the view permission see every candidate."""
        queryset = super().get_queryset()
        user = self.request.user
        everything = queryset
        if not holds_everywhere(user, "recruitment.view_recruitment"):
            employee = user.employee_get
            queryset = queryset.filter(
                Q(recruitment_id__recruitment_managers=employee)
                | Q(onboarding_stage__onboarding_stage_id__employee_id=employee)
                | Q(candidate_task__onboarding_task_id__employee_id=employee)
            ).distinct()
            queryset = rows_or_own(
                user, everything, queryset, "recruitment.view_recruitment"
            )
        self.queryset = queryset
        return queryset

    def has_kanban_change_permission(self):
        # Applied per candidate in get_kanban_writable_queryset.
        return True

    def get_kanban_writable_queryset(self):
        """Candidates the user may move: every one with the change permission,
        otherwise those of a recruitment or current stage they manage."""
        user = self.request.user
        if user.has_perm("recruitment.change_candidate"):
            work_where_held(user, "recruitment.change_candidate")
            return self._within_target_recruitment(self.get_queryset())
        queryset = self.get_queryset()
        employee = user.employee_get
        queryset = queryset.filter(
            Q(recruitment_id__recruitment_managers=employee)
            | Q(onboarding_stage__onboarding_stage_id__employee_id=employee)
        ).distinct()
        return self._within_target_recruitment(queryset)

    def _within_target_recruitment(self, queryset):
        """A candidate only moves to a stage of their own recruitment."""
        stage = (
            self.resolve_kanban_group(self.request.POST.get("groupId"))
            if self.request.method == "POST"
            else None
        )
        if stage is not None:
            queryset = queryset.filter(recruitment_id=stage.recruitment_id)
        return queryset

    def kanban_move_item(self):
        """Hold a candidate back while the stage they leave has required tasks
        open (the same rule the stage-change form applies)."""
        stage = self.resolve_kanban_group(self.request.POST.get("groupId"))
        if stage is not None:
            for candidate in self.get_kanban_writable_queryset().filter(
                pk__in=self.get_kanban_order()
            ):
                candidate_stage = onboarding_models.CandidateStage.objects.filter(
                    candidate_id=candidate
                ).first()
                current = (
                    candidate_stage.onboarding_stage_id if candidate_stage else None
                )
                if (
                    current is None
                    or current.pk == stage.pk
                    or current.sequence is None
                    or stage.sequence is None
                ):
                    continue
                if candidate_stage.pending_required_tasks(current).exists():
                    messages.error(
                        self.request,
                        _(
                            "Complete the required tasks before moving to the next stage."
                        ),
                    )
                    return JsonResponse(
                        {"error": "Required tasks are not complete."}, status=409
                    )
        return super().kanban_move_item()


@method_decorator(login_required, name="dispatch")
@method_decorator(
    stage_manager_can_enter(perm="onboarding.change_candidatestage"), name="dispatch"
)
class ChangeStage(HorillaFormView):
    """
    Change Candidate stage
    """

    model = onboarding_models.CandidateStage
    form_class = forms.StageChangeForm

    def dispatch(self, request, *args, **kwargs):
        candidate_stage = onboarding_models.CandidateStage.objects.filter(
            pk=kwargs.get("pk")
        ).first()
        if candidate_stage is None or not manages_candidate(
            request.user,
            candidate_stage.candidate_id,
            "onboarding.change_candidatestage",
        ):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        new_stage = form.cleaned_data.get("onboarding_stage_id")
        if new_stage is not None and (
            new_stage.recruitment_id_id != form.instance.candidate_id.recruitment_id_id
        ):
            messages.info(self.request, _("Stage not updated"))
            return self.HttpResponse()
        if form.is_valid():
            messages.success(self.request, _("Stage Updated"))
            form.save()
            return self.HttpResponse()
        messages.info(self.request, _("Stage not updated"))

        return self.HttpResponse()

    def form_invalid(self, form):
        error_message = " ".join(
            message for field_errors in form.errors.values() for message in field_errors
        )
        messages.info(self.request, _("Stage not updated"))
        return self.HttpResponse(
            script=(
                "Swal.fire({"
                f"icon: 'error', title: {json.dumps(str(_('Cannot Change Stage')))}, "
                f"text: {json.dumps(error_message)}"
                "});"
            )
        )


@method_decorator(login_required, name="dispatch")
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class KanbanRequiredTaskCheck(View):
    """
    Pre-move check for the onboarding kanban drag-and-drop: blocks forward
    stage moves while required tasks in the candidate's current stage are
    incomplete. Wired up generically via CandidateKanbanView.pre_move_check_url.
    """

    def get(self, request, *args, **kwargs):
        candidate_id = request.GET.get("objectId")
        target_stage_id = request.GET.get("groupId")
        candidate_stage = onboarding_models.CandidateStage.objects.filter(
            candidate_id=candidate_id
        ).first()
        target_stage = onboarding_models.OnboardingStage.objects.filter(
            pk=target_stage_id
        ).first()
        if not candidate_stage or not target_stage:
            return JsonResponse({"blocked": False})
        # The answer names the open tasks of the candidate.
        if not can_view_onboarding_candidate(
            request.user, candidate_stage.candidate_id
        ):
            return JsonResponse(
                {"blocked": True, "message": str(_("You don't have permission."))},
                status=403,
            )

        current_stage = candidate_stage.onboarding_stage_id
        if current_stage.sequence is None or target_stage.sequence is None:
            return JsonResponse({"blocked": False})

        pending_tasks = candidate_stage.pending_required_tasks(current_stage)
        if pending_tasks.exists():
            task_titles = ", ".join(pending_tasks.values_list("task_title", flat=True))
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
@method_decorator(
    all_manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class AssignTask(View):
    """
    AssignTask
    """

    http_method_names = ["post"]

    def dispatch(self, request, *args, **kwargs):
        if request.method.lower() not in self.http_method_names:
            return self.http_method_not_allowed(request, *args, **kwargs)
        task = onboarding_models.OnboardingTask.objects.filter(
            pk=kwargs.get("task_id")
        ).first()
        candidate = recruitment_models.Candidate.objects.filter(
            pk=kwargs.get("cand_id")
        ).first()
        if task is None or candidate is None:
            messages.error(request, _("Requested object does not exist"))
            return HorillaRedirect(
                request, message=_("Requested object does not exist")
            )
        if not (
            manages_task(request.user, task, "onboarding.change_candidatetask")
            and manages_candidate(
                request.user, candidate, "onboarding.change_candidatetask"
            )
        ):
            return handle_no_permission(request)
        cand_task_id = kwargs.get("cand_task_id")
        if (
            cand_task_id
            and not onboarding_models.CandidateTask.objects.filter(
                pk=cand_task_id, candidate_id=candidate, onboarding_task_id=task
            ).exists()
        ):
            return handle_no_permission(request)
        try:
            return super().dispatch(request, *args, **kwargs)
        except ObjectDoesNotExist:
            messages.error(request, _("Requested object does not exist"))
            return HorillaRedirect(
                request, message=_("Requested object does not exist")
            )

    def assign(self, *args, **kwargs):
        """
        Give the task to the candidate.
        """
        task = onboarding_models.OnboardingTask.objects.get(pk=kwargs["task_id"])
        candidate = onboarding_models.CandidateStage.objects.get(
            candidate_id__id=kwargs["cand_id"]
        )
        task.candidates.add(candidate.candidate_id)
        candidate_task = onboarding_models.CandidateTask()
        candidate_task.candidate_id = candidate.candidate_id
        candidate_task.stage_id = candidate.onboarding_stage_id
        candidate_task.onboarding_task_id = task
        candidate_task.save()
        messages.success(self.request, _("Task Allocated"))

        return HttpResponse(
            f"""
            <div id="taskHidden{candidate_task.pk}"></div>
            <script>$('#taskHidden{candidate_task.pk}').closest('.hlv-container').find(".reload-record").click();</script>
            <script>$('#reloadMessagesButton').click();</script>
            """
        )

    def post(self, *args, **kwargs):
        """
        post
        """
        if not kwargs.get("cand_task_id"):
            return self.assign(*args, **kwargs)
        candidate = onboarding_models.CandidateStage.objects.get(
            candidate_id__id=kwargs["cand_id"]
        )
        candidate_task = onboarding_models.CandidateTask.objects.get(
            pk=kwargs["cand_task_id"]
        )
        status = self.request.POST["status"]
        if status not in dict(onboarding_models.CandidateTask.choice):
            return HttpResponse(status=400)
        candidate_task.status = status
        candidate_task.save()

        messages.success(self.request, _("Status updated"))

        # Re-render just this cell instead of clicking `.reload-record`
        # (which re-fetches and outerHTML-swaps the *entire* candidate
        # list): that full-table swap is what caused the visible flicker
        # on every status change, and this dropdown's own hx-target
        # already scopes the response to `#taskContainer{task_id}{cand_pk}`.
        # `#reloadMessagesButton` is unrelated to the list table (it just
        # refreshes the messages panel), so it's kept to still surface the
        # "Status updated" toast.
        cell = render_template(
            "cbv/pipeline/onboarding/tasks.html",
            {
                "instance": candidate,
                "task": candidate_task,
                "task_id": kwargs["task_id"],
            },
        )
        return HttpResponse(
            cell + "<script>$('#reloadMessagesButton').click();</script>"
        )
