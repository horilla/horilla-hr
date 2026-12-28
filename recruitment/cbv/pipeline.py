"""
recruitment/cbv/pipeline.py
"""

import json
from typing import Any

from django.contrib import messages
from django.core.cache import cache as CACHE
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpResponse as DjangoHttpResponse
from django.http import JsonResponse
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.utils.translation import gettext_lazy as _

from horilla.company_scope import holds_permission_on, work_where_held
from horilla.decorators import hx_request_required
from horilla.http.response import HorillaRedirect
from horilla.methods import handle_no_permission, pin_posted_choice
from horilla_views.cbv_methods import RecordAccessMixin, login_required
from horilla_views.generic.cbv.kanban import HorillaKanbanView
from horilla_views.generic.cbv.views import (
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    HorillaTabView,
    TemplateView,
    get_short_uuid,
)
from horilla_views.models import ActiveView
from recruitment import filters, forms, models
from recruitment.cbv_decorators import manager_can_enter
from recruitment.methods import (
    can_move_candidate,
    can_view_recruitment,
    is_stagemanager,
    mail_belongs_to,
    visible_candidates,
    visible_recruitments,
    with_readable_mail_log,
)
from recruitment.templatetags.recruitmentfilters import (
    recruitment_manages,
    stage_manages,
)


def stage_cache_version(rec_id):
    """
    Return the cache version number for a recruitment's stages, creating it
    on first use.
    """
    key = f"stage_cache_version{rec_id}"
    version = CACHE.get(key)
    if version is None:
        version = 1
        CACHE.set(key, version, timeout=None)
    return version


def pipeline_content_url(rec_id, view_type, params):
    """
    Return the URL of a recruitment's board (kanban or stage lists) carrying
    the filter query from params.
    """
    query = params.copy()
    for key in ("referrer", "open_tab", "view"):
        query.pop(key, None)
    if view_type == "list":
        query["view"] = view_type
        path = reverse("get-stages-recruitment", kwargs={"rec_id": rec_id})
    else:
        path = reverse("candidate-card-cbv", kwargs={"pk": rec_id})
    return f"{path}?{query.urlencode()}"


class RecruitmentAccessMixin(RecordAccessMixin):
    """The pages of one recruitment, for the people who may read it."""

    record_model = models.Recruitment
    record_kwarg = "rec_id"
    record_rule = staticmethod(can_view_recruitment)
    refuse_missing = True


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class PipelineView(TemplateView):
    """
    PipelineView
    """

    template_name = "cbv/pipeline/pipeline.html"


def recruitment_pipeline_actions(request, rec):
    """
    Return the actions (Add Stage, Edit, Resume Shortlisting, Manage Stage
    Order, Close/Reopen, Delete) the user is allowed to perform on the
    given recruitment.
    """
    change_perm = holds_permission_on(
        request.user, "recruitment.change_recruitment", rec
    )
    add_cand_perm = holds_permission_on(request.user, "recruitment.add_candidate", rec)
    delete_perm = holds_permission_on(
        request.user, "recruitment.delete_recruitment", rec
    )
    add_stage_perm = holds_permission_on(request.user, "recruitment.add_stage", rec)
    rec_manager_perm = recruitment_manages(request.user, rec)

    actions = []
    if not (rec_manager_perm or change_perm):
        return actions

    if add_stage_perm or rec_manager_perm or change_perm:
        actions.append(
            {
                "action": _("Add Stage"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-get="{reverse('rec-stage-create')}?recruitment_id={rec.pk}"
                    hx-target="#genericModalBody"
                    style="cursor: pointer;"
                """,
            },
        )

    if change_perm or rec_manager_perm:
        actions.append(
            {
                "action": _("Edit"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-get="{reverse("recruitment-update-pipeline", kwargs={"pk": rec.pk})}"
                    hx-target="#genericModalBody"
                    style="cursor: pointer;"
                """,
            },
        )

    if add_cand_perm or rec_manager_perm or change_perm:
        actions.append(
            {
                "action": _("Resume Shortlisting"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#bulkResumeUpload"
                    hx-get="{reverse('view-bulk-resume')}?rec_id={rec.pk}"
                    hx-target="#bulkResumeUploadBody"
                    style="cursor: pointer;"
                """,
            },
        )

    if change_perm or rec_manager_perm:
        if rec.closed:
            actions.append(
                {
                    "action": _("Reopen"),
                    "attrs": f"""
                        hx-post="{reverse("recruitment-reopen-pipeline", kwargs={"rec_id": rec.pk})}"
                        hx-target="#pipelineTabStrip"
                        hx-include="#filterForm"
                        hx-swap="innerHTML"
                        hx-confirm="{_("Are you sure you want to reopen this recruitment?")}"
                        hx-on::after-request="if(event.detail.successful){{$('#reloadMessagesButton').click();}}"
                        style="cursor: pointer;"
                    """,
                },
            )
        else:
            actions.append(
                {
                    "action": _("Close"),
                    "attrs": f"""
                        hx-post="{reverse("recruitment-close-pipeline", kwargs={"rec_id": rec.pk})}"
                        hx-target="#pipelineTabStrip"
                        hx-include="#filterForm"
                        hx-swap="innerHTML"
                        hx-confirm="{_("Are you sure you want to close this recruitment?")}"
                        hx-on::after-request="if(event.detail.successful){{$('#reloadMessagesButton').click();}}"
                        style="cursor: pointer;"
                    """,
                },
            )

    if delete_perm:
        delete_query = urlencode(
            {
                "model": "recruitment.Recruitment",
                "pk": rec.pk,
                "redirect_url": reverse("cbv-pipeline"),
            }
        )
        actions.append(
            {
                "action": _("Delete"),
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#deleteConfirmation"
                    hx-get="{reverse('generic-delete')}?{delete_query}"
                    hx-target="#deleteConfirmationBody"
                    style="cursor: pointer;"
                """,
            }
        )
    return actions


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class RecruitmentTabView(HorillaTabView):
    """
    RecruitmentTabView
    """

    filter_class = filters.RecruitmentFilter
    template_name = "cbv/pipeline/recruitment_tabs.html"

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # The view is built before dispatch() runs the login check, so an
        # anonymous request (no user, no session key) reaches this code. There
        # is nothing to prepare for them; dispatch() redirects to the login page.
        if not (self.request.user and self.request.user.is_authenticated):
            return
        recruitments = self.filter_class(self.request.GET).qs.filter(is_active=True)
        if self.request.GET.get("closed") in (None, "", "unknown"):
            recruitments = recruitments.filter(closed=False)
        recruitments = visible_recruitments(self.request.user, recruitments).order_by(
            "-id"
        )
        view_type = self.request.GET.get("view")
        if not view_type and self.request.user and self.request.user.is_authenticated:
            active_view = (
                ActiveView.objects.filter(created_by=self.request.user)
                .filter(Q(path=self.request.path) | Q(path=reverse("cbv-pipeline-nav")))
                .first()
            )
            if active_view and active_view.type:
                view_type = active_view.type
        if not view_type:
            view_type = "card"
        CACHE.set(
            self.request.session.session_key + "pipeline",
            {
                "stages": GetStages.filter_class(self.request.GET).qs.order_by(
                    "sequence"
                ),
                "recruitments": recruitments,
                "candidates": False,
            },
            timeout=600,
        )
        self.tabs = []

        # Candidates on each recruitment's board (the same set the stage
        # columns list), not how many stages it has.
        candidate_counts = dict(
            visible_candidates(
                self.request.user, filters.CandidateFilter(self.request.GET).qs
            )
            .filter(
                is_active=True,
                stage_id__recruitment_id__in=recruitments.values_list("pk", flat=True),
            )
            .order_by()
            .values("stage_id__recruitment_id")
            .annotate(total=Count("id", distinct=True))
            .values_list("stage_id__recruitment_id", "total")
        )
        for rec in recruitments:
            tab = {}
            tab["title"] = rec
            url = reverse("recruitment-pipeline-shell", kwargs={"rec_id": rec.pk})

            url += f"?view={view_type}"
            tab["url"] = url
            tab["rec_id"] = rec.pk
            tab["content_url"] = pipeline_content_url(
                rec.pk, view_type, self.request.GET
            )

            self.query_params["view"] = view_type
            tab["badge_label"] = _("Candidates")
            tab["badge"] = candidate_counts.get(rec.pk, 0)
            self.tabs.append(tab)

    show_filter_tags = False


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class RecruitmentPipelineContentShell(TemplateView):
    """
    Render the pipeline tab of a single recruitment: its navigation bar
    and the candidate list or kanban content.
    """

    template_name = "cbv/pipeline/recruitment_pipeline_shell.html"

    def dispatch(self, request, *args, **kwargs):
        rec_id = kwargs.get("rec_id")
        rec = models.Recruitment.objects.filter(id=rec_id).first()
        if rec is None:
            return HorillaRedirect(
                request, message=_("No recruitment found matching the query.")
            )
        if not can_view_recruitment(request.user, rec):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def saved_view_type(self):
        """
        Return the list/card view type the user last chose, or None.
        """
        user = self.request.user
        if not (user and user.is_authenticated):
            return None
        active_view = ActiveView.objects.filter(
            created_by=user, path=reverse("cbv-pipeline-nav")
        ).first()
        return active_view.type if active_view else None

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rec = models.Recruitment.objects.entire().get(pk=self.kwargs.get("rec_id"))
        view_type = self.request.GET.get("view") or self.saved_view_type() or "card"
        context["content_url"] = pipeline_content_url(
            rec.pk, view_type, self.request.GET
        )
        context["rec_id"] = rec.pk
        context["nav_url"] = reverse(
            "recruitment-pipeline-tab-nav", kwargs={"rec_id": rec.pk}
        )
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class RecruitmentCandidateNav(RecruitmentAccessMixin, HorillaNavView):
    """
    Bar of a recruitment's pipeline tab with the Add candidate button and the
    recruitment actions.
    """

    template_name = "generic/inline_nav.html"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        rec_id = self.request.resolver_match.kwargs.get("rec_id")
        self.search_swap_target = f"#pipelineTabContent{rec_id}"

        rec = models.Recruitment.objects.filter(pk=rec_id).first()
        if rec:
            self.nav_title = str(rec)
            # Next to the title: how many of the places are filled, and the detail per job position.
            self.nav_info_template = "cbv/pipeline/vacancy_progress.html"
            self.nav_info_context = {"vacancy": rec.vacancy_progress()}
        if rec and (
            self.request.user.has_perm("recruitment.add_candidate")
            or self.request.user.has_perm("recruitment.change_recruitment")
            or recruitment_manages(self.request.user, rec)
        ):
            self.create_label = _("Add")
            self.create_attrs = f"""
                hx-get="{reverse_lazy('add-candidate-to-stage')}?{urlencode({'rec_id': rec_id})}"
                hx-target="#genericModalBody"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
            """

        if rec:
            self.actions = recruitment_pipeline_actions(self.request, rec)


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class RecruitmentVacancyProgress(RecruitmentAccessMixin, TemplateView):
    """
    The vacancy indicator of a recruitment's pipeline tab on its own, loaded again after candidates are
    selected or moved so its figures stay current.
    """

    template_name = "cbv/pipeline/vacancy_progress.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        rec = models.Recruitment.objects.filter(pk=self.kwargs["rec_id"]).first()
        context["vacancy"] = rec.vacancy_progress() if rec else {}
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class GetStages(RecruitmentAccessMixin, TemplateView):
    """
    GetStages
    """

    filter_class = filters.StageFilter

    template_name = "cbv/pipeline/stages.html"
    stages = None

    @staticmethod
    def cache_key_for(session_key, rec_id, querystring=""):
        """
        Return the cache key for one recruitment's stages, built from the
        session, recruitment id, query string and stage cache version.
        """
        return (
            f"{session_key}pipeline{rec_id}{querystring}"
            f"v{stage_cache_version(rec_id)}"
        )

    def get(self, request, *args, **kwargs):
        """
        get method
        """
        rec_id = kwargs["rec_id"]
        cache_key = self.cache_key_for(
            request.session.session_key, rec_id, request.GET.urlencode()
        )
        cache = CACHE.get(cache_key)
        if cache is None:
            cache = {
                "stages": self.filter_class(request.GET).qs.order_by("sequence"),
                "candidates": False,
            }
            CACHE.set(cache_key, cache, timeout=600)
        if not cache.get("candidates"):
            cache["candidates"] = CandidateList.filter_class(
                self.request.GET
            ).qs.filter(is_active=True)
            CACHE.set(cache_key, cache, timeout=600)

        self.stages = cache["stages"].filter(recruitment_id=rec_id)
        self._candidates_qs = cache.get("candidates")
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        stages_list = list(self.stages)
        candidates_qs = getattr(self, "_candidates_qs", None)
        if candidates_qs is False or candidates_qs is None:
            candidates_qs = CandidateList.filter_class(self.request.GET).qs.filter(
                is_active=True
            )

        candidates_qs = visible_candidates(self.request.user, candidates_qs)
        stage_ids = [s.id for s in stages_list]
        counts = (
            candidates_qs.filter(stage_id__in=stage_ids)
            .order_by()
            .values("stage_id")
            .annotate(total=Count("id", distinct=True))
        )
        count_map = {item["stage_id"]: item["total"] for item in counts}
        for stage in stages_list:
            stage.candidate_count = count_map.get(stage.id, 0)

        context["stages"] = stages_list
        context["total_candidates"] = sum(
            stage.candidate_count for stage in stages_list
        )
        context["view_id"] = get_short_uuid(6, "hsv")
        context["rec_id"] = kwargs["rec_id"]
        return context


def stage_reload_script(stage_ids):
    """
    JS that refreshes the candidate lists of the given pipeline stages.

    A stage already on screen reloads its own list. A stage that never loaded
    (an empty one is rendered collapsed and only fetched when opened) has no
    list to reload, so its body is fetched and opened instead; otherwise its
    count badge, and the tab's total, stay stale.
    """
    stage_ids_js = json.dumps(sorted(filter(None, stage_ids)))
    if stage_ids_js == "[]":
        return ""
    return (
        "(function(ids){ids.forEach(function(id){"
        "var key='/candidate-lists-cbv/'+id+'/';"
        "var $list=$('[data-list-path*=\"'+key+'\"]');"
        "if($list.length){$list.find('.reload-record').click();return;}"
        "$('.oh-tabs__movable-body[hx-get*=\"'+key+'\"]').each(function(){"
        "var body=this;$(body).removeClass('d-none');"
        "$(body).closest('.oh-tabs__movable')"
        ".find('.movable-toggle-icon,.oh-tabs__movable-fold-icon')"
        ".attr('name','chevron-up-outline');"
        "htmx.ajax('GET',body.getAttribute('hx-get'),{target:body,swap:'innerHTML'});"
        "});});})(" + stage_ids_js + ");"
    )


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class CandidateList(HorillaListView):
    """
    CandidateList
    """

    model = models.Candidate
    filter_class = filters.CandidateFilter
    filter_selected = False
    quick_export = False
    next_prev = False
    show_filter_tags = True
    filter_keys_to_remove = ["rec_id", "obj_id"]
    records_per_page = 10
    records_count_in_tab = False

    template_name = "cbv/pipeline/candidate_list.html"

    custom_empty_template = "cbv/pipeline/empty.html"
    header_attrs = {
        "mobile": """ style="width:100px;" """,
        "Stage": """ style="width:100px;" """,
        "get_interview_count": """ style="width:200px;" """,
        "option": """ style="width:280px !important" """,
    }
    columns = [
        (_("Name"), "candidate_name", "get_avatar"),
        (_("Email"), "mail_indication"),
        (_("Stage"), "stage_drop_down"),
        (_("Rating"), "rating_bar"),
        (_("Hired Date"), "hired_date"),
        (_("Scheduled Interview"), "get_interview_count"),
        (_("Job Position"), "job_position_id__job_position"),
        (_("Contact"), "mobile"),
    ]

    export_columns = [
        (_("Name"), "candidate_name", "get_avatar"),
        (_("Email"), "mail_indication"),
        (_("Stage"), "stage_id"),
        (_("Rating"), "get_avg_rating"),
        (_("Hired Date"), "hired_date"),
        (_("Scheduled Interview"), "get_total_interview"),
        (_("Job Position"), "job_position_id__job_position"),
        (_("Contact"), "mobile"),
    ]

    default_columns = [
        (_("Name"), "candidate_name", "get_avatar"),
        (_("Email"), "mail_indication"),
        (_("Stage"), "stage_drop_down"),
    ]

    bulk_update_fields = [
        "stage_id",
        "hired_date",
    ]

    def bulk_reload_state(self, instance_ids):
        """
        Stages the selected candidates are in before the bulk update moves them.
        """
        return set(
            models.Candidate.objects.filter(pk__in=instance_ids).values_list(
                "stage_id", flat=True
            )
        )

    def bulk_reload_script(self, request, instance_ids, reload_state):
        """
        Reload only the stages the bulk update touched (the ones the candidates
        left and the one they moved to). The default reloads every list on the
        page, which on a recruitment with many stages re-renders them all.
        """
        stage_ids = {stage_id for stage_id in reload_state or () if stage_id}
        new_stage = request.POST.get("stage_id")
        if new_stage and new_stage.isdigit():
            stage_ids.add(int(new_stage))
        if not stage_ids:
            return super().bulk_reload_script(request, instance_ids, reload_state)
        return stage_reload_script(stage_ids)

    row_attrs = """
        class="cursor-pointer"
        onclick="window.location.href = '{get_profile_url}?next=' + encodeURIComponent(window.location.pathname + window.location.search)"
    """

    actions = [
        {
            "action": _("Schedule Interview"),
            "icon": "calendar-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg oh-btn--sq-sm"
                hx-get = "{get_schedule_interview}"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-target="#genericModalBody"
            """,
        },
        {
            "action": _("Send Mail"),
            "icon": "mail-open-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg oh-btn--sq-sm"
                hx-get = "{get_send_mail}"
                data-toggle="oh-modal-toggle"
                data-target="#objectDetailsModal"
                hx-target="#objectDetailsModalTarget"
            """,
        },
        {
            "action": _("Add to Talent Pool"),
            "icon": "heart-circle-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg oh-btn--sq-sm disabled"
                data-toggle="oh-modal-toggle"
                hx-get="{get_skill_zone_url}"
                data-target="#genericModal"
                hx-target="#genericModalBody"
            """,
        },
        {
            "action": _("Reject Candidate"),
            "icon": "thumbs-down-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg oh-btn--sq-sm"
                data-toggle="oh-modal-toggle"
                hx-get="{get_rejected_candidate_url}"
                {rejected_candidate_class}
                data-target="#genericModal"
                hx-target="#genericModalBody"
            """,
        },
        {
            "action": _("View Note"),
            "icon": "newspaper-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg oh-btn--sq-sm oh-activity-sidebar__open"
                hx-get="{get_view_note_url}"
                data-target="#activitySidebar"
                hx-target="#activitySidebar"
                onclick="$('#activitySidebar').addClass('oh-activity-sidebar--show')"
            """,
        },
        {
            "action": _("Document Request"),
            "icon": "document-attach-outline",
            "attrs": """
                hx-get="{get_document_request}"
                data-target="#genericModal"
                hx-target="#genericModalBody"
                class="oh-btn oh-btn--light-bkg oh-btn--sq-sm"
                data-toggle="oh-modal-toggle"
            """,
        },
        {
            "action": _("Resume"),
            "icon": "document-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg oh-btn--sq-sm"
                href="{get_resume_url}" target="_blank"
            """,
        },
    ]

    def get_bulk_form(self):
        form = super().get_bulk_form()
        form.fields["stage_id"].queryset = form.fields["stage_id"].queryset.filter(
            recruitment_id=self.kwargs["rec_id"]
        )
        return form

    def handle_bulk_submission(self, request):
        """
        Update only the selected candidates the caller may move, and only into
        a stage of the candidate's own recruitment.
        """
        from base.methods import eval_validate

        ids = eval_validate(request.POST.get("instance_ids", "[]"))
        try:
            stage, post = pin_posted_choice(
                request.POST, "stage_id", models.Stage.objects.all()
            )
        except ValidationError:
            messages.error(request, _("Stage not found."))
            return HorillaFormView.HttpResponse()
        allowed = [
            candidate.pk
            for candidate in models.Candidate.objects.filter(pk__in=ids)
            if can_move_candidate(request, candidate, stage)
        ]
        post["instance_ids"] = json.dumps(allowed)
        request.POST = post
        return super().handle_bulk_submission(request)

    def bulk_update_accessibility(self):
        """
        Bulk Update accessiblity
        """
        if not self.kwargs.get("stage_id"):
            return super().bulk_update_accessibility()
        queryset = self.queryset
        if queryset is None:
            # a bulk update request: another request drew the list
            queryset = models.Candidate.objects.filter(
                stage_id=self.kwargs["stage_id"], is_active=True
            )
        first_cand_in_stage = queryset.first()
        return super().bulk_update_accessibility() or (
            first_cand_in_stage
            and (
                self.request.user.employee_get
                in first_cand_in_stage.stage_id.stage_managers.all()
                or self.request.user.employee_get
                in first_cand_in_stage.recruitment_id.recruitment_managers.all()
            )
        )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.search_url = self.request.path

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if not self.bulk_update_accessibility():
            context["actions"] = []
        context["stage"] = models.Stage.objects.filter(
            pk=self.kwargs.get("stage_id")
        ).first()
        if hasattr(context["queryset"], "object_list"):
            context["queryset"].object_list = list(context["queryset"].object_list)
            self._attach_last_sent_mail(context["queryset"].object_list)
        else:
            self._attach_last_sent_mail(list(context["queryset"]))
        return context

    def _attach_last_sent_mail(self, candidates: list) -> None:
        """
        Attach the latest sent email log the user may read to each candidate,
        without a query per candidate.
        """
        from base.models import EmailLog

        user = self.request.user
        for candidate in candidates:
            candidate.get_last_sent_mail = None
        candidates = with_readable_mail_log(user, candidates)
        emails = {candidate.email.lower() for candidate in candidates}
        if not emails:
            return
        email_q = Q()
        for email in emails:
            email_q |= Q(to__iexact=email)
        logs_newest_first = EmailLog.objects.filter(email_q).order_by("-created_at")
        latest_by_email = {}
        for log in logs_newest_first:
            latest_by_email.setdefault((log.to or "").strip().lower(), log)
        for candidate in candidates:
            log = latest_by_email.get(candidate.email.lower())
            if log and mail_belongs_to(user, candidate, log):
                candidate.get_last_sent_mail = log

    def get(self, request, *args, **kwargs):
        stage = models.Stage.objects.filter(pk=kwargs["stage_id"]).first()
        # A posted list calls this with the view in place of the request.
        if stage and not can_view_recruitment(self.request.user, stage.recruitment_id):
            return handle_no_permission(self.request)
        self.selected_instances_key_id = f"selectedCandidateRecords{kwargs['stage_id']}"
        return super().get(request, *args, **kwargs)

    def get_queryset(self, *args, **kwargs):
        if self.queryset is None:
            rec_id = self.kwargs.get("rec_id")
            cache_key = (
                GetStages.cache_key_for(
                    self.request.session.session_key,
                    rec_id,
                    self.request.GET.urlencode(),
                )
                if rec_id
                else self.request.session.session_key + "pipeline"
            )
            cache = CACHE.get(cache_key)
            if cache is None:
                cache = {
                    "stages": filters.StageFilter(self.request.GET).qs.order_by(
                        "sequence"
                    ),
                    "candidates": False,
                }
            if not cache.get("candidates"):
                # The class attribute: a bulk update clears the one of the view.
                cache["candidates"] = CandidateList.filter_class(
                    self.request.GET
                ).qs.filter(is_active=True)
            CACHE.set(cache_key, cache, timeout=600)

            queryset = (
                visible_candidates(self.request.user, cache["candidates"])
                .filter(stage_id=self.kwargs["stage_id"])
                .select_related(
                    "stage_id",
                    "stage_id__recruitment_id",
                    "recruitment_id",
                    "job_position_id",
                )
                .annotate(interview_count=Count("candidate_interview", distinct=True))
            )
            super().get_queryset(queryset=queryset, filtered=True)

        return self.queryset


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class CandidateCard(RecruitmentAccessMixin, HorillaKanbanView):
    record_kwarg = "pk"
    model = models.Candidate
    # The tab badge counts candidates (set server-side), not stage columns
    records_count_in_tab = False
    filter_class = filters.CandidateFilter
    group_filter_class = filters.StageFilter
    group_key = "stage_id"
    records_per_page = 10
    filter_keys_to_remove = ["rec_id", "obj_id"]
    group_label_key = "stage"
    empty_group_label = _("stages")

    kanban_attrs = """
        onclick="window.location.href = '{get_profile_url}?next=' + encodeURIComponent(window.location.pathname + window.location.search)"
        style="cursor: grab;"
    """

    def has_kanban_change_permission(self) -> bool:
        return self.request.user.has_perm(
            "recruitment.change_candidate"
        ) or is_stagemanager(self.request)

    def assign_kanban_values(self, records, order, group=None):
        """Only the candidates the caller may move are moved or reordered."""
        records = [
            record
            for record in records
            if can_move_candidate(self.request, record, group)
        ]
        return super().assign_kanban_values(records, order, group=group)

    details = {
        "image_src": "{get_avatar}",
        "title": "{get_full_name}",
        "email": "{email}",
        "position": "{job_position_id__job_position}",
    }

    # Per-stage 3-dot menu on each column header (same as the onboarding board);
    # mirrors the Actions button of the list view's stage.
    group_actions = [
        {
            "action": _("Add Candidate"),
            "accessibility": "recruitment.cbv.accessibility.add_candidate_to_stage_accessibility",
            "attrs": """
                hx-get="{get_add_candidate_url}"
                hx-target="#objectCreateModalTarget"
                data-toggle="oh-modal-toggle"
                data-target="#objectCreateModal"
            """,
        },
        {
            "action": _("Edit"),
            "accessibility": "recruitment.cbv.accessibility.edit_stage_accessibility",
            "attrs": """
                hx-get="{get_stage_update_url}"
                hx-target="#genericModalBody"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
            """,
        },
        {
            "action": _("Bulk Mail"),
            "accessibility": "recruitment.cbv.accessibility.edit_stage_accessibility",
            "attrs": """
                hx-get="{get_send_email_url}"
                hx-target="#objectCreateModalTarget"
                data-toggle="oh-modal-toggle"
                data-target="#objectCreateModal"
            """,
        },
        {
            "action": _("Delete"),
            "accessibility": "recruitment.cbv.accessibility.delete_stage_accessibility",
            "attrs": """
                hx-get="{get_delete_url}&reload_target=%23applyFilter"
                hx-target="#deleteConfirmationBody"
                data-toggle="oh-modal-toggle"
                data-target="#deleteConfirmation"
            """,
        },
    ]

    actions = [
        {
            "action": _("Schedule Interview"),
            "attrs": """
                hx-get = "{get_schedule_interview}"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-target="#genericModalBody"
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
            "action": "Add to Talent Pool",
            "accessibility": "recruitment.cbv.accessibility.add_skill_zone",
            "attrs": """
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-get="{get_add_to_skill}"
                hx-target="#genericModalBody"
                class="oh-dropdown__link"

            """,
        },
        {
            "action": "View candidate self tracking",
            "accessibility": "recruitment.cbv.accessibility.check_candidate_self_tracking",
            "attrs": """
                href="{get_self_tracking_url}"
                class="oh-dropdown__link"
            """,
        },
        {
            "action": "Request Document",
            "accessibility": "recruitment.cbv.accessibility.request_document",
            "attrs": """
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-get="{get_document_request_doc}"
                hx-target="#genericModalBody"
                class="oh-dropdown__link"
            """,
        },
        {
            "action": "Add to Rejected",
            "accessibility": "recruitment.cbv.accessibility.add_reject",
            "attrs": """
                hx-target="#genericModalBody"
                hx-swap="innerHTML"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-get="{get_add_to_reject}"
                class="oh-dropdown__link"
            """,
        },
        {
            "action": "Edit Rejected Candidate",
            "accessibility": "recruitment.cbv.accessibility.edit_reject",
            "attrs": """
                hx-target="#genericModalBody"
                hx-swap="innerHTML"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-get="{get_add_to_reject}"
                class="oh-dropdown__link"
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
            "action": _("Resume"),
            "attrs": """
                href="{get_resume_url}" target="_blank"
            """,
        },
        {
            "action": "archive_status",
            "attrs": """
                class="oh-dropdown__link"
                onclick="archiveCandidate({get_archive_url});"
            """,
        },
        {
            "action": "Delete",
            "attrs": """
                class="oh-dropdown__link oh-dropdown__link--danger"
                onclick="event.stopPropagation();
                deleteCandidate('{get_delete_url}'); "
            """,
        },
    ]

    def get_related_groups(self, *args, **kwargs):
        related_groups = super().get_related_groups(*args, **kwargs)
        rec_id = self.kwargs.get("pk")
        if rec_id:
            related_groups = related_groups.filter(recruitment_id=rec_id)

        return related_groups

    def get_queryset(self):
        self.queryset = visible_candidates(self.request.user, super().get_queryset())
        return self.queryset

    def has_kanban_change_permission(self):
        # Applied per candidate in get_kanban_writable_queryset.
        return True

    def get_kanban_writable_queryset(self):
        """Candidates the user holds change_candidate for, or whose recruitment
        or current stage they manage."""
        user = self.request.user
        if user.has_perm("recruitment.change_candidate"):
            work_where_held(user, "recruitment.change_candidate")
            return self.get_queryset()
        queryset = self.get_queryset()
        employee = user.employee_get
        queryset = queryset.filter(
            Q(recruitment_id__recruitment_managers=employee)
            | Q(stage_id__stage_managers=employee)
        )
        # A move stays inside one recruitment, and the caller must manage the
        # target stage (or its recruitment).
        if self.request.method == "POST":
            stage = self.resolve_kanban_group(self.request.POST.get("groupId"))
            if stage is not None:
                if not (
                    stage.stage_managers.filter(pk=employee.pk).exists()
                    or stage.recruitment_id.recruitment_managers.filter(
                        pk=employee.pk
                    ).exists()
                ):
                    return queryset.none()
                queryset = queryset.filter(recruitment_id=stage.recruitment_id)
        return queryset.distinct()

    def kanban_move_item(self):
        """
        Move the dragged candidate. Shortlisting into a recruitment whose
        vacancy is already filled needs the user's confirmation: without
        ``confirm`` in the request nothing is saved and a 409 asks the board to
        confirm (it then repeats the request with ``confirm``). The check and
        the move share one transaction on the locked recruitment.
        """
        stage = self.resolve_kanban_group(self.request.POST.get("groupId"))
        if stage is None or stage.stage_type != "shortlisted":
            return super().kanban_move_item()
        with transaction.atomic():
            stage.recruitment_id.lock_for_shortlisting()
            if not self.request.POST.get("confirm"):
                movers = (
                    self.get_queryset()
                    .filter(pk__in=self.get_kanban_order())
                    .exclude(stage_id=stage)
                )
                if any(c.shortlist_needs_confirmation(stage) for c in movers):
                    return JsonResponse(
                        {
                            "needs_confirmation": True,
                            "message": str(models.Candidate.SHORTLIST_FILLED_MESSAGE),
                        },
                        status=409,
                    )
            return super().kanban_move_item()


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.view_recruitment"), name="dispatch"
)
class PipelineNav(HorillaNavView):
    """
    Search, view type, filter and Create for the recruitment pipeline page.
    """

    nav_title = _("Pipeline")
    search_swap_target = "#pipelineTabStrip"
    filter_body_template = "cbv/pipeline/pipeline_filter.html"
    filter_instance = filters.RecruitmentFilter()
    filter_form_context_name = "form"
    modern_filter = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = str(reverse_lazy("cbv-pipeline-tab"))
        self.search_in = [
            ("title", _("Recruitment")),
            ("candidate", _("Candidate")),
            ("stage", _("Stage")),
            ("job_position_id", _("Job Position")),
            ("company_id", _("Company")),
            ("recruitment_managers", _("Recruitment Managers")),
        ]
        if self.request.user.has_perm("recruitment.add_recruitment"):
            self.create_attrs = f"""
                hx-get="{reverse_lazy('recruitment-create')}?{urlencode({'pipeline': 'true'})}"
                hx-target="#genericModalBody"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
            """
        else:
            self.create_attrs = None

        self.view_types = [
            {
                "type": "list",
                "icon": "list-outline",
                "url": f'{reverse_lazy("cbv-pipeline-tab")}?view=list',
                "attrs": """
                    title ='List'
                """,
            },
            {
                "type": "card",
                "icon": "grid-outline",
                "url": f'{reverse_lazy("cbv-pipeline-tab")}?view=card',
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
        stage_filter_obj = GetStages.filter_class()
        candidate_filter_obj = CandidateList.filter_class()
        context["stage_filter_obj"] = stage_filter_obj
        context["candidate_filter_obj"] = candidate_filter_obj
        return context


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter(perm="recruitment.change_candidate"), name="dispatch"
)
class ChangeStage(HorillaFormView):
    """
    Change Candidate stage
    """

    model = models.Candidate
    form_class = forms.StageChangeForm

    def dispatch(self, request, *args, **kwargs):
        candidate = models.Candidate.objects.filter(pk=kwargs.get("pk")).first()
        if not can_move_candidate(request, candidate):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        if not form.is_valid():
            messages.info(self.request, _("Stage not updated"))
            return self.HttpResponse()
        if not can_move_candidate(
            self.request, form.instance, form.cleaned_data["stage_id"]
        ):
            messages.error(self.request, _("You don't have permission."))
            return self.HttpResponse()

        previous_stage_id = (
            models.Candidate.objects.filter(pk=form.instance.pk)
            .values_list("stage_id", flat=True)
            .first()
        )
        stage = form.cleaned_data["stage_id"]
        if stage.stage_type == "shortlisted" and not self.request.POST.get("confirm"):
            with transaction.atomic():
                stage.recruitment_id.lock_for_shortlisting()
                needs_confirmation = form.instance.shortlist_needs_confirmation(stage)
            if needs_confirmation:
                return self.confirm_shortlisting_response(form, previous_stage_id)
        messages.success(self.request, _("Stage Updated"))
        candidate = form.save()
        return self.reload_stages_response({previous_stage_id, candidate.stage_id_id})

    def confirm_shortlisting_response(self, form, previous_stage_id):
        """
        Ask whether to shortlist into a filled vacancy. OK repeats the change
        with ``confirm``; Cancel reloads the candidate's own stage list so the
        dropdown shows the unchanged stage again.
        """
        script_id = get_short_uuid(4, "confirmshort")
        payload = json.dumps(
            {
                "url": self.request.path,
                "stage_id": form.cleaned_data["stage_id"].pk,
                "message": str(models.Candidate.SHORTLIST_FILLED_MESSAGE),
                "title": str(_("Vacancy Filled")),
                "ok": str(_("OK")),
                "cancel": str(_("Cancel")),
            }
        )
        return DjangoHttpResponse(
            f"<script id='{script_id}'>(function(o){{"
            "Swal.fire({title:o.title,text:o.message,icon:'warning',"
            "showCancelButton:true,confirmButtonText:o.ok,cancelButtonText:o.cancel,"
            "confirmButtonColor:'#008000',cancelButtonColor:'#6c757d'})"
            ".then(function(r){if(r.isConfirmed){"
            "htmx.ajax('POST',o.url,{values:{stage_id:o.stage_id,confirm:1},"
            "target:'body',swap:'beforeend'});}else{"
            f"{stage_reload_script({previous_stage_id})}"
            "}});})(" + payload + ");"
            "</script>"
        )

    def reload_stages_response(self, stage_ids):
        """
        Build the response returned after a candidate's stage is changed.

        The response script reloads the candidate tables of the given stages,
        refreshes the messages area and closes the open modal.

        Args:
            stage_ids: ids of the stages whose candidate lists changed
                (the one the candidate left and the one it moved to).
        """
        script_id = get_short_uuid(4, "chgstage")
        return DjangoHttpResponse(
            f"<script id='{script_id}'>"
            "$('#reloadMessagesButton').click();"
            f"$('#{script_id}').closest('.oh-modal--show').first()"
            ".removeClass('oh-modal--show');"
            f"{stage_reload_script(stage_ids)}"
            "</script>"
        )
