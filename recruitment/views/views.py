"""
views.py

This module contains the view functions for handling HTTP requests and rendering
responses in your application.

Each view function corresponds to a specific URL route and performs the necessary
actions to handle the request, process data, and generate a response.

This module is part of the recruitment project and is intended to
provide the main entry points for interacting with the application's functionality.
"""

import ast
import contextlib
import json
import os
import random
import re
from datetime import date, datetime, timedelta
from itertools import chain
from urllib.parse import parse_qs

import phonenumbers
import pycountry
import pymupdf  # type: ignore
import spacy
from dateutil import parser as dateutil_parser
from django.contrib import messages
from django.core import serializers
from django.core.cache import cache
from django.core.cache import cache as CACHE
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.mail import EmailMessage
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Case, IntegerField, ProtectedError, Q, When
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods, require_POST
from rapidfuzz import fuzz

from base.backends import ConfiguredEmailBackend
from base.context_processors import check_candidate_self_tracking
from base.countries import country_arr, s_a, states
from base.forms import MailTemplateForm
from base.mail_text import render_mail_text
from base.methods import (
    check_manager,
    eval_validate,
    export_data,
    get_key_instances,
    mail_document,
    no_document_message,
    sortby,
)
from base.models import HorillaMailTemplate, JobPosition, clear_messages
from employee.models import Employee, EmployeeWorkInformation
from employee.views import get_content_type
from horilla.base_address import mail_base_address
from horilla.company_scope import (
    holds_everywhere,
    holds_permission_on,
    rows_or_own,
    rows_with_permission,
    work_where_held,
)
from horilla.decorators import (
    any_permission_required,
    company_setting,
    hx_request_required,
    logger,
    login_required,
    permission_required,
)
from horilla.error_text import error_text
from horilla.group_by import group_by_queryset
from horilla.http import HorillaRedirect
from horilla.methods import handle_no_permission
from horilla.upload_limits import UploadRefused
from horilla.write_rules import declare_write_rule, own_write_rule
from horilla_auth.models import HorillaUser
from horilla_documents.models import Document
from notifications.signals import notify
from recruitment.auth import CandidateAuthenticationBackend
from recruitment.decorators import (
    all_manager_can_enter,
    candidate_login_required,
    manager_can_enter,
    recruitment_manager_can_enter,
    visible_candidate_required,
)
from recruitment.filters import (
    CandidateFilter,
    CandidateReGroup,
    InterviewFilter,
    RecruitmentFilter,
    SkillZoneCandFilter,
    SkillZoneFilter,
    StageFilter,
)
from recruitment.forms import (
    AddCandidateForm,
    ApplicationForm,
    CandidateCreationForm,
    CandidateDocumentForm,
    CandidateDocumentRejectForm,
    CandidateDocumentRequestForm,
    CandidateDocumentUpdateForm,
    CandidateDocumentUploadForm,
    CandidateExportForm,
    RecruitmentCreationForm,
    RejectReasonForm,
    ResumeForm,
    ScheduleInterviewForm,
    SkillsForm,
    SkillZoneCandidateForm,
    SkillZoneCreateForm,
    StageCreationForm,
    StageNoteForm,
    StageNoteUpdateForm,
    ToSkillZoneForm,
)
from recruitment.methods import (
    can_change_note,
    can_manage_candidate,
    can_manage_candidate_notes,
    can_manage_note_file,
    can_manage_recruitment,
    can_manage_talent_pool,
    can_move_candidate,
    can_rate_candidate,
    can_view_candidate,
    can_view_interview,
    can_view_recruitment,
    candidate_mail_log,
    decide_candidate_document,
    manageable_candidates,
    recruitment_manages,
    visible_candidates,
    visible_pool_candidates,
    visible_recruitments,
    works_on_recruitment,
)
from recruitment.models import (
    Candidate,
    CandidateDocument,
    CandidateRating,
    InterviewSchedule,
    LinkedInAccount,
    Recruitment,
    RecruitmentGeneralSetting,
    RecruitmentSurvey,
    RecruitmentSurveyAnswer,
    RejectedCandidate,
    RejectReason,
    Resume,
    Skill,
    SkillZone,
    SkillZoneCandidate,
    Stage,
    StageFiles,
    StageNote,
)
from recruitment.resume_pdf import MOST_TEXT, may_read_resume, open_resume
from recruitment.views.linkedin import delete_post, post_recruitment_in_linkedin
from recruitment.views.paginator_qry import paginator_qry


def is_stagemanager(request, stage_id=False):
    """
    This method is used to identify the employee is a stage manager or
    not, if stage_id is passed through args, method will
    check the employee is manager to the corresponding stage, return
    tuple with boolean and all stages that employee is manager.
    if called this method without stage_id args it will return boolean
     with all the stage that the employee is stage manager
    Args:
        request : django http request
        stage_id : stage instance id
    """
    user = request.user
    employee = user.employee_get
    if not stage_id:
        return (
            employee.stage_set.exists() or user.is_superuser,
            employee.stage_set.all(),
        )
    stage_obj = Stage.objects.get(id=stage_id)
    return (
        employee in stage_obj.stage_managers.all()
        or user.is_superuser
        or is_recruitmentmanager(request, rec_id=stage_obj.recruitment_id.id)[0],
        employee.stage_set.all(),
    )


def is_recruitmentmanager(request, rec_id=False):
    """
    This method is used to identify the employee is a recruitment
    manager or not, if rec_id is passed through args, method will
    check the employee is manager to the corresponding recruitment,
    return tuple with boolean and all recruitment that employee is manager.
    if called this method without recruitment args it will return
    boolean with all the recruitment that the employee is recruitment manager
    Args:
        request : django http request
        rec_id : recruitment instance id
    """
    user = request.user
    employee = user.employee_get
    if not rec_id:
        return (
            employee.recruitment_set.exists() or user.is_superuser,
            employee.recruitment_set.all(),
        )
    recruitment_obj = Recruitment.objects.get(id=rec_id)
    return (
        employee in recruitment_obj.recruitment_managers.all() or user.is_superuser,
        employee.recruitment_set.all(),
    )


def pipeline_grouper(request, recruitments):
    groups = []
    for rec in recruitments:
        stages_qs = StageFilter(request.GET, queryset=rec.stage_set.all()).qs.order_by(
            "sequence"
        )
        stages = list(stages_qs)
        all_stages_grouper = []
        data = {"recruitment": rec, "stages": []}
        for stage in stages:
            all_stages_grouper.append({"grouper": stage, "list": []})
            stage_candidates = CandidateFilter(
                request.GET,
                stage.candidate_set.filter(
                    is_active=True,
                ),
            ).qs.order_by("sequence")

            page_name = "page" + stage.stage + str(rec.id)
            grouper = group_by_queryset(
                stage_candidates,
                "stage_id",
                request.GET.get(page_name),
                page_name,
            ).object_list
            data["stages"] = data["stages"] + grouper

        ordered_data = []

        # combining un used groups in to the grouper
        groupers = data["stages"]
        for stage in stages:
            found = False
            for grouper in groupers:
                if grouper["grouper"] == stage:
                    ordered_data.append(grouper)
                    found = True
                    break
            if not found:
                ordered_data.append({"grouper": stage})
        data = {
            "recruitment": rec,
            "stages": ordered_data,
        }
        groups.append(data)
    return groups


@login_required
def position_vacancy(request):
    """
    How many vacancies a recruitment can still open for the chosen job position(s), for the recruitment form.

    ``available`` is None when none of them has a headcount (no limit).
    """
    from base.models import JobPosition

    if not (
        request.user.has_perm("recruitment.add_recruitment")
        or request.user.has_perm("recruitment.change_recruitment")
    ):
        return JsonResponse({"error": "forbidden"}, status=403)
    ids = [pk for pk in request.GET.getlist("open_positions") if str(pk).isdigit()]
    recruitment = (
        Recruitment.objects.entire().filter(pk=request.GET.get("recruitment")).first()
    )
    rows = []
    for position in JobPosition.objects.filter(pk__in=ids):
        candidates = (
            Candidate.objects.entire().filter(
                recruitment_id=recruitment, job_position_id=position, is_active=True
            )
            if recruitment is not None
            else Candidate.objects.none()
        )
        rows.append(
            {
                "id": position.pk,
                "department": position.department_id.department,
                "applied": candidates.count(),
                "selected": candidates.filter(hired=True).count(),
                "name": position.job_position,
                "headcount": position.headcount,
                "filled": position.filled_count(),
                "open": position.open_vacancy_count(exclude_recruitment=recruitment),
                "available": position.available_vacancies(
                    exclude_recruitment=recruitment
                ),
            }
        )
    limited = bool(rows) and all(row["headcount"] for row in rows)
    return JsonResponse(
        {
            "positions": rows,
            "available": sum(row["available"] for row in rows) if limited else None,
        }
    )


@login_required
@hx_request_required
@permission_required(perm="recruitment.add_recruitment")
def recruitment(request):
    """
    This method is used to create recruitment, when create recruitment this method
    add  recruitment view,create candidate, change stage sequence and so on, some of
    the permission is checking manually instead of using django permission permission
    to the  recruitment managers
    """
    form = RecruitmentCreationForm()
    if request.GET:
        form = RecruitmentCreationForm(initial=request.GET.dict())
    dynamic = (
        request.GET.get("dynamic") if request.GET.get("dynamic") != "None" else None
    )
    if request.method == "POST":
        form = RecruitmentCreationForm(request.POST)
        if form.is_valid():
            recruitment_obj = form.save()
            recruitment_obj.recruitment_managers.set(
                Employee.objects.filter(
                    id__in=form.data.getlist("recruitment_managers")
                )
            )
            recruitment_obj.open_positions.set(
                JobPosition.objects.filter(id__in=form.data.getlist("open_positions"))
            )
            if (
                recruitment_obj.publish_in_linkedin
                and recruitment_obj.linkedin_account_id
            ):
                post_recruitment_in_linkedin(
                    request, recruitment_obj, recruitment_obj.linkedin_account_id
                )
            messages.success(request, _("Recruitment added."))
            with contextlib.suppress(Exception):
                managers = recruitment_obj.recruitment_managers.select_related(
                    "employee_user_id"
                )
                users = [employee.employee_user_id for employee in managers]
                notify.send(
                    request.user.employee_get,
                    recipient=users,
                    verb=gettext_noop("You are chosen as one of recruitment manager"),
                    icon="people-circle",
                    redirect=reverse("cbv-pipeline"),
                )
            return HorillaRedirect(request)
    return render(
        request, "recruitment/recruitment_form.html", {"form": form, "dynamic": dynamic}
    )


@login_required
@permission_required(perm="recruitment.view_recruitment")
def recruitment_view(request):
    """
    This method is used to  render all recruitment to view
    """
    if not request.GET:
        request.GET.copy().update({"is_active": "on"})
    queryset = Recruitment.objects.filter(is_active=True)
    if Recruitment.objects.all():
        template = "recruitment/recruitment_view.html"
    else:
        template = "recruitment/recruitment_empty.html"
    initial_tag = {}
    if request.GET.get("closed") == "false":
        queryset = queryset.filter(closed=True)
        initial_tag["closed"] = ["true"]
    else:
        queryset = queryset.filter(closed=False)
        initial_tag["closed"] = ["false"]

    filter_obj = RecruitmentFilter(request.GET, queryset)
    filter_dict = request.GET.copy()
    for key, value in initial_tag.items():
        filter_dict[key] = value

    return render(
        request,
        template,
        {
            "data": paginator_qry(filter_obj.qs, request.GET.get("page")),
            "f": filter_obj,
            "filter_dict": filter_dict,
            "pd": request.GET.urlencode() + "&closed=false",
        },
    )


@login_required
@permission_required(perm="recruitment.change_recruitment")
@hx_request_required
def recruitment_update(request, rec_id):
    """
    This method is used to update the recruitment, when updating the recruitment,
    any changes in manager is exists then permissions also assigned to the manager
    Args:
        id : recruitment_id
    """
    recruitment_obj = Recruitment.find(rec_id)
    if not recruitment_obj:
        messages.error(
            request, _("The recruitment entry you are trying to edit does not exist.")
        )
        return HorillaRedirect(request)
    form = RecruitmentCreationForm(instance=recruitment_obj)
    if request.GET:
        form = RecruitmentCreationForm(request.GET)
    dynamic = (
        request.GET.get("dynamic") if request.GET.get("dynamic") != "None" else None
    )
    if request.method == "POST":
        form = RecruitmentCreationForm(request.POST, instance=recruitment_obj)
        if form.is_valid():
            recruitment_obj = form.save()
            recruitment_obj.save()
            if len(form.changed_data) > 0:
                if (
                    recruitment_obj.publish_in_linkedin
                    and recruitment_obj.linkedin_account_id
                ):
                    delete_post(recruitment_obj)
                    post_recruitment_in_linkedin(
                        request, recruitment_obj, recruitment_obj.linkedin_account_id
                    )
            messages.success(request, _("Recruitment Updated."))
            response = render(
                request, "recruitment/recruitment_form.html", {"form": form}
            )
            with contextlib.suppress(Exception):
                managers = recruitment_obj.recruitment_managers.select_related(
                    "employee_user_id"
                )
                users = [employee.employee_user_id for employee in managers]
                notify.send(
                    request.user.employee_get,
                    recipient=users,
                    verb=gettext_noop(
                        "%(recruitment_obj)s is updated. You are chosen as one of the managers."
                    ),
                    verb_params={"recruitment_obj": str(recruitment_obj)},
                    icon="people-circle",
                    redirect=reverse("cbv-pipeline"),
                )

            return HttpResponse(
                response.content.decode("utf-8") + "<script>location.reload();</script>"
            )
    return render(
        request,
        "recruitment/recruitment_update_form.html",
        {"form": form, "dynamic": dynamic},
    )


def paginator_qry_recruitment_limited(qryset, page_number):
    """
    This method is used to generate common paginator limit.
    """
    paginator = Paginator(qryset, 4)
    qryset = paginator.get_page(page_number)
    return qryset


user_recruitments = {}


@login_required
@manager_can_enter(perm="recruitment.view_recruitment")
def recruitment_pipeline(request):
    """
    This method is used to filter out candidate through pipeline structure
    """
    filter_obj = RecruitmentFilter(
        request.GET,
    )
    if filter_obj.qs.exists():
        template = "pipeline/pipeline.html"
    else:
        template = "pipeline/pipeline_empty.html"
    stage_filter = StageFilter(request.GET)
    candidate_filter = CandidateFilter(request.GET)
    recruitments = paginator_qry_recruitment_limited(
        filter_obj.qs, request.GET.get("page")
    )

    now = timezone.now()

    return render(
        request,
        template,
        {
            "rec_filter_obj": filter_obj,
            "recruitment": recruitments,
            "stage_filter_obj": stage_filter,
            "candidate_filter_obj": candidate_filter,
            "now": now,
        },
    )


def _visible_stages(user, queryset):
    """The stages of the recruitments the user may read, in their order."""
    return queryset.filter(
        recruitment_id__in=visible_recruitments(user).values("pk")
    ).order_by("sequence")


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.view_recruitment")
def filter_pipeline(request):
    """
    This method is used to search/filter from pipeline
    """
    filter_obj = RecruitmentFilter(request.GET)
    stage_filter = StageFilter(request.GET)
    candidate_filter = CandidateFilter(request.GET)
    view = request.GET.get("view")
    recruitments = filter_obj.qs.filter(is_active=True)
    recruitments = visible_recruitments(request.user, recruitments)

    closed = request.GET.get("closed")
    filter_dict = parse_qs(request.GET.urlencode())
    filter_dict = get_key_instances(Recruitment, filter_dict)

    CACHE.set(
        request.session.session_key + "pipeline",
        {
            "candidates": visible_candidates(
                request.user, candidate_filter.qs.filter(is_active=True)
            ).order_by("sequence"),
            "stages": _visible_stages(request.user, stage_filter.qs),
            "recruitments": recruitments,
            "filter_dict": filter_dict,
            "filter_query": request.GET,
        },
    )

    previous_data = request.GET.urlencode()
    paginator = Paginator(recruitments, 4)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    template = "pipeline/components/pipeline_search_components.html"
    if request.GET.get("view") == "card":
        template = "pipeline/kanban_components/kanban.html"
    return render(
        request,
        template,
        {
            "recruitment": page_obj,
            "stage_filter_obj": stage_filter,
            "candidate_filter_obj": candidate_filter,
            "filter_dict": filter_dict,
            "status": closed,
            "view": view,
            "pd": previous_data,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("recruitment.view_recruitment")
def get_stage_badge_count(request):
    """
    Method to update stage badge count
    """
    stage_id = request.GET.get("stage_id")
    stage = Stage.find(stage_id)
    count = 0
    if stage and can_view_recruitment(request.user, stage.recruitment_id):
        count = visible_candidates(
            request.user, stage.candidate_set.filter(is_active=True)
        ).count()
    return HttpResponse(count)


@login_required
@manager_can_enter(perm="recruitment.view_recruitment")
def stage_component(request, view: str = "list"):
    """
    This method will stage tab contents
    """
    recruitment_id = request.GET.get("rec_id")
    if not recruitment_id or not (recruitment := Recruitment.find(recruitment_id)):
        return HorillaRedirect(
            request,
            message=(
                _("Recruitment ID missing.")
                if not recruitment_id
                else _("No Recruitment found matching the query.")
            ),
        )
    if not can_view_recruitment(request.user, recruitment):
        return handle_no_permission(request)

    cache_key = request.session.session_key + "pipeline"
    pipeline_cache = CACHE.get(cache_key)
    if pipeline_cache is None:
        pipeline_cache = {
            "stages": _visible_stages(request.user, StageFilter(request.GET).qs),
            "filter_dict": get_key_instances(
                Recruitment, parse_qs(request.GET.urlencode())
            ),
        }
        CACHE.set(cache_key, pipeline_cache)

    ordered_stages = pipeline_cache["stages"].filter(recruitment_id__id=recruitment_id)
    template = "pipeline/components/stages_tab_content.html"
    if view == "card":
        template = "pipeline/kanban_components/kanban_stage_components.html"
    return render(
        request,
        template,
        {
            "rec": recruitment,
            "ordered_stages": ordered_stages,
            "filter_dict": pipeline_cache.get("filter_dict"),
        },
    )


@require_POST
@login_required
@manager_can_enter(perm="recruitment.change_candidate")
def update_candidate_stage_and_sequence(request):
    """Update candidate sequence"""

    order_list = request.POST.getlist("order")
    stage_id = request.POST.get("stage_id")

    pipeline_cache = CACHE.get(request.session.session_key + "pipeline")
    if not pipeline_cache:
        messages.error(request, _("Pipeline cache expired."))
        return JsonResponse({"message": _("Pipeline cache expired.")})

    stage = pipeline_cache["stages"].filter(id=stage_id).first()
    if not stage:
        messages.error(request, _("Stage not found."))
        return JsonResponse({"message": _("Stage not found.")})

    context = {}

    for index, cand_id in enumerate(order_list):
        for candidate in pipeline_cache["candidates"].filter(id=cand_id):
            if can_move_candidate(request, candidate, stage):
                pipeline_cache["candidates"].filter(id=candidate.id).update(
                    sequence=index, stage_id=stage
                )
    messages.success(request, _("Sequence updated"))

    if stage.stage_type == "shortlisted" and stage.recruitment_id.is_vacancy_filled():
        context["message"] = _("Vacancy is filled")
        context["vacancy"] = stage.recruitment_id.vacancy

    return JsonResponse(context)


@require_POST
@login_required
@manager_can_enter(perm="recruitment.change_candidate")
def update_candidate_sequence(request):
    """Update candidate sequence"""

    order_list = request.POST.getlist("order")
    stage_id = request.POST.get("stage_id")

    pipeline_cache = CACHE.get(request.session.session_key + "pipeline")
    if not pipeline_cache:
        return JsonResponse({"message": _("Pipeline cache expired.")})

    stage = pipeline_cache["stages"].filter(id=stage_id).first()
    if not stage:
        return JsonResponse({"message": _("Stage not found.")})

    for index, cand_id in enumerate(order_list):
        for candidate in pipeline_cache["candidates"].filter(id=cand_id):
            if can_move_candidate(request, candidate, stage):
                pipeline_cache["candidates"].filter(id=candidate.id).update(
                    sequence=index,
                    stage_id=stage,
                    hired=(stage.stage_type == "shortlisted"),
                )

    return JsonResponse({})


def limited_paginator_qry(queryset, page):
    """
    Limited pagination
    """
    paginator = Paginator(queryset, 10)
    queryset = paginator.get_page(page)
    return queryset


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.view_recruitment")
def candidate_component(request):
    """
    Candidate component
    """
    stage_id = request.GET.get("stage_id")
    cache_key = request.session.session_key + "pipeline"
    cache = CACHE.get(cache_key)
    if cache is None:
        cache = {
            "stages": _visible_stages(request.user, StageFilter(request.GET).qs),
            "candidates": False,
        }
    if not cache.get("candidates"):
        cache["candidates"] = visible_candidates(
            request.user, CandidateFilter(request.GET).qs.filter(is_active=True)
        )
    CACHE.set(cache_key, cache, timeout=600)

    stage = cache["stages"].filter(id=stage_id).first()
    candidates = cache["candidates"].filter(stage_id=stage)

    template = "pipeline/components/candidate_stage_component.html"
    if request.GET.get("view") == "card":
        template = "pipeline/kanban_components/candidate_kanban_components.html"

    now = timezone.now()
    return render(
        request,
        template,
        {
            "candidates": limited_paginator_qry(
                candidates, request.GET.get("candidate_page")
            ),
            "stage": stage,
            "rec": getattr(candidates.first(), "recruitment_id", {}),
            "now": now,
        },
    )


@require_POST
@login_required
@manager_can_enter("recruitment.change_candidate")
def change_candidate_stage(request):
    """
    This method is used to update candidates stage
    """
    if request.method == "POST":
        canIds = request.POST["canIds"]
        stage_id = request.POST["stageId"]
        context = {}
        if request.GET.get("bulk") == "True":
            canIds = json.loads(canIds)
            for cand_id in canIds:
                try:
                    candidate = Candidate.objects.get(id=cand_id)
                    stage = Stage.objects.filter(
                        recruitment_id=candidate.recruitment_id, id=stage_id
                    ).first()
                    if stage and not can_move_candidate(request, candidate, stage):
                        messages.error(request, _("You don't have permission."))
                    elif stage:
                        candidate.stage_id = stage
                        candidate.save()
                        if stage.stage_type == "shortlisted":
                            if stage.recruitment_id.is_vacancy_filled():
                                context["message"] = _("Vaccancy is filled")
                                context["vacancy"] = stage.recruitment_id.vacancy
                        messages.success(request, _("Candidate stage updated"))
                except Candidate.DoesNotExist:
                    messages.error(request, _("Candidate not found."))
        else:
            try:
                candidate = Candidate.objects.get(id=canIds)
                stage = Stage.objects.filter(
                    recruitment_id=candidate.recruitment_id, id=stage_id
                ).first()
                if stage and not can_move_candidate(request, candidate, stage):
                    messages.error(request, _("You don't have permission."))
                elif stage:
                    candidate.stage_id = stage
                    candidate.save()
                    if stage.stage_type == "shortlisted":
                        if stage.recruitment_id.is_vacancy_filled():
                            context["message"] = _("Vaccancy is filled")
                            context["vacancy"] = stage.recruitment_id.vacancy
                    candidate.stage_id = stage
                    candidate.save()
                    messages.success(request, _("Candidate stage updated"))
            except Candidate.DoesNotExist:
                messages.error(request, _("Candidate not found."))
        return JsonResponse(context)
    stage_id = request.GET.get("stage_id")
    candidate_id = request.GET.get("candidate_id")
    candidate = Candidate.find(candidate_id)
    if not candidate:
        return HorillaRedirect(
            request, message=_("No Candidate found matching the query.")
        )

    stage = Stage.objects.filter(
        recruitment_id=candidate.recruitment_id, id=stage_id
    ).first()
    if stage and not can_move_candidate(request, candidate, stage):
        return handle_no_permission(request)
    if stage:
        candidate.stage_id = stage
        candidate.save()
        messages.success(request, _("Candidate stage updated"))
    return stage_component(request)


@login_required
@permission_required(perm="recruitment.view_recruitment")
def recruitment_pipeline_card(request):
    """
    This method is used to render pipeline card structure.
    """
    search = request.GET.get("search")
    search = search if search is not None else ""
    recruitment_obj = Recruitment.objects.all()
    candidates = Candidate.objects.filter(name__icontains=search, is_active=True)
    stages = Stage.objects.all()
    return render(
        request,
        "pipeline/pipeline_components/pipeline_card_view.html",
        {"recruitment": recruitment_obj, "candidates": candidates, "stages": stages},
    )


@require_POST
@login_required
@permission_required(perm="recruitment.delete_recruitment")
def recruitment_archive(request, rec_id):
    """
    This method is used to archive and unarchive the recruitment
    args:
        rec_id: The id of the Recruitment
    """
    try:
        recruitment = Recruitment.objects.get(id=rec_id)
        if recruitment.is_active:
            recruitment.is_active = False
            messages.success(request, _("Recruitment archived successfully."))
        else:
            recruitment.is_active = True
            messages.success(request, _("Recruitment un-archived successfully."))
        recruitment.save()
    except (Recruitment.DoesNotExist, OverflowError):
        messages.error(request, _("Recruitment Does not exists.."))
    if request.META.get("HTTP_HX_REQUEST") == "true":
        if request.GET.get("context") == "modal":
            return HttpResponse("")
        return HttpResponse(
            "<script>"
            "$('#applyFilter').click();"
            "$('#reloadMessagesButton').click();"
            "</script>"
        )
    return HorillaRedirect(request)


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.change_stage")
def stage_update_pipeline(request, stage_id):
    """
    This method is used to update stage from pipeline view
    """
    stage_obj = Stage.objects.get(id=stage_id)
    form = StageCreationForm(instance=stage_obj)
    if request.POST:
        form = StageCreationForm(request.POST, instance=stage_obj)
        if form.is_valid():
            stage_obj = form.save()
            messages.success(request, _("Stage updated."))
            with contextlib.suppress(Exception):
                managers = stage_obj.stage_managers.select_related("employee_user_id")
                users = [employee.employee_user_id for employee in managers]
                notify.send(
                    request.user.employee_get,
                    recipient=users,
                    verb=gettext_noop(
                        "%(stage)s stage in recruitment %(recruitment_id)s is updated. You are chosen as one of the managers."
                    ),
                    verb_params={
                        "stage": str(stage_obj.stage),
                        "recruitment_id": str(stage_obj.recruitment_id),
                    },
                    icon="people-circle",
                    redirect=reverse("cbv-pipeline"),
                )

            return HorillaRedirect(request)

    return render(request, "pipeline/form/stage_update.html", {"form": form})


@login_required
@hx_request_required
@recruitment_manager_can_enter(perm="recruitment.change_recruitment")
def recruitment_update_pipeline(request, rec_id):
    """
    This method is used to update recruitment from pipeline view
    """
    recruitment_obj = Recruitment.objects.get(id=rec_id)
    form = RecruitmentCreationForm(instance=recruitment_obj)
    if request.POST:
        form = RecruitmentCreationForm(request.POST, instance=recruitment_obj)
        if form.is_valid():
            recruitment_obj = form.save()
            messages.success(request, _("Recruitment updated."))
            with contextlib.suppress(Exception):
                managers = recruitment_obj.recruitment_managers.select_related(
                    "employee_user_id"
                )
                users = [employee.employee_user_id for employee in managers]
                notify.send(
                    request.user.employee_get,
                    recipient=users,
                    verb=gettext_noop(
                        "%(recruitment_obj)s is updated. You are chosen as one of the managers."
                    ),
                    verb_params={"recruitment_obj": str(recruitment_obj)},
                    icon="people-circle",
                    redirect=reverse("cbv-pipeline"),
                )

            return HorillaRedirect(request)
    return render(request, "pipeline/form/recruitment_update.html", {"form": form})


def _pipeline_tab_strip(request):
    """
    Render the pipeline tab strip after a posted action, with the filter
    values the page sent along.
    """
    from recruitment.cbv.pipeline import RecruitmentTabView

    query = request.GET.copy()
    query.update(request.POST)
    request.GET = query
    request.method = "GET"
    return RecruitmentTabView.as_view()(request)


@require_POST
@login_required
@recruitment_manager_can_enter(perm="recruitment.change_recruitment")
def recruitment_close_pipeline(request, rec_id):
    """
    This method is used to close recruitment from pipeline view
    """
    try:
        recruitment_obj = Recruitment.objects.get(id=rec_id)
        if not can_manage_recruitment(request, recruitment_obj):
            return handle_no_permission(request)
        recruitment_obj.closed = True
        recruitment_obj.save()
        messages.success(request, _("Recruitment closed successfully"))
    except (Recruitment.DoesNotExist, OverflowError):
        messages.error(request, _("Recruitment Does not exists.."))
    # The pipeline page re-renders its tab strip; other callers are redirected.
    if request.headers.get("HX-Target") == "pipelineTabStrip":
        return _pipeline_tab_strip(request)
    return HorillaRedirect(request)


@require_POST
@login_required
@recruitment_manager_can_enter(perm="recruitment.change_recruitment")
def recruitment_reopen_pipeline(request, rec_id):
    """
    This method is used to reopen recruitment from pipeline view
    """
    recruitment_obj = Recruitment.find(rec_id)
    if not recruitment_obj:
        if request.headers.get("HX-Target") == "pipelineTabStrip":
            messages.error(request, _("No Recruitment found matching the query."))
            return _pipeline_tab_strip(request)
        return HorillaRedirect(
            request, message=_("No Recruitment found matching the query.")
        )

    if not can_manage_recruitment(request, recruitment_obj):
        return handle_no_permission(request)
    recruitment_obj.closed = False
    recruitment_obj.save()
    messages.success(request, _("Recruitment reopend successfully"))
    if request.headers.get("HX-Target") == "pipelineTabStrip":
        return _pipeline_tab_strip(request)
    return HorillaRedirect(request)


@require_POST
@login_required
@manager_can_enter(perm="recruitment.change_candidate")
def candidate_stage_update(request, cand_id):
    """
    This method is a ajax method used to update candidate stage when drag and drop
    the candidate from one stage to another on the pipeline template
    Args:
        id : candidate_id
    """
    stage_id = request.POST.get("stageId")
    candidate_obj = Candidate.find(cand_id)
    if not candidate_obj:
        return JsonResponse(
            {"type": "error", "message": _("No Candidate found matching the query.")}
        )

    history_queryset = candidate_obj.history_set.all().first()
    stage_obj = Stage.objects.filter(id=stage_id).first()
    if stage_obj is None:
        return JsonResponse(
            {"type": "error", "message": _("No Stage found matching the query.")}
        )
    if candidate_obj.stage_id == stage_obj:
        return JsonResponse({"type": "noChange", "message": _("No change detected.")})
    # Here set the last updated schedule date on this stage if schedule exists in history
    history_queryset = candidate_obj.history_set.filter(stage_id=stage_obj)
    schedule_date = None
    if history_queryset.exists():
        # this condition is executed when a candidate dropped back to any previous
        # stage, if there any scheduled date then set it back
        schedule_date = history_queryset.first().schedule_date
    if can_move_candidate(request, candidate_obj, stage_obj):
        candidate_obj.stage_id = stage_obj
        candidate_obj.hired = stage_obj.stage_type == "shortlisted"
        candidate_obj.canceled = stage_obj.stage_type == "cancelled"
        candidate_obj.schedule_date = schedule_date
        candidate_obj.start_onboard = False
        candidate_obj.save()
        with contextlib.suppress(Exception):
            managers = stage_obj.stage_managers.select_related("employee_user_id")
            users = [employee.employee_user_id for employee in managers]
            notify.send(
                request.user.employee_get,
                recipient=users,
                verb=gettext_noop("New candidate arrived on stage %(stage)s"),
                verb_params={"stage": str(stage_obj.stage)},
                icon="person-add",
                redirect=reverse("cbv-pipeline"),
            )

        return JsonResponse(
            {"type": "success", "message": _("Candidate stage updated")}
        )
    return JsonResponse(
        {"type": "danger", "message": _("Something went wrong, Try again.")}
    )


@login_required
@hx_request_required
@all_manager_can_enter(perm="recruitment.view_stagenote")
def view_note(request, cand_id):
    """
    This method renders a template components to view candidate remark or note
    Args:
        id : candidate instance id
    """
    candidate_obj = Candidate.objects.filter(id=cand_id).first()
    if not candidate_obj:
        messages.error(request, _("Candidate not found."))
        return HorillaRedirect(request)
    if not can_view_candidate(request.user, candidate_obj):
        return handle_no_permission(request)
    notes = candidate_obj.stagenote_set.all().order_by("-id")
    return render(
        request,
        "pipeline/pipeline_components/view_note.html",
        {"cand": candidate_obj, "notes": notes},
    )


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.add_stagenote")
def add_note(request, pk=None):
    """
    This method renders template component to add candidate remark
    """
    candidate_obj = Candidate.objects.filter(id=pk).first()
    if not candidate_obj:
        messages.error(request, _("Candidate not found."))
        return HorillaRedirect(request)
    if not can_manage_candidate_notes(
        request, candidate_obj, "recruitment.add_stagenote"
    ):
        return handle_no_permission(request)

    form = StageNoteForm(initial={"candidate_id": pk})
    if request.method == "POST":
        form = StageNoteForm(
            request.POST,
            request.FILES,
        )
        if form.is_valid():
            note, attachment_ids = form.save(commit=False)
            note.candidate_id = candidate_obj
            note.stage_id = candidate_obj.stage_id
            note.updated_by = request.user.employee_get
            note.save()
            note.stage_files.set(attachment_ids)
            messages.success(request, _("Note added successfully.."))
    notes = candidate_obj.stagenote_set.all().order_by("-id")
    notes = paginator_qry(notes, request.GET.get("page"))
    return render(
        request,
        "cbv/candidates/profile_notes_tab.html",
        {
            "candidate": candidate_obj,
            "note_form": form,
            "notes": notes,
        },
    )


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.add_stagenote")
def create_note(request, cand_id=None):
    """
    This method renders template component to add candidate remark
    """
    candidate_obj = Candidate.objects.filter(id=cand_id).first()
    if not candidate_obj:
        messages.error(request, _("Candidate not found."))
        return HorillaRedirect(request)
    if not can_manage_candidate_notes(
        request, candidate_obj, "recruitment.add_stagenote"
    ):
        return handle_no_permission(request)

    form = StageNoteForm(initial={"candidate_id": cand_id})
    if request.method == "POST":
        form = StageNoteForm(request.POST, request.FILES)
        if form.is_valid():
            note, attachment_ids = form.save(commit=False)
            note.candidate_id = candidate_obj
            note.stage_id = candidate_obj.stage_id
            note.updated_by = request.user.employee_get
            note.save()
            note.stage_files.set(attachment_ids)
            messages.success(request, _("Note added successfully.."))
            return redirect("view-note", cand_id=cand_id)
    notes = candidate_obj.stagenote_set.all().order_by("-id")
    return render(
        request,
        "pipeline/pipeline_components/view_note.html",
        {"note_form": form, "cand": candidate_obj, "notes": notes},
    )


@login_required
@manager_can_enter(perm="recruitment.change_stagenote")
def note_update(request, note_id):
    """
    This method is used to update the stage not
    Args:
        id : stage note instance id
    """
    note = StageNote.find(note_id)
    if not note:
        return HorillaRedirect(
            request, message=_("No Stage Note found matching the query.")
        )
    if not can_change_note(request, note):
        return handle_no_permission(request)

    form = StageNoteUpdateForm(instance=note)
    if request.POST:
        candidate = note.candidate_id
        form = StageNoteUpdateForm(request.POST, request.FILES, instance=note)
        if form.is_valid():
            # The note stays with its candidate, whatever the form names.
            form.instance.candidate_id = candidate
            form.save()
            messages.success(request, _("Note updated successfully..."))
            cand_id = note.candidate_id.id
            return redirect("view-note", cand_id=cand_id)

    return render(
        request, "pipeline/pipeline_components/update_note.html", {"form": form}
    )


@login_required
@manager_can_enter(perm="recruitment.change_stagenote")
def note_update_individual(request, note_id):
    """
    This method is used to update the stage not
    Args:
        id : stage note instance id
    """
    note = StageNote.find(note_id)
    if not note:
        return HorillaRedirect(
            request, message=_("No Stage Note found matching the query.")
        )
    if not can_change_note(request, note):
        return handle_no_permission(request)

    form = StageNoteForm(instance=note)
    if request.POST:
        form = StageNoteForm(request.POST, request.FILES, instance=note)
        if form.is_valid():
            form.save()
            messages.success(request, _("Note updated successfully..."))
            return HorillaRedirect(request)
    return render(
        request,
        "pipeline/pipeline_components/update_note_individual.html",
        {
            "form": form,
        },
    )


@login_required
@hx_request_required
def add_more_files(request, id):
    """
    This method is used to Add more files to the stage candidate note.
    Args:
        id : stage note instance id
    """
    note = StageNote.objects.filter(id=id).first()
    if not note:
        messages.error(request, _("Note not found."))
        return HorillaRedirect(request)
    if not can_manage_candidate_notes(request, note.candidate_id):
        return handle_no_permission(request)
    if request.method == "POST":
        files = request.FILES.getlist("files")
        files_ids = []
        for file in files:
            instance = StageFiles.objects.create(files=file)
            files_ids.append(instance.id)

            note.stage_files.add(instance.id)
    return redirect("view-note", cand_id=note.candidate_id.id)


@login_required
@hx_request_required
def add_more_individual_files(request, id):
    """
    This method is used to Add more files to the stage candidate note.
    Args:
        id : stage note instance id
    """
    note = StageNote.objects.filter(id=id).first()
    if not note:
        messages.error(request, _("Note not found."))
        return HorillaRedirect(request)
    if not can_manage_candidate_notes(request, note.candidate_id):
        return handle_no_permission(request)
    if request.method == "POST":
        files = request.FILES.getlist("files")
        files_ids = []
        for file in files:
            instance = StageFiles.objects.create(files=file)
            files_ids.append(instance.id)
            note.stage_files.add(instance.id)
        messages.success(request, _("Files uploaded successfully"))
    return redirect(f"/recruitment/add-note/{note.candidate_id.id}/")


@require_POST
@login_required
@hx_request_required
def delete_stage_note_file(request, id):
    """
    This method is used to delete the stage note file
    Args:
        id : stage file instance id
    """
    if stage_file := StageFiles.find(id):
        if not can_manage_note_file(request, stage_file):
            return handle_no_permission(request)
        stage_file.delete()
        messages.success(request, _("File deleted successfully"))
    else:
        messages.error(request, _("No Stage Files found matching the query."))

    return HttpResponse("")


@require_POST
@login_required
@hx_request_required
def delete_individual_note_file(request, id):
    """
    This method is used to delete the stage note file
    Args:
        id : stage file instance id
    """
    script = ""
    file = StageFiles.objects.filter(id=id).first()
    if file:
        if not can_manage_note_file(request, file):
            return handle_no_permission(request)
        file.delete()
        messages.success(request, _("File deleted successfully"))
    return HttpResponse(script)


@require_POST
@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.add_stagenote")
def candidate_can_view_note(request, id):
    note = StageNote.objects.filter(id=id)
    note_obj = note.first()
    if not note_obj:
        return HorillaRedirect(request, message=_("Note not found."))
    if not can_change_note(request, note_obj):
        return handle_no_permission(request)

    note.update(candidate_can_view=not note_obj.candidate_can_view)

    messages.success(request, _("Candidate view status updated"))
    return redirect("view-note", cand_id=note_obj.candidate_id.id)


@require_POST
@login_required
@permission_required(perm="recruitment.change_candidate")
def candidate_schedule_date_update(request):
    """
    This is a an ajax method to update schedule date for a candidate
    """
    candidate_id = request.POST.get("candidateId")
    schedule_date = request.POST.get("date")
    candidate_obj = Candidate.find(candidate_id)
    message = "Error"
    if candidate_obj:
        candidate_obj.schedule_date = schedule_date
        candidate_obj.save()
        message = "Congratulations"
    return JsonResponse({"message": message})


@login_required
@manager_can_enter(perm="recruitment.add_stage")
def stage(request):
    """
    This method is used to create stages, also several permission assigned to the stage managers
    """
    form = StageCreationForm(
        initial={"recruitment_id": request.GET.get("recruitment_id")}
    )
    if request.method == "POST":
        form = StageCreationForm(request.POST)
        if form.is_valid():
            stage_obj = form.save()
            stage_obj.stage_managers.set(
                Employee.objects.filter(id__in=form.data.getlist("stage_managers"))
            )
            stage_obj.save()
            recruitment_obj = stage_obj.recruitment_id
            rec_stages = (
                Stage.objects.filter(recruitment_id=recruitment_obj, is_active=True)
                .order_by("sequence")
                .last()
            )
            if rec_stages.sequence is None:
                stage_obj.sequence = 1
            else:
                stage_obj.sequence = rec_stages.sequence + 1
            stage_obj.save()
            messages.success(request, _("Stage added."))
            with contextlib.suppress(Exception):
                managers = stage_obj.stage_managers.select_related("employee_user_id")
                users = [employee.employee_user_id for employee in managers]
                notify.send(
                    request.user.employee_get,
                    recipient=users,
                    verb=gettext_noop(
                        "Stage %(stage_obj)s is updated on recruitment %(recruitment_id)s. You are chosen as one of the managers."
                    ),
                    verb_params={
                        "stage_obj": str(stage_obj),
                        "recruitment_id": str(stage_obj.recruitment_id),
                    },
                    icon="people-circle",
                    redirect=reverse("cbv-pipeline"),
                )

            return HorillaRedirect(request)
    return render(request, "stage/stage_form.html", {"form": form})


@login_required
@permission_required(perm="recruitment.view_stage")
def stage_view(request):
    """
    This method is used to render all stages to a template
    """
    stages = Stage.objects.all()
    stages = stages.filter(recruitment_id__is_active=True)
    recruitments = group_by_queryset(
        stages,
        "recruitment_id",
        request.GET.get("rpage"),
    )
    filter_obj = StageFilter()
    form = StageCreationForm()
    if stages.exists():
        template = "stage/stage_view.html"
    else:
        template = "stage/stage_empty.html"
    return render(
        request,
        template,
        {
            "data": paginator_qry(stages, request.GET.get("page")),
            "form": form,
            "f": filter_obj,
            "recruitments": recruitments,
        },
    )


@login_required
@hx_request_required
@permission_required(perm="recruitment.view_stage")
def stage_data(request, rec_id):
    stages = StageFilter(request.GET).qs.filter(recruitment_id__id=rec_id)
    previous_data = request.GET.urlencode()
    data_dict = parse_qs(previous_data)
    get_key_instances(Stage, data_dict)

    return render(
        request,
        "stage/stage_component.html",
        {
            "data": paginator_qry(stages, request.GET.get("page")),
            "filter_dict": data_dict,
            "pd": request.GET.urlencode(),
            "hx_target": request.META.get("HTTP_HX_TARGET"),
        },
    )


@login_required
@manager_can_enter(perm="recruitment.change_stage")
@hx_request_required
def stage_update(request, stage_id):
    """
    This method is used to update stage, if the managers changed then\
    permission assigned to new managers also
    Args:
        id : stage_id

    """
    stages = Stage.objects.get(id=stage_id)
    form = StageCreationForm(instance=stages)
    if request.method == "POST":
        form = StageCreationForm(request.POST, instance=stages)
        if form.is_valid():
            form.save()
            messages.success(request, _("Stage updated."))
            response = render(
                request, "recruitment/recruitment_form.html", {"form": form}
            )
            return HttpResponse(
                response.content.decode("utf-8") + "<script>location.reload();</script>"
            )
    return render(request, "stage/stage_update_form.html", {"form": form})


@login_required
@recruitment_manager_can_enter("recruitment.change_stage")
def update_stage_order(request, pk):
    """
    This method is used to update the stage sequence of the onboarding
    """
    recruitment = Recruitment.find(pk)
    if not recruitment:
        return HorillaRedirect(
            request, message=_("No Recruitment found matching the query.")
        )
    if not can_manage_recruitment(request, recruitment, "recruitment.change_stage"):
        return handle_no_permission(request)

    if request.method == "POST":
        try:
            order = json.loads(request.POST.get("order", "[]"))
            for index, stage_id in enumerate(order):
                stage = recruitment.stage_set.get(id=stage_id)
                stage.sequence = index + 1
                stage.save()
            messages.success(request, _("Sequence Updated Successfully"))
            return JsonResponse({"status": "success"})
        except Exception as e:
            messages.error(request, _("Error Updating Sequence.."))
            return JsonResponse(
                {"status": "error", "message": error_text(e)}, status=400
            )

    stages = recruitment.stage_set.order_by("sequence")

    return render(
        request,
        "cbv/pipeline/stage_order.html",
        {
            "stages": stages,
            "recruitment": recruitment,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("recruitment.add_candidate")
def add_candidate(request):
    """
    This method is used to add candidate directly to the stage
    """
    form = AddCandidateForm(initial={"stage_id": request.GET.get("stage_id")})
    if request.POST:
        form = AddCandidateForm(
            request.POST,
            request.FILES,
            initial={"stage_id": request.GET.get("stage_id")},
        )
        if form.is_valid():
            form.save()
            messages.success(request, _("Candidate Added"))
            return HorillaRedirect(request)
    return render(request, "pipeline/form/candidate_form.html", {"form": form})


@login_required
@require_http_methods(["POST"])
@hx_request_required
def stage_title_update(request, stage_id):
    """
    This method is used to update the name of recruitment stage
    """
    stage_obj = get_object_or_404(Stage, id=stage_id)
    employee = getattr(request.user, "employee_get", None)
    if not (
        holds_permission_on(request.user, "recruitment.change_stage", stage_obj)
        or (
            employee
            and (
                stage_obj.stage_managers.filter(pk=employee.pk).exists()
                or stage_obj.recruitment_id.recruitment_managers.filter(
                    pk=employee.pk
                ).exists()
            )
        )
    ):
        return HttpResponse(status=403)
    stage_obj.stage = request.POST["stage"]
    stage_obj.save()
    message = _("The stage title has been updated successfully")
    return HttpResponse(
        f'<div class="oh-alert-container"><div class="oh-alert oh-alert--animated oh-alert--success">{message}</div></div>'
    )


@login_required
@any_permission_required(
    perms=["recruitment.add_candidate", "onboarding.add_onboardingcandidate"]
)
def candidate(request):
    """
    This method used to create candidate
    """
    form = CandidateCreationForm()
    open_recruitment = Recruitment.objects.filter(closed=False, is_active=True)
    path = "/recruitment/candidate-view"
    template_name = "candidate/candidate_create_form.html"
    if request.META.get("HTTP_HX_REQUEST") == "true":
        template_name = "candidate/candidate_create_modal_form.html"
    if request.method == "POST":
        form = CandidateCreationForm(request.POST, request.FILES)
        if form.is_valid():
            candidate_obj = form.save(commit=False)
            candidate_obj.start_onboard = False
            candidate_obj.source = "software"
            if candidate_obj.stage_id is None:
                candidate_obj.stage_id = Stage.objects.filter(
                    recruitment_id=candidate_obj.recruitment_id, stage_type="initial"
                ).first()
            # when creating new candidate from onboarding view
            if request.GET.get("onboarding") == "True":
                candidate_obj.hired = True
                path = "/onboarding/candidates-view"
            if form.data.get("job_position_id"):
                candidate_obj.save()
                messages.success(request, _("Candidate added."))
            else:
                messages.error(request, _("Job position field is required"))
                return render(
                    request,
                    template_name,
                    {"form": form, "open_recruitment": open_recruitment},
                )
            if request.META.get("HTTP_HX_REQUEST") == "true":
                close_modal_script = ""
                if request.GET.get("container") != "true":
                    close_modal_script = (
                        "$('#objectCreateModal').removeClass('oh-modal--show');"
                    )
                container_reload_script = (
                    "$('#candidateMainContainer').html("
                    # The id="candidateListNavBar" wrapper must match the page
                    # template (candidates.html) — syncCandidateListNavBar()
                    # looks it up by id, so rebuilding the container without it
                    # breaks nav-bar hiding on every later edit-form open.
                    '\'<div id="candidateListNavBar"><div hx-get="/recruitment/nav-candidate/?" hx-trigger="load"></div></div>\' + '
                    '\'<div class="oh-checkpoint-badge mb-2" id="selectedInstances" data-ids="[]" data-clicked="" style="display: none"></div>\' + '
                    '\'<div class="oh-wrapper" id="listContainer"></div>\''
                    ");"
                    "htmx.process($('#candidateMainContainer')[0]);"
                )
                if request.GET.get("container") != "true":
                    container_reload_script = "$('#applyFilter').click();"
                return HttpResponse(
                    "<script>"
                    + close_modal_script
                    + container_reload_script
                    + "$('#reloadMessagesButton').click();"
                    + "</script>"
                )
            return redirect(path)

    return render(
        request,
        template_name,
        {"form": form, "open_recruitment": open_recruitment},
    )


@login_required
@permission_required(perm="recruitment.add_candidate")
def recruitment_stage_get(request, rec_id):
    """
    This method returns all stages as json
    """
    recruitment_obj = Recruitment.find(rec_id)

    if not recruitment_obj:
        return JsonResponse(
            {"error": _("No Recruitment found matching the query.")},
            status=404,
        )

    all_stages = recruitment_obj.stage_set.all()
    all_stage_json = serializers.serialize("json", all_stages)

    return JsonResponse({"stages": all_stage_json})


@login_required
@permission_required(perm="recruitment.view_candidate")
def candidate_view(request):
    """
    This method render all candidate to the template
    """
    view_type = request.GET.get("view")
    previous_data = request.GET.urlencode()
    candidates = Candidate.objects.filter(is_active=True)
    recruitments = Recruitment.objects.filter(closed=False, is_active=True)

    mails = list(Candidate.objects.values_list("email", flat=True))
    # Query the HorillaUser model to check if any email is present
    existing_emails = list(
        HorillaUser.objects.filter(username__in=mails).values_list("email", flat=True)
    )

    filter_obj = CandidateFilter(request.GET, queryset=candidates)
    if Candidate.objects.exists():
        template = "candidate/candidate_view.html"
    else:
        template = "candidate/candidate_empty.html"
    data_dict = parse_qs(previous_data)
    get_key_instances(Candidate, data_dict)

    # Store the candidates in the session
    request.session["filtered_candidates"] = [candidate.id for candidate in candidates]

    return render(
        request,
        template,
        {
            "data": paginator_qry(filter_obj.qs, request.GET.get("page")),
            "pd": previous_data,
            "f": filter_obj,
            "view_type": view_type,
            "filter_dict": data_dict,
            "gp_fields": CandidateReGroup.fields,
            "emp_list": existing_emails,
            "recruitments": recruitments,
        },
    )


@login_required
@hx_request_required
def interview_filter_view(request):
    """
    This method is used to filter Disciplinary Action.
    """

    previous_data = request.GET.urlencode()

    if holds_everywhere(request.user, "recruitment.view_interviewschedule"):
        interviews = InterviewSchedule.objects.all().order_by("-interview_date")
    else:
        interviews = InterviewSchedule.objects.filter(
            employee_id=request.user.employee_get.id
        ).order_by("-interview_date")
        interviews = rows_or_own(
            request.user,
            InterviewSchedule.objects.all().order_by("-interview_date"),
            interviews,
            "recruitment.view_interviewschedule",
        )

    if request.GET.get("sortby"):
        interviews = sortby(request, interviews, "sortby")

    dis_filter = InterviewFilter(request.GET, queryset=interviews).qs

    page_number = request.GET.get("page")
    page_obj = paginator_qry(dis_filter, page_number)
    data_dict = parse_qs(previous_data)
    get_key_instances(InterviewSchedule, data_dict)
    now = timezone.now()
    return render(
        request,
        "candidate/interview_list.html",
        {
            "data": page_obj,
            "pd": previous_data,
            "filter_dict": data_dict,
            "now": now,
        },
    )


@login_required
def interview_view(request):
    """
    This method render all interviews to the template
    """
    previous_data = request.GET.urlencode()

    if holds_everywhere(request.user, "recruitment.view_interviewschedule"):
        interviews = InterviewSchedule.objects.all().order_by("-interview_date")
    else:
        interviews = InterviewSchedule.objects.filter(
            employee_id=request.user.employee_get.id
        ).order_by("-interview_date")
        interviews = rows_or_own(
            request.user,
            InterviewSchedule.objects.all().order_by("-interview_date"),
            interviews,
            "recruitment.view_interviewschedule",
        )

    form = InterviewFilter(request.GET, queryset=interviews)
    page_number = request.GET.get("page")
    page_obj = paginator_qry(form.qs, page_number)
    previous_data = request.GET.urlencode()
    template = "candidate/interview_view.html"
    now = timezone.now()

    return render(
        request,
        template,
        {
            "data": page_obj,
            "pd": previous_data,
            "f": form,
            "now": now,
        },
    )


@require_POST
@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.change_interviewschedule")
def interview_employee_remove(request, interview_id, employee_id):
    """
    This view is used to remove the employees from the meeting ,
    Args:
        interview_id(int) : primarykey of the interview.
        employee_id(int) : primarykey of the employee
    """
    interview = InterviewSchedule.find(interview_id)
    if not interview:
        return HorillaRedirect(
            request, message=_("No Meeting found matching the query")
        )
    if not can_manage_candidate(
        request, interview.candidate_id, "recruitment.change_interviewschedule"
    ):
        return handle_no_permission(request)

    interview.employee_id.remove(employee_id)
    messages.success(request, _("Interviewer removed successfully."))
    interview.save()
    # return redirect(interview_filter_view)
    return HttpResponse("<script> $('#applyFilter').click();</script>")


@login_required
@permission_required(perm="recruitment.view_candidate")
def candidate_export(request):
    """
    This method is used to Export candidate data
    """
    if request.META.get("HTTP_HX_REQUEST"):
        export_column = CandidateExportForm()
        export_filter = CandidateFilter()
        content = {
            "export_filter": export_filter,
            "export_column": export_column,
        }
        return render(request, "candidate/export_filter.html", context=content)
    return export_data(
        request=request,
        model=Candidate,
        filter_class=CandidateFilter,
        form_class=CandidateExportForm,
        file_name="Candidate_export",
    )


@login_required
@permission_required(perm="recruitment.view_candidate")
def candidate_view_list(request):
    """
    This method renders all candidate on candidate_list.html template
    """
    previous_data = request.GET.urlencode()
    candidates = Candidate.objects.all()
    if request.GET.get("is_active") is None:
        candidates = candidates.filter(is_active=True)
    candidates = CandidateFilter(request.GET, queryset=candidates).qs
    return render(
        request,
        "candidate/candidate_list.html",
        {
            "data": paginator_qry(candidates, request.GET.get("page")),
            "pd": previous_data,
        },
    )


@login_required
@hx_request_required
@permission_required(perm="recruitment.view_candidate")
def candidate_view_card(request):
    """
    This method renders all candidate on candidate_card.html template
    """
    previous_data = request.GET.urlencode()
    candidates = Candidate.objects.all()
    if request.GET.get("is_active") is None:
        candidates = candidates.filter(is_active=True)
    candidates = CandidateFilter(request.GET, queryset=candidates).qs
    return render(
        request,
        "candidate/candidate_card.html",
        {
            "data": paginator_qry(candidates, request.GET.get("page")),
            "pd": previous_data,
        },
    )


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
@visible_candidate_required
def candidate_about_tab(request, pk, **kwargs):
    """
    method for rendering about tab
    """

    candidate_obj = Candidate.find(pk)
    if not candidate_obj:
        messages.error(request, _("Candidate not found"))
        return HorillaRedirect(request)
    return render(
        request,
        "cbv/candidates/profile_about_tab.html",
        {
            "candidate": candidate_obj,
        },
    )


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
@visible_candidate_required
def candidate_resume_tab(request, pk, **kwargs):
    """
    method for rendering resume tab
    """

    candidate_obj = Candidate.find(pk)
    return render(
        request,
        "cbv/candidates/profile_resume_tab.html",
        {
            "candidate": candidate_obj,
        },
    )


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
@visible_candidate_required
def candidate_survey_tab(request, pk, **kwargs):
    """
    method for rendering survey tab
    """

    candidate_obj = Candidate.find(pk)
    survey = RecruitmentSurveyAnswer.objects.filter(candidate_id=pk).first()
    return render(
        request,
        "cbv/candidates/profile_survey_tab.html",
        {
            "candidate": candidate_obj,
            "survey": survey,
        },
    )


# @login_required
# @manager_can_enter(perm="recruitment.view_candidate")
# def candidate_notes_tab(request, pk, **kwargs):
#     """
#     method for rendering notes tab
#     """

#     candidate_obj = Candidate.find(pk)
#     return render(
#         request,
#         "candidate/individual_view_note.html",
#         {
#             "candidate": candidate_obj,
#         },
#     )


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
@visible_candidate_required
def candidate_history_tab(request, pk, **kwargs):
    """
    method for rendering history tab
    """

    from recruitment.history import build_candidate_history_context

    candidate_obj = Candidate.find(pk)
    if candidate_obj is None:
        return HttpResponse()
    return render(
        request,
        "candidate/history.html",
        build_candidate_history_context(request, candidate_obj),
    )


@login_required
@all_manager_can_enter(perm="recruitment.view_candidate")
def candidate_onboarding_tab(request, pk, **kwargs):
    """
    method for rendering onboarding tab
    """
    from onboarding.access import can_view_onboarding_tasks

    candidate_obj = Candidate.find(pk)
    if candidate_obj is not None and not can_view_onboarding_tasks(
        request.user, candidate_obj
    ):
        return handle_no_permission(request)
    return render(
        request,
        "cbv/candidates/profile_onboarding_tab.html",
        {
            "candidate": candidate_obj,
        },
    )


@login_required
@all_manager_can_enter(perm="recruitment.view_candidate")
@visible_candidate_required
def candidate_rating_tab(request, pk, **kwargs):
    """
    method for rendering rating tab
    """

    candidate_obj = Candidate.find(pk)
    if not candidate_obj:
        return HorillaRedirect(request, message=_("Candidate not found."))

    ratings = candidate_obj.candidate_rating.all().order_by("-id")
    ratings = paginator_qry(ratings, request.GET.get("page"))
    return render(
        request,
        "candidate/rating_tab.html",
        {
            "candidate": candidate_obj,
            "ratings": ratings,
        },
    )


@login_required
@manager_can_enter(perm="recruitment.view_candidate")
@visible_candidate_required
def candidate_interview_tab(request, pk, **kwargs):
    """
    method for rendering interview tab
    """

    candidate_obj = Candidate.find(pk)
    if not candidate_obj:
        return HorillaRedirect(request, message=_("Candidate not found."))

    interviews = candidate_obj.candidate_interview.all().order_by("-interview_date")
    interviews = paginator_qry(interviews, request.GET.get("page"))
    return render(
        request,
        "cbv/candidates/profile_interview_tab.html",
        {
            "candidate": candidate_obj,
            "interviews": interviews,
        },
    )


def scheduled_interview_tab(request, pk, **kwargs):
    """
    method for rendering interview tab
    """
    employee = Employee.objects.get(id=pk)
    interviews = InterviewSchedule.objects.filter(employee_id=employee)
    if not (
        holds_permission_on(
            request.user, "recruitment.view_interviewschedule", employee
        )
        or request.user == employee.employee_user_id
        or check_manager(request.user.employee_get, employee)
    ):
        # A recruitment manager sees the interviews of their own candidates.
        interviews = interviews.filter(
            candidate_id__in=visible_candidates(request.user).values("pk")
        )
    interviews = interviews.order_by("-interview_date")
    interviews = Paginator(interviews, 10).get_page(request.GET.get("page"))
    return render(
        request,
        "tabs/scheduled_interview.html",
        {"interviews": interviews, "employee": employee},
    )


@login_required
@all_manager_can_enter(perm="recruitment.view_candidate")
def candidate_view_individual(request, cand_id, **kwargs):
    """
    This method is used to view profile of candidate.
    """
    # candidate_obj = Candidate.find(cand_id)
    # # if not candidate_obj:
    # #     messages.error(request, _("Candidate not found"))
    # #     return HorillaRedirect(request)

    # mails = list(Candidate.objects.values_list("email", flat=True))
    # # Query the HorillaUser model to check if any email is present
    # existing_emails = list(
    #     HorillaUser.objects.filter(username__in=mails).values_list("email", flat=True)
    # )
    # ratings = candidate_obj.candidate_rating.all()
    # documents = CandidateDocument.objects.filter(candidate_id=cand_id)
    # rating_list = []
    # avg_rate = 0
    # for rating in ratings:
    #     rating_list.append(rating.rating)
    # if len(rating_list) != 0:
    #     avg_rate = round(sum(rating_list) / len(rating_list))

    # # Retrieve the filtered candidate from the session
    # filtered_candidate_ids = request.session.get("filtered_candidates", [])

    # # Convert the string to an actual list of integers
    # requests_ids = (
    #     ast.literal_eval(filtered_candidate_ids)
    #     if isinstance(filtered_candidate_ids, str)
    #     else filtered_candidate_ids
    # )

    # next_id = None
    # previous_id = None

    # for index, req_id in enumerate(requests_ids):
    #     if req_id == cand_id:

    #         if index == len(requests_ids) - 1:
    #             next_id = None
    #         else:
    #             next_id = requests_ids[index + 1]
    #         if index == 0:
    #             previous_id = None
    #         else:
    #             previous_id = requests_ids[index - 1]
    #         break

    # now = timezone.now()

    return render(
        request,
        "candidate/individual.html",
        # {
        #     "candidate": candidate_obj,
        #     "previous": previous_id,
        #     "next": next_id,
        #     "requests_ids": requests_ids,
        #     "emp_list": existing_emails,
        #     "average_rate": avg_rate,
        #     "documents": documents,
        #     "now": now,
        # },
    )


def _query_param_truthy(get_dict, key):
    val = get_dict.get(key)
    if val is None:
        return False
    return str(val).lower() in ("true", "1", "yes")


def _onboarding_container_request(request):
    return request.GET.get("container") == "true" and _query_param_truthy(
        request.GET, "onboarding"
    )


@login_required
@manager_can_enter(
    perms=["recruitment.change_candidate", "onboarding.change_onboardingcandidate"]
)
def candidate_update(request, cand_id, **kwargs):
    """
    Used to update or change the candidate
    Args:
        id : candidate_id
    """
    try:
        candidate_obj = Candidate.objects.get(id=cand_id)
        edit_perms = (
            "recruitment.change_candidate",
            "onboarding.change_onboardingcandidate",
        )
        if not any(
            can_manage_candidate(request, candidate_obj, perm) for perm in edit_perms
        ):
            return handle_no_permission(request)
        current_recruitment_id = candidate_obj.recruitment_id_id
        form = CandidateCreationForm(instance=candidate_obj)
        path = "/recruitment/candidate-view"
        template_name = "candidate/candidate_create_form.html"
        if request.META.get("HTTP_HX_REQUEST") == "true":
            template_name = "candidate/candidate_create_modal_form.html"
        if request.method == "POST":
            form = CandidateCreationForm(
                request.POST, request.FILES, instance=candidate_obj
            )
            if form.is_valid():
                recruitment = form.cleaned_data.get("recruitment_id")
                if (
                    recruitment is not None
                    and recruitment.pk != current_recruitment_id
                    and not any(
                        holds_permission_on(request.user, perm, recruitment)
                        for perm in edit_perms
                    )
                    and not works_on_recruitment(request.user, recruitment)
                ):
                    return handle_no_permission(request)
                candidate_obj = form.save()
                if candidate_obj.stage_id is None:
                    candidate_obj.stage_id = Stage.objects.filter(
                        recruitment_id=candidate_obj.recruitment_id,
                        stage_type="initial",
                    ).first()
                if candidate_obj.stage_id is not None:
                    if (
                        candidate_obj.stage_id.recruitment_id
                        != candidate_obj.recruitment_id
                    ):
                        candidate_obj.stage_id = (
                            candidate_obj.recruitment_id.stage_set.filter(
                                stage_type="initial"
                            ).first()
                        )
                if _query_param_truthy(request.GET, "onboarding"):
                    candidate_obj.hired = True
                    path = "/onboarding/candidates-view"
                candidate_obj.save()
                messages.success(request, _("Candidate Updated Successfully."))
                if request.META.get("HTTP_HX_REQUEST") == "true":
                    close_modal_script = ""
                    if request.GET.get("container") != "true":
                        close_modal_script = (
                            "$('#objectCreateModal').removeClass('oh-modal--show');"
                        )
                    if request.GET.get("container") == "true":
                        if _query_param_truthy(request.GET, "onboarding"):
                            _onboarding_candidates_url = reverse("candidates-view")
                            container_reload_script = (
                                "if (window.history && history.pushState) { "
                                f"history.pushState({{}}, '', '{_onboarding_candidates_url}'); "
                                "}"
                                "document.body.classList.remove('onboarding-list-hide-toolbar');"
                                "var nav = document.getElementById('onboardingCandidatesNavBar');"
                                "if (nav) { nav.style.display = ''; }"
                                "var tagRow = nav && nav.querySelector('#filterTagContainerSectionNav');"
                                "if (tagRow) { tagRow.innerHTML = ''; }"
                                "var list = document.getElementById('listContainer');"
                                "if (list) { list.innerHTML = ''; }"
                                "setTimeout(function () { "
                                "var b = document.getElementById('applyFilter'); "
                                "if (b) { b.click(); } }, 100);"
                            )
                        else:
                            _recruitment_candidates_url = reverse("candidate-view")
                            container_reload_script = (
                                "if (window.history && history.pushState) { "
                                f"history.pushState({{}}, '', '{_recruitment_candidates_url}'); "
                                "}"
                                # Deferred a tick: this response is itself the
                                # htmx swap target's (#candidateMainContainer)
                                # new content, so replacing that same
                                # container's HTML synchronously here races
                                # htmx's own swap/settle bookkeeping on it --
                                # observed as a "removeChild: not a child of
                                # this node" console error. Queuing it as a
                                # separate task lets htmx finish settling the
                                # current swap first.
                                "setTimeout(function () {"
                                "$('#candidateMainContainer').html("
                                # Must match candidates.html's real markup --
                                # missing the id="candidateListNavBar" wrapper
                                # here left that element absent from the DOM
                                # after every save, so syncCandidateListNavBar()
                                # (in candidates.html) could never find it again
                                # to hide it on the next Edit, leaving the
                                # search/filter/Create toolbar visible over
                                # the edit form from the second edit onward.
                                '\'<div id="candidateListNavBar"><div hx-get="/recruitment/nav-candidate/?" hx-trigger="load"></div></div>\' + '
                                '\'<div class="oh-checkpoint-badge mb-2" id="selectedInstances" data-ids="[]" data-clicked="" style="display: none"></div>\' + '
                                '\'<div class="oh-wrapper" id="listContainer"></div>\''
                                ");"
                                "htmx.process($('#candidateMainContainer')[0]);"
                                "}, 0);"
                            )
                    else:
                        container_reload_script = "$('#applyFilter').click();"
                    return HttpResponse(
                        "<script>"
                        + close_modal_script
                        + container_reload_script
                        + "$('#reloadMessagesButton').click();"
                        + "</script>"
                    )
                return redirect(path)
        if not holds_everywhere(request.user, *edit_perms):
            # The recruitments the user may move the candidate to (checked above).
            # Narrowed for the page only: clean() reads the posted recruitment.
            field = form.fields["recruitment_id"]
            field.queryset = field.queryset.filter(
                Q(pk=current_recruitment_id)
                | Q(pk__in=visible_recruitments(request.user).values("pk"))
            )
        onboarding_container_mode = _onboarding_container_request(request)
        return render(
            request,
            template_name,
            {
                "form": form,
                "onboarding_container_mode": onboarding_container_mode,
            },
        )
    except (Candidate.DoesNotExist, OverflowError):
        messages.error(request, _("Candidate Does not exists.."))
    return HorillaRedirect(request)


@require_POST
@transaction.atomic
@login_required
@manager_can_enter(perm="recruitment.change_candidate")
def candidate_conversion(request, cand_id, **kwargs):
    container_request = request.GET.get("container") == "true"
    # Conversion creates an employee and a login account: an HR action.
    if not (
        request.user.has_perm("employee.add_employee")
        and request.user.has_perm("recruitment.change_candidate")
    ):
        return handle_no_permission(request)
    work_where_held(request.user, "recruitment.change_candidate")
    work_where_held(request.user, "employee.add_employee")
    candidate_obj = Candidate.find(cand_id)

    if not candidate_obj:
        messages.error(request, _("Candidate not found"))
        if container_request:
            return JsonResponse({"message": "Candidate not found"}, status=404)
        return HorillaRedirect(request)

    if candidate_obj.converted_employee_id:
        messages.info(request, _("This candidate is already converted to an employee."))
        if container_request:
            return JsonResponse({"message": "Already converted"}, status=200)
        return HorillaRedirect(request)

    if (
        not candidate_obj.is_active
        or candidate_obj.canceled
        or candidate_obj.is_offer_rejected()
    ):
        messages.error(
            request, _("Only active, non-rejected candidates can be converted.")
        )
        if container_request:
            return JsonResponse({"message": "Candidate not eligible"}, status=400)
        return HorillaRedirect(request)

    user_exists = HorillaUser.objects.filter(username=candidate_obj.email).exists()
    employee_exists = Employee.objects.filter(
        employee_user_id__username=candidate_obj.email
    ).exists()

    if user_exists:
        messages.error(request, _("User instance with this mail already exists"))
    elif not employee_exists:
        try:
            new_employee = Employee(
                employee_first_name=candidate_obj.name,
                email=candidate_obj.email,
                phone=candidate_obj.mobile,
                gender=candidate_obj.gender,
                is_directly_converted=True,
            )
            new_employee.save()

            work_info = new_employee.employee_work_info
            work_info.job_position_id = candidate_obj.job_position_id
            work_info.department_id = candidate_obj.job_position_id.department_id
            work_info.company_id = candidate_obj.recruitment_id.company_id
            work_info.save()

            Document.objects.bulk_create(
                [
                    Document(
                        title=doc.title,
                        employee_id=new_employee,
                        document=doc.document,
                        status=doc.status,
                        reject_reason=doc.reject_reason,
                    )
                    for doc in candidate_obj.candidatedocument_set.all()
                ]
            )

            candidate_obj.converted_employee_id = new_employee
            candidate_obj.save()
            messages.success(
                request,
                _("Candidate has been successfully converted into an employee."),
            )
        except IntegrityError:
            messages.warning(
                request, _("An error occurred while creating employee data.")
            )

    else:
        messages.info(request, _("An employee with this email already exists"))

    if container_request:
        return JsonResponse({"message": "Success"}, status=200)

    if "HTTP_HX_REQUEST" in request.META:
        return HttpResponse(status=204, headers={"HX-Refresh": "true"})

    return HorillaRedirect(request)


@require_POST
@login_required
@manager_can_enter(perm="recruitment.change_candidate")
def delete_profile_image(request, obj_id):
    """
    This method is used to delete the profile image of the candidate
    Args:
        obj_id : candidate instance id
    """
    candidate_obj = Candidate.find(obj_id)
    if not candidate_obj:
        return HorillaRedirect(
            request, message=_("No Candidate found matching the query.")
        )
    if not can_manage_candidate(request, candidate_obj):
        return handle_no_permission(request)

    try:
        if candidate_obj.profile:
            storage, name = candidate_obj.profile.storage, candidate_obj.profile.name
            candidate_obj.profile = None
            candidate_obj.save()
            storage.delete(name)
            messages.success(request, _("Profile image removed."))
    except Exception:
        logger.exception("The photo of candidate %s was not removed", obj_id)
    return redirect("rec-candidate-update", cand_id=obj_id)


@login_required
@permission_required(perm="recruitment.view_history")
def candidate_history(request, cand_id):
    """
    This method is used to view candidate stage changes
    Args:
        id : candidate_id
    """
    candidate_obj = Candidate.find(cand_id)
    if not candidate_obj:
        return HorillaRedirect(
            request, message=_("No Candidate found matching the query.")
        )

    candidate_history_queryset = candidate_obj.history.all()
    return render(
        request,
        "candidate/candidate_history.html",
        {"history": candidate_history_queryset},
    )


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.change_candidate")
def form_send_mail(request, cand_id=None):
    """
    This method is used to render the bootstrap modal content body form
    """
    candidate_obj = None
    stage_id = None
    if request.GET.get("stage_id"):
        stage_id = eval_validate(request.GET.get("stage_id"))
    if cand_id:
        candidate_obj = Candidate.objects.filter(id=cand_id).first()
        if not candidate_obj:
            return HttpResponse()
    candidates = manageable_candidates(request)
    if candidate_obj is not None and not can_manage_candidate(request, candidate_obj):
        return handle_no_permission(request)
    if stage_id and isinstance(stage_id, int):
        candidates = candidates.filter(stage_id__id=stage_id)
    else:
        stage_id = None

    # Onboarding "Bulk Mail": the list rows are CandidateStage records, whose pks
    # are not Candidate ids, so hand the modal the stage's candidates plus a
    # CandidateStage pk -> Candidate pk map to translate the row selection.
    onboarding_stage_id = None
    onboarding_candidate_map = {}
    raw_onboarding_stage_id = request.GET.get("onboarding_stage_id", "")
    if raw_onboarding_stage_id.isdigit():
        onboarding_stage_id = int(raw_onboarding_stage_id)
        candidates = candidates.filter(
            onboarding_stage__onboarding_stage_id__id=onboarding_stage_id
        )
        onboarding_candidate_map = {
            str(stage_pk): candidate_pk
            for stage_pk, candidate_pk in candidates.values_list(
                "onboarding_stage__pk", "pk"
            )
        }

    HorillaMailTemplate.objects.get_or_create(
        title="Candidate Portal Login",
        defaults={
            "body": (
                "<div style=\"font-family: 'Segoe UI', Arial, sans-serif; background-color: #f4f6f9; padding: 24px;\">"
                '<div style="max-width: 640px; margin: auto; background: #ffffff; border-radius: 12px; padding: 28px; '
                'box-shadow: 0 4px 14px rgba(0,0,0,0.08); border: 1px solid #eceff3;">'
                '<h2 style="margin: 0 0 18px 0; color: #1f2937; font-size: 22px;">Candidate Portal Login Details</h2>'
                '<p style="font-size: 14px; color: #374151; line-height: 1.7; margin: 0 0 14px 0;">'
                "Hi {{instance.get_full_name}},</p>"
                '<p style="font-size: 14px; color: #374151; line-height: 1.7; margin: 0 0 16px 0;">'
                "You can track your application status from the candidate portal using the credentials below.</p>"
                '<div style="margin: 18px 0; padding: 16px; background: #f9fafb; border-left: 4px solid hsl(8, 77%, 56%); border-radius: 8px;">'
                '<p style="margin: 0 0 8px 0; font-size: 14px; color: #111827;">'
                "<strong>Portal Link:</strong> "
                '<a href="{{ request.scheme }}://{{ request.get_host }}/recruitment/candidate-login/" target="_blank" '
                'style="color: hsl(8, 77%, 56%); text-decoration: none;">'
                "{{ request.scheme }}://{{ request.get_host }}/recruitment/candidate-login/"
                "</a></p>"
                '<p style="margin: 0 0 8px 0; font-size: 14px; color: #111827;"><strong>Username (Email):</strong> {{instance.email}}</p>'
                '<p style="margin: 0; font-size: 14px; color: #111827;"><strong>Password:</strong> the one in your invitation email</p>'
                "</div>"
                '<p style="font-size: 13px; color: #6b7280; margin: 0 0 18px 0;">'
                "For security, please keep these credentials private.</p>"
                '<hr style="border: none; border-top: 1px solid #e5e7eb; margin: 20px 0;">'
                '<p style="font-size: 13px; color: #6b7280; margin: 0;">Regards,</p>'
                '<p style="font-size: 13px; color: #111827; margin: 6px 0 0 0;"><strong>{{self.get_full_name}} | {{self.get_department}} | {{self.get_company}}</strong></p>'
                "</div></div>"
            )
        },
    )
    templates = (
        HorillaMailTemplate.objects.all()
        if request.user.has_perm("base.view_horillamailtemplate")
        else HorillaMailTemplate.objects.none()
    )
    return render(
        request,
        "pipeline/pipeline_components/send_mail.html",
        {
            "cand": candidate_obj,
            "templates": templates,
            "candidates": candidates,
            "stage_id": stage_id,
            "onboarding_stage_id": onboarding_stage_id,
            "onboarding_candidate_map": onboarding_candidate_map,
            "searchWords": MailTemplateForm().get_template_language(),
        },
    )


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.add_interviewschedule")
def interview_schedule(request, cand_id):
    """
    This method is used to Schedule interview to candidate
    Args:
        cand_id : candidate instance id
    """
    candidate = Candidate.objects.get(id=cand_id)
    candidates = Candidate.objects.filter(id=cand_id)
    template = "pipeline/pipeline_components/schedule_interview.html"
    form = ScheduleInterviewForm(initial={"candidate_id": candidate})
    form.fields["candidate_id"].queryset = candidates
    if request.method == "POST":
        form = ScheduleInterviewForm(request.POST)
        if form.is_valid():
            form.save()
            emp_ids = form.cleaned_data["employee_id"]
            cand_id = form.cleaned_data["candidate_id"]
            interview_date = form.cleaned_data["interview_date"]
            interview_time = form.cleaned_data["interview_time"]
            users = [employee.employee_user_id for employee in emp_ids]
            notify.send(
                request.user.employee_get,
                recipient=users,
                verb=gettext_noop(
                    "You are scheduled as an interviewer for an interview with %(name)s on %(interview_date)s at %(interview_time)s."
                ),
                verb_params={
                    "name": str(cand_id.name),
                    "interview_date": str(interview_date),
                    "interview_time": str(interview_time),
                },
                icon="people-circle",
                redirect=reverse("interview-view"),
            )

            messages.success(request, _("Interview Scheduled successfully."))
            return HorillaRedirect(request)
    return render(request, template, {"form": form, "cand_id": cand_id})


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.add_interviewschedule")
def create_interview_schedule(request):
    """
    This method is used to Schedule interview to candidate
    Args:
        cand_id : candidate instance id
    """
    candidates = Candidate.objects.all()
    template = "candidate/interview_form.html"
    form = ScheduleInterviewForm()
    form.fields["candidate_id"].queryset = candidates
    if request.method == "POST":
        form = ScheduleInterviewForm(request.POST)
        if form.is_valid():
            form.save()
            emp_ids = form.cleaned_data["employee_id"]
            cand_id = form.cleaned_data["candidate_id"]
            interview_date = form.cleaned_data["interview_date"]
            interview_time = form.cleaned_data["interview_time"]
            users = [employee.employee_user_id for employee in emp_ids]
            notify.send(
                request.user.employee_get,
                recipient=users,
                verb=gettext_noop(
                    "You are scheduled as an interviewer for an interview with %(name)s on %(interview_date)s at %(interview_time)s."
                ),
                verb_params={
                    "name": str(cand_id.name),
                    "interview_date": str(interview_date),
                    "interview_time": str(interview_time),
                },
                icon="people-circle",
                redirect=reverse("interview-view"),
            )

            messages.success(request, _("Interview Scheduled successfully."))
    return render(request, template, {"form": form})


@require_POST
@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.delete_interviewschedule")
def interview_delete(request, interview_id):
    """
    Deletes an interview schedule.
    Args:
        interview_id: InterviewSchedule instance ID
    """
    interview = InterviewSchedule.objects.filter(id=interview_id).first()
    if interview and not can_manage_candidate(
        request, interview.candidate_id, "recruitment.delete_interviewschedule"
    ):
        return handle_no_permission(request)
    try:
        InterviewSchedule.objects.get(id=interview_id).delete()
        messages.success(request, _("Interview deleted successfully."))
    except:
        messages.error(request, _("Scheduled Interview not found"))
    if request.META.get("HTTP_HX_REQUEST") == "true":
        return HttpResponse(
            "<script>"
            "$('#applyFilter').click();"
            "$('#reloadMessagesButton').click();"
            "</script>"
        )
    return HorillaRedirect(request)


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.change_interviewschedule")
def interview_edit(request, interview_id):
    """
    This method is used to Edit Schedule interview
    Args:
        interview_id : interview schedule instance id
    """
    interview = InterviewSchedule.objects.get(id=interview_id)
    view = request.GET["view"]
    if view == "true":
        candidates = Candidate.objects.all()
        view = "true"
    else:
        candidates = Candidate.objects.filter(id=interview.candidate_id.id)
        view = "false"
    template = "pipeline/pipeline_components/schedule_interview_update.html"
    form = ScheduleInterviewForm(instance=interview)
    form.fields["candidate_id"].queryset = candidates
    if request.method == "POST":
        form = ScheduleInterviewForm(request.POST, instance=interview)
        if form.is_valid():
            emp_ids = form.cleaned_data["employee_id"]
            cand_id = form.cleaned_data["candidate_id"]
            interview_date = form.cleaned_data["interview_date"]
            interview_time = form.cleaned_data["interview_time"]
            form.save()
            users = [employee.employee_user_id for employee in emp_ids]
            notify.send(
                request.user.employee_get,
                recipient=users,
                verb=gettext_noop(
                    "You are scheduled as an interviewer for an interview with %(name)s on %(interview_date)s at %(interview_time)s."
                ),
                verb_params={
                    "name": str(cand_id.name),
                    "interview_date": str(interview_date),
                    "interview_time": str(interview_time),
                },
                icon="people-circle",
                redirect=reverse("interview-view"),
            )
            messages.success(request, _("Interview updated successfully."))
            return HorillaRedirect(request)
    return render(
        request,
        template,
        {
            "form": form,
            "interview_id": interview_id,
            "view": view,
        },
    )


@login_required
@hx_request_required
def get_interview_managers(request):
    cand_id = request.GET.get("candidate_id")
    form = ScheduleInterviewForm()
    candidate_obj = Candidate.find(cand_id) if cand_id else None
    if candidate_obj and not can_view_candidate(request.user, candidate_obj):
        candidate_obj = None
    if candidate_obj:
        recruitment_managers = candidate_obj.recruitment_id.recruitment_managers.all()
        stage_managers = (
            candidate_obj.stage_id.stage_managers.all()
            if candidate_obj.stage_id
            else recruitment_managers.none()
        )
        managers = (recruitment_managers | stage_managers).distinct()
        form.fields["employee_id"].queryset = managers
    else:
        form.fields["employee_id"].queryset = form.fields["employee_id"].queryset.none()
    pk = request.GET.get("pk")
    if pk:
        try:
            interviewer = InterviewSchedule.objects.get(id=pk)
            if can_view_interview(request.user, interviewer):
                form.fields["employee_id"].initial = interviewer.employee_id.all()
        except InterviewSchedule.DoesNotExist:
            pass
    return render(
        request,
        "candidate/interview_form.html",
        {"form": form, "CBV": True},
    )


@login_required
def get_managers(request):
    cand_id = request.GET.get("cand_id")
    candidate_obj = Candidate.find(cand_id)
    if not candidate_obj or not can_view_candidate(request.user, candidate_obj):
        return JsonResponse({"employees": {}})

    stage_obj = Stage.objects.filter(recruitment_id=candidate_obj.recruitment_id.id)

    # Combine the querysets into a single iterable
    all_managers = chain(
        candidate_obj.recruitment_id.recruitment_managers.all(),
        *[stage.stage_managers.all() for stage in stage_obj],
    )

    # Extract unique managers from the combined iterable
    unique_managers = list(set(all_managers))

    # Assuming you have a list of employee objects called 'unique_managers'
    employees_dict = {
        employee.id: employee.get_full_name() for employee in unique_managers
    }
    return JsonResponse({"employees": employees_dict})


@require_POST
@login_required
@manager_can_enter(perm="recruitment.change_candidate")
def send_acknowledgement(request):
    """
    This method is used to send acknowledgement mail to the candidate
    """
    candidate_id = request.POST.get("id")
    subject = request.POST.get("subject")
    bdy = request.POST.get("body")
    candidate_ids = request.POST.getlist("candidates")
    allowed = manageable_candidates(request)
    candidates = allowed.filter(id__in=candidate_ids)

    other_attachments = request.FILES.getlist("other_attachments")

    if candidate_id:
        candidate_obj = allowed.filter(id=candidate_id)
    else:
        candidate_obj = Candidate.objects.none()
    candidates = (candidates | candidate_obj).distinct()

    template_attachment_ids = request.POST.getlist("template_attachments")
    if template_attachment_ids and not request.user.has_perm(
        "base.view_horillamailtemplate"
    ):
        return handle_no_permission(request)
    for candidate in candidates:
        records = {"instance": candidate, "self": request.user.employee_get}
        attachments = [
            (file.name, file.read(), file.content_type) for file in other_attachments
        ]
        bodys = list(
            HorillaMailTemplate.objects.filter(
                id__in=template_attachment_ids
            ).values_list("body", flat=True)
        )
        documents = [mail_document(render_mail_text(html, records)) for html in bodys]
        if None in documents:
            messages.error(request, no_document_message(candidate))
            continue
        attachments += [("Document", item, "application/pdf") for item in documents]

        render_bdy = render_mail_text(bdy, records)
        to = candidate.email
        email = EmailMessage(
            subject=subject,
            body=render_bdy,
            to=[to],
        )
        email.content_subtype = "html"

        email.attachments = attachments
        try:
            email.send()
            messages.success(request, _("Mail sent to candidate"))
        except Exception as e:
            logger.exception(e)
            messages.error(request, _("Something went wrong"))
    return HorillaRedirect(request)


@require_POST
@login_required
@manager_can_enter(perm="recruitment.change_candidate")
def candidate_sequence_update(request):
    """
    This method is used to update the sequence of candidate
    """
    sequence_data = json.loads(request.POST.get("sequenceData", "{}"))
    for cand_id, seq in sequence_data.items():
        cand = Candidate.objects.get(id=cand_id)
        if not can_move_candidate(request, cand):
            continue
        cand.sequence = seq
        cand.save()

    return JsonResponse({"message": "Sequence updated", "type": "info"})


@require_POST
@login_required
@recruitment_manager_can_enter(perm="recruitment.change_stage")
def stage_sequence_update(request):
    """
    This method is used to update the sequence of the stages
    """
    sequence_data = json.loads(request.POST.get("sequence", "{}"))
    if not sequence_data:
        messages.error(request, _("Missing Sequence"))
        return JsonResponse({"type": "error", "message": _("Missing Sequence")})

    for stage_id, seq in sequence_data.items():
        stage = Stage.objects.get(id=stage_id)
        if not can_manage_recruitment(
            request, stage.recruitment_id, "recruitment.change_stage"
        ):
            continue
        stage.sequence = seq
        stage.save()
    messages.success(request, _("Stage sequence updated"))
    return JsonResponse({"type": "success", "message": "Stage sequence updated"})


@login_required
def candidate_select(request):
    """
    This method is used for select all in candidate
    """
    page_number = request.GET.get("page")

    if page_number == "all":
        employees = Candidate.objects.filter(is_active=True)
    else:
        employees = Candidate.objects.all()
    employees = visible_candidates(request.user, employees)

    employee_ids = [str(emp.id) for emp in employees]
    total_count = employees.count()

    context = {"employee_ids": employee_ids, "total_count": total_count}

    return JsonResponse(context, safe=False)


@login_required
def candidate_select_filter(request):
    """
    This method is used to select all filtered candidates
    """
    page_number = request.GET.get("page")
    filtered = request.GET.get("filter")
    filters = json.loads(filtered) if filtered else {}
    context = {}

    if page_number == "all":
        candidate_filter = CandidateFilter(
            filters, queryset=visible_candidates(request.user)
        )

        # Get the filtered queryset
        filtered_candidates = candidate_filter.qs

        candidate_ids = [str(cand.id) for cand in filtered_candidates]
        total_count = filtered_candidates.count()

        context = {"employee_ids": candidate_ids, "total_count": total_count}

    return JsonResponse(context)


@require_POST
@login_required
def create_candidate_rating(request, cand_id):
    """
    This method is used to create rating for the candidate
    Args:
        cand_id : candidate instance id
    """
    candidate = Candidate.find(cand_id)
    if candidate:
        if not can_rate_candidate(request, candidate):
            return handle_no_permission(request)
        employee_id = request.user.employee_get
        rating = request.POST.get("rating")
        CandidateRating.objects.create(
            candidate_id=candidate, rating=rating, employee_id=employee_id
        )
    else:
        messages.error(request, _("No Candidate found matching the query"))

    return redirect("cbv-pipeline")


# ///////////////////////////////////////////////
# talent pool
# ///////////////////////////////////////////////


@login_required
@manager_can_enter(perm="recruitment.view_skillzone")
def skill_zone_view(request):
    """
    This method is used to show Talent pool view
    """
    candidates = visible_pool_candidates(
        request.user, SkillZoneCandFilter(request.GET).qs.filter(is_active=True)
    )
    skill_groups = group_by_queryset(
        candidates,
        "skill_zone_id",
        request.GET.get("page"),
        "page",
    )

    all_zones = []
    for zone in skill_groups:
        all_zones.append(zone["grouper"])

    skill_zone_filtered = SkillZoneFilter(request.GET).qs.filter(is_active=True)
    all_zone_objects = list(skill_zone_filtered)
    unused_skill_zones = list(set(all_zone_objects) - set(all_zones))

    unused_zones = []
    for zone in unused_skill_zones:
        unused_zones.append(
            {
                "grouper": zone,
                "list": [],
                "dynamic_name": "",
            }
        )
    skill_groups = skill_groups.object_list + unused_zones
    skill_groups = paginator_qry(skill_groups, request.GET.get("page"))
    previous_data = request.GET.urlencode()
    data_dict = parse_qs(previous_data)
    get_key_instances(SkillZone, data_dict)
    if skill_groups.object_list:
        template = "skill_zone/skill_zone_view.html"
    else:
        template = "skill_zone/empty_skill_zone.html"

    context = {
        "pd": previous_data,
        "filter_dict": data_dict,
        "model": SkillZone(),
        "f": SkillZoneCandFilter(),
        "skill_zones": skill_groups,
        "page": request.GET.get("page"),
    }
    return render(request, template, context=context)


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.add_skillzone")
def skill_zone_create(request):
    """
    This method is used to create Talent pool.
    """
    form = SkillZoneCreateForm()
    if request.method == "POST":
        form = SkillZoneCreateForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, _("Talent Pool created successfully."))
            form = SkillZoneCreateForm()

    return render(
        request,
        "skill_zone/skill_zone_form.html",
        {"form": form},
    )


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.change_skillzone")
def skill_zone_update(request, sz_id):
    """
    This method is used to update Talent pool.
    """
    skill_zone = SkillZone.objects.get(id=sz_id)
    form = SkillZoneCreateForm(instance=skill_zone)
    if request.method == "POST":
        form = SkillZoneCreateForm(request.POST, instance=skill_zone)
        if form.is_valid():
            form.save()
            messages.success(request, _("Talent Pool updated successfully."))
    return render(
        request,
        "skill_zone/skill_zone_form.html",
        {"form": form, "sz_id": sz_id},
    )


@require_POST
@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.delete_skillzone")
def skill_zone_delete(request, sz_id):
    """
    function used to delete Talent pool.

    Parameters:
    request (HttpRequest): The HTTP request object.
    sz_id : Talent pool id

    Returns:
    GET : return Talent pool view template
    """
    try:
        skill_zone = SkillZone.find(sz_id)
        if skill_zone:
            if not can_manage_talent_pool(
                request, skill_zone, "recruitment.delete_skillzone"
            ):
                return handle_no_permission(request)
            skill_zone.delete()
            messages.success(request, _("Talent pool deleted successfully."))
        else:
            messages.error(request, _("Talent pool not found."))
    except ProtectedError:
        messages.error(request, _("Related entries exists"))
    return HttpResponse(
        "<script>$('.filterButton').first().click();reloadMessage();</script>"
    )


@require_POST
@login_required
@manager_can_enter(perm="recruitment.change_skillzone")
def skill_zone_archive(request, sz_id):
    """
    function used to archive or un-archive Talent pool.

    Parameters:
    request (HttpRequest): The HTTP request object.
    sz_id : Talent pool id

    Returns:
    GET : return Talent pool view template
    """
    skill_zone = SkillZone.find(sz_id)
    if skill_zone:
        if not can_manage_talent_pool(
            request, skill_zone, "recruitment.change_skillzone"
        ):
            return handle_no_permission(request)
        is_active = skill_zone.is_active
        if is_active == True:
            skill_zone.is_active = False
            skill_zone_candidates = SkillZoneCandidate.objects.filter(
                skill_zone_id=sz_id
            )
            for i in skill_zone_candidates:
                i.is_active = False
                i.save()
            messages.success(request, _("Talent pool archived successfully."))
        else:
            skill_zone.is_active = True
            skill_zone_candidates = SkillZoneCandidate.objects.filter(
                skill_zone_id=sz_id
            )
            for i in skill_zone_candidates:
                i.is_active = True
                i.save()
            messages.success(request, _("Talent pool unarchived successfully."))
        skill_zone.save()
    else:
        messages.error(request, _("Talent pool not found."))
    if request.META.get("HTTP_HX_REQUEST") == "true":
        response = HttpResponse(status=204)
        response["HX-Trigger"] = "skillZoneContainerReload"
        return response
    return redirect(skill_zone_view)


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.view_skillzone")
def skill_zone_filter(request):
    """
    This method is used to filter and show Talent pool view.
    """
    template = "skill_zone/skill_zone_list.html"
    if request.GET.get("view") == "card":
        template = "skill_zone/skill_zone_card.html"

    candidates = SkillZoneCandFilter(request.GET).qs
    skill_zone_filtered = SkillZoneFilter(request.GET).qs
    if request.GET.get("is_active") == "false":
        skill_zone_filtered = SkillZoneFilter(request.GET).qs.filter(is_active=False)
        candidates = SkillZoneCandFilter(request.GET).qs.filter(is_active=False)

    else:
        skill_zone_filtered = SkillZoneFilter(request.GET).qs.filter(is_active=True)
        candidates = SkillZoneCandFilter(request.GET).qs.filter(is_active=True)
    candidates = visible_pool_candidates(request.user, candidates)
    skill_groups = group_by_queryset(
        candidates,
        "skill_zone_id",
        request.GET.get("page"),
        "page",
    )
    all_zones = []
    for zone in skill_groups:
        all_zones.append(zone["grouper"])

    all_zone_objects = list(skill_zone_filtered)
    unused_skill_zones = list(set(all_zone_objects) - set(all_zones))

    unused_zones = []
    for zone in unused_skill_zones:
        unused_zones.append(
            {
                "grouper": zone,
                "list": [],
                "dynamic_name": "",
            }
        )
    skill_groups = skill_groups.object_list + unused_zones
    skill_groups = paginator_qry(skill_groups, request.GET.get("page"))
    previous_data = request.GET.urlencode()
    data_dict = parse_qs(previous_data)
    get_key_instances(SkillZone, data_dict)
    context = {
        "skill_zones": skill_groups,
        "pd": previous_data,
        "filter_dict": data_dict,
    }
    return render(
        request,
        template,
        context,
    )


@login_required
@manager_can_enter(perm="recruitment.view_skillzonecandidate")
def skill_zone_cand_card_view(request, sz_id):
    """
    This method is used to show Talent pool candidates.

    Parameters:
    request (HttpRequest): The HTTP request object.
    sz_cand_id : Talent pool id

    Returns:
    GET : return Talent pool candidate view template
    """
    skill_zone = SkillZone.objects.get(id=sz_id)
    template = "skill_zone_cand/skill_zone_cand_view.html"
    sz_candidates = SkillZoneCandidate.objects.filter(
        skill_zone_id=skill_zone, is_active=True
    )
    context = {
        "sz_candidates": paginator_qry(sz_candidates, request.GET.get("page")),
        "pd": request.GET.urlencode(),
        "sz_id": sz_id,
    }
    return render(request, template, context)


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.add_skillzonecandidate")
def skill_zone_candidate_create(request, sz_id):
    """
    This method is used to add candidates to a Talent pool.

    Parameters:
    request (HttpRequest): The HTTP request object.
    sz_cand_id : Talent pool id

    Returns:
    GET : return Talent pool candidate create template
    """
    skill_zone = SkillZone.objects.get(id=sz_id)
    template = "skill_zone_cand/skill_zone_cand_form.html"
    form = SkillZoneCandidateForm(initial={"skill_zone_id": skill_zone})
    if request.method == "POST":
        form = SkillZoneCandidateForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, _("Candidate added successfully."))
            return HorillaRedirect(request)

    return render(request, template, {"form": form, "sz_id": sz_id})


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.change_skillzonecandidate")
def skill_zone_cand_edit(request, sz_cand_id):
    """
    This method is used to edit candidates in a Talent pool.

    Parameters:
    request (HttpRequest): The HTTP request object.
    sz_cand_id : Talent pool candidate id

    Returns:
    GET : return Talent pool candidate edit template
    """
    skill_zone_cand = SkillZoneCandidate.objects.filter(id=sz_cand_id).first()
    template = "skill_zone_cand/skill_zone_cand_form.html"
    form = SkillZoneCandidateForm(instance=skill_zone_cand)
    if request.method == "POST":
        form = SkillZoneCandidateForm(request.POST, instance=skill_zone_cand)
        if form.is_valid():
            form.save()
            messages.success(request, _("Candidate edited successfully."))
            return HorillaRedirect(request)
    return render(request, template, {"form": form, "sz_cand_id": sz_cand_id})


@login_required
@hx_request_required
@manager_can_enter(perm="recruitment.view_skillzonecandidate")
def skill_zone_cand_filter(request):
    """
    This method is used to filter the talent pool candidates
    """
    template = "skill_zone_cand/skill_zone_cand_card.html"
    if request.GET.get("view") == "list":
        template = "skill_zone_cand/skill_zone_cand_list.html"

    candidates = visible_pool_candidates(request.user)
    candidates_filter = SkillZoneCandFilter(request.GET, queryset=candidates).qs
    previous_data = request.GET.urlencode()
    data_dict = parse_qs(previous_data)
    get_key_instances(SkillZoneCandidate, data_dict)
    context = {
        "candidates": paginator_qry(candidates_filter, request.GET.get("page")),
        "pd": previous_data,
        "filter_dict": data_dict,
        "f": SkillZoneCandFilter(),
    }
    return render(
        request,
        template,
        context,
    )


@require_POST
@login_required
@manager_can_enter(perm="recruitment.delete_skillzonecandidate")
def skill_zone_cand_archive(request, sz_cand_id):
    """
    function used to archive or un-archive Talent pool candidate.

    Parameters:
    request (HttpRequest): The HTTP request object.
    sz_cand_id : Talent pool candidate id

    Returns:
    GET : return Talent pool candidate view template
    """
    try:
        skill_zone_cand = SkillZoneCandidate.objects.get(id=sz_cand_id)
        if not can_manage_candidate(
            request,
            skill_zone_cand.candidate_id,
            "recruitment.delete_skillzonecandidate",
        ):
            return handle_no_permission(request)
        is_active = skill_zone_cand.is_active
        if is_active == True:
            skill_zone_cand.is_active = False
            messages.success(request, _("Candidate archived successfully.."))

        else:
            skill_zone_cand.is_active = True
            messages.success(request, _("Candidate unarchived successfully.."))

        skill_zone_cand.save()
    except SkillZoneCandidate.DoesNotExist:
        messages.error(request, _("No Candidate found matching the query."))
    return redirect(skill_zone_view)


@require_POST
@login_required
@manager_can_enter(perm="recruitment.delete_skillzonecandidate")
def skill_zone_cand_delete(request, sz_cand_id):
    """
    function used to delete Talent pool candidate.

    Parameters:
    request (HttpRequest): The HTTP request object.
    sz_cand_id : Talent pool candidate id

    Returns:
    GET : return Talent pool view template
    """
    try:
        skill_zone_cand = SkillZoneCandidate.objects.get(id=sz_cand_id)
        if not can_manage_candidate(
            request,
            skill_zone_cand.candidate_id,
            "recruitment.delete_skillzonecandidate",
        ):
            return handle_no_permission(request)
        skill_zone_cand.delete()
        messages.success(request, _("Candidate deleted successfully.."))
    except SkillZoneCandidate.DoesNotExist:
        messages.error(request, _("Candidate not found."))
    except ProtectedError:
        messages.error(request, _("Related entries exists"))
    if request.META.get("HTTP_HX_REQUEST") == "true":
        response = HttpResponse(status=204)
        response["HX-Trigger"] = "skillZoneContainerReload"
        return response
    return redirect(skill_zone_view)


@login_required
@hx_request_required
@own_write_rule("the candidate or the talent pool permission")
def to_skill_zone(request, cand_id):
    """
    This method is used to Add candidate into talent pool
    Args:
        cand_id : candidate instance id
    """
    if not (
        request.user.has_perm("recruitment.change_candidate")
        or request.user.has_perm("recruitment.add_skillzonecandidate")
    ):
        messages.info(request, _("You don't have permission."))
        return HorillaRedirect(request)

    work_where_held(
        request.user,
        "recruitment.change_candidate",
        "recruitment.add_skillzonecandidate",
    )
    candidate = Candidate.objects.get(id=cand_id)
    template = "skill_zone_cand/to_skill_zone_form.html"
    form = ToSkillZoneForm(
        initial={
            "candidate_id": candidate,
            "skill_zone_ids": SkillZoneCandidate.objects.filter(
                candidate_id=candidate
            ).values_list("skill_zone_id", flat=True),
        }
    )
    if request.method == "POST":
        form = ToSkillZoneForm(request.POST)
        if form.is_valid():
            skill_zones = form.cleaned_data["skill_zone_ids"]
            for zone in skill_zones:
                if not SkillZoneCandidate.objects.filter(
                    candidate_id=candidate, skill_zone_id=zone
                ).exists():
                    zone_candidate = SkillZoneCandidate()
                    zone_candidate.candidate_id = candidate
                    zone_candidate.skill_zone_id = zone
                    zone_candidate.reason = form.cleaned_data["reason"]
                    zone_candidate.save()
            messages.success(request, _("Candidate added to talent pool successfully"))
            return HorillaRedirect(request)
    return render(request, template, {"form": form, "cand_id": cand_id})


@require_POST
@login_required
def update_candidate_rating(request, cand_id):
    """
    This method is used to update the candidate rating
    Args:
        id : candidate rating instance id
    """
    candidate = Candidate.find(cand_id)
    if candidate:
        if not can_rate_candidate(
            request, candidate, "recruitment.change_candidaterating"
        ):
            return handle_no_permission(request)
        employee_id = request.user.employee_get
        rating = request.POST.get("rating")
        rate = CandidateRating.objects.get(
            candidate_id=candidate, employee_id=employee_id
        )
        rate.rating = int(rating)
        rate.save()
    else:
        messages.error(request, _("No Candidate found matching the query"))

    return redirect("cbv-pipeline")


def open_recruitments(request):
    """
    This method is used to render the open recruitment page
    """
    recruitments = Recruitment.default.filter(
        closed=False, is_published=True, is_active=True
    )
    context = {
        "recruitments": recruitments,
    }
    response = render(request, "recruitment/open_recruitments.html", context)
    response["X-Frame-Options"] = "ALLOW-FROM *"

    return response


def recruitment_details(request, id):
    """
    This method is used to render the recruitment details sidebar fragment.

    Public/unauthenticated visitors can view this (it's reached from the
    public open-recruitments page); recruitment_details.html itself gates
    the sensitive applied/capacity numbers behind
    perms.recruitment.view_recruitment.

    A top-level browser navigation (Sec-Fetch-Mode: navigate) is redirected
    to the open-recruitments page. If the recruitment does not exist or is
    closed, an error message is shown and the user is redirected back.

    Args:
        request: The HTTP request.
        id: Primary key of the recruitment to display.
    """
    # This endpoint returns only the sidebar fragment loaded via HTMX from
    # the open-recruitments page; a genuine top-level browser navigation
    # (e.g. someone bookmarking/sharing this exact URL) should land on that
    # real public page instead of a bare "Method Not Allowed" error.
    if request.headers.get("Sec-Fetch-Mode") == "navigate":
        return redirect(reverse("open-recruitments"))
    # The same rule as the public listing: open, published and active.
    recruitment_obj = Recruitment.default.filter(
        id=id, closed=False, is_published=True, is_active=True
    ).first()
    if not recruitment_obj:
        messages.error(request, _("Recruitment not found."))
        return HorillaRedirect(request)
    context = {
        "recruitment": recruitment_obj,
    }
    return render(request, "recruitment/recruitment_details.html", context)


@login_required
@manager_can_enter("recruitment.view_candidate")
def get_mail_log(request, pk):
    """
    This method is used to track mails sent along with the status
    """

    candidate_obj = Candidate.find(pk)
    if not candidate_obj:
        return HorillaRedirect(request, message=_("Candidate not found."))

    if not can_view_candidate(request.user, candidate_obj):
        return handle_no_permission(request)

    tracked_mails = candidate_mail_log(request.user, candidate_obj)
    return render(
        request,
        "candidate/mail_log.html",
        {
            "candidate": candidate_obj,
            "tracked_mails": tracked_mails,
        },
    )


@require_POST
@login_required
@hx_request_required
@permission_required("recruitment.add_recruitmentgeneralsetting")
@company_setting
def candidate_self_tracking(request):
    """
    This method is used to update the recruitment general setting
    """
    selected_company = request.session.get("selected_company")
    company_id = (
        None if not selected_company or selected_company == "all" else selected_company
    )
    settings, created = RecruitmentGeneralSetting.objects.get_or_create(
        company_id_id=company_id
    )
    if request.POST.get("candidate_self_tracking") == "true":
        settings.candidate_self_tracking = True
        message = _("Application Tracking is enabled ")
    else:
        settings.candidate_self_tracking = False
        message = _("Application Tracking is disabled ")
    settings.save()
    messages.success(request, message)
    return HttpResponse("<script>$('#reloadMessagesButton').click()</script>")


@require_POST
@login_required
@hx_request_required
@permission_required("recruitment.add_recruitmentgeneralsetting")
@company_setting
def candidate_self_tracking_rating_option(request):
    """
    This method is used to enable/disable the selt tracking rating field
    """
    selected_company = request.session.get("selected_company")
    company_id = (
        None if not selected_company or selected_company == "all" else selected_company
    )
    settings, created = RecruitmentGeneralSetting.objects.get_or_create(
        company_id_id=company_id
    )
    if request.POST.get("candidate_self_tracking") == "true":
        settings.show_overall_rating = True
        message = _("Rating visibility is enabled ")
    else:
        settings.show_overall_rating = False
        message = _("Rating visibility is disabled ")
    settings.save()
    messages.success(request, message)
    return HttpResponse("<script>$('#reloadMessagesButton').click()</script>")


@require_POST
@login_required
@hx_request_required
@permission_required("recruitment.add_recruitmentgeneralsetting")
@company_setting
def default_probation_period(request):
    """
    This method is used to update the recruitment general setting's default
    probation period, used to auto-fill a candidate's probation end date
    """
    selected_company = request.session.get("selected_company")
    company_id = (
        None if not selected_company or selected_company == "all" else selected_company
    )
    settings, created = RecruitmentGeneralSetting.objects.get_or_create(
        company_id_id=company_id
    )
    try:
        settings.default_probation_period = max(
            0, int(request.POST.get("default_probation_period"))
        )
        settings.save()

        candidates = Candidate.objects.filter(joining_date__isnull=False)
        if company_id is not None:
            candidates = candidates.filter(recruitment_id__company_id=company_id)
        else:
            companies_with_override = RecruitmentGeneralSetting.objects.exclude(
                company_id__isnull=True
            ).values_list("company_id_id", flat=True)
            candidates = candidates.exclude(
                recruitment_id__company_id__in=companies_with_override
            )
        candidates = list(candidates)
        for candidate in candidates:
            candidate.probation_end = candidate.joining_date + timedelta(
                days=settings.default_probation_period
            )
        Candidate.objects.bulk_update(candidates, ["probation_end"])

        messages.success(request, _("Default probation period updated"))
    except (TypeError, ValueError):
        messages.error(request, _("Enter a valid number of days"))
    return HttpResponse("<script>$('#reloadMessagesButton').click()</script>")


# The candidate login checks its password itself, so neither django-axes nor
# the failed-login handler sees it. Without a limit an emailed password could
# be guessed without end. Per email: guessing one candidate's password. Per
# client address, higher: one office or network behind a shared address must
# not lock each other out.
CANDIDATE_LOGIN_WINDOW = 15 * 60
CANDIDATE_LOGIN_EMAIL_LIMIT = 5
CANDIDATE_LOGIN_ADDRESS_LIMIT = 20


def _candidate_login_counters(request, email):
    from horilla.client_ip import client_ip

    return (
        (f"candidate-login:email:{email.lower()}", CANDIDATE_LOGIN_EMAIL_LIMIT),
        (
            f"candidate-login:address:{client_ip(request) or 'unknown'}",
            CANDIDATE_LOGIN_ADDRESS_LIMIT,
        ),
    )


def _candidate_login_blocked(counters):
    return any(cache.get(key, 0) >= limit for key, limit in counters)


def _record_candidate_login_failure(counters):
    for key, _limit in counters:
        if not cache.add(key, 1, CANDIDATE_LOGIN_WINDOW):
            try:
                cache.incr(key)
            except ValueError:
                cache.set(key, 1, CANDIDATE_LOGIN_WINDOW)


def candidate_login(request):
    if request.method == "POST":
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "").strip()

        counters = _candidate_login_counters(request, email)
        if _candidate_login_blocked(counters):
            return render(
                request,
                "candidate/self_login.html",
                {"error": _("Too many attempts. Please try again in a few minutes.")},
                status=429,
            )

        backend = CandidateAuthenticationBackend()
        candidate = backend.authenticate(request, username=email, password=password)

        if candidate is not None and not candidate.has_portal_access:
            # Archived candidates, and candidates of an archived or closed
            # recruitment, keep their password but lose portal access until
            # they are unarchived / the recruitment is reopened.
            return render(
                request,
                "candidate/self_login.html",
                {
                    "error": _(
                        "Your access to application tracking has been disabled. "
                        "Please contact the recruiter."
                    )
                },
            )

        if candidate is not None:
            cache.delete(counters[0][0])
            # A new session key on login, so a key planted before it is useless.
            request.session.cycle_key()
            request.session["candidate_id"] = candidate.id
            request.session["candidate_email"] = candidate.email
            # The login page shows no messages, so one left by an earlier action
            # (e.g. "You have been logged out.") would otherwise surface here.
            list(messages.get_messages(request))
            messages.success(request, _("Logged in successfully."))
            return redirect("candidate-self-status-tracking")
        else:
            _record_candidate_login_failure(counters)
            return render(
                request, "candidate/self_login.html", {"error": "Invalid credentials"}
            )

    if request.GET.get("disabled"):
        return render(
            request,
            "candidate/self_login.html",
            {
                "error": _(
                    "Your access to application tracking has been disabled. "
                    "Please contact the recruiter."
                )
            },
        )
    return render(request, "candidate/self_login.html")


@login_required
@require_http_methods(["POST"])
@manager_can_enter(perm="recruitment.change_candidate")
def candidate_send_invitation(request, cand_id):
    """
    Mail the candidate a freshly generated password for the application
    tracking page. Every call replaces the earlier password; the new one only
    takes effect once the mail has gone out, so a failed send leaves the
    candidate's current login working.
    """
    reload_messages = HttpResponse(
        "<script>$('#reloadMessagesButton').click()</script>"
    )

    candidate = Candidate.objects.filter(id=cand_id).first()
    if candidate is None:
        messages.error(request, _("No Candidate found matching the query."))
        return reload_messages
    if not can_manage_candidate(request, candidate):
        return handle_no_permission(request)
    if not candidate.email:
        messages.error(request, _("The candidate has no email address."))
        return reload_messages
    if not candidate.self_tracking_enabled():
        messages.error(request, _("Application Tracking is disabled for this company."))
        return reload_messages

    password = Candidate.generate_portal_password()
    company = (
        candidate.recruitment_id.company_id if candidate.recruitment_id_id else None
    )
    company_name = company.company if company else "Horilla"
    body = render_to_string(
        "candidate/invitation_mail.html",
        {
            "candidate": candidate,
            "password": password,
            "company_name": company_name,
            "login_url": mail_base_address(request).url + reverse("candidate-login"),
        },
    )
    email = EmailMessage(
        subject=_("Your application tracking login - %(company)s")
        % {"company": company_name},
        body=body,
        to=[candidate.email],
    )
    email.content_subtype = "html"
    try:
        email.send()
    except Exception as e:
        logger.exception(e)
        messages.error(request, _("The invitation could not be sent."))
        return reload_messages

    candidate.issue_portal_password(password)
    messages.success(
        request,
        _("Invitation sent to %(email)s.") % {"email": candidate.email},
    )
    return reload_messages


def candidate_logout(request):
    """Logs out the candidate by clearing session data."""

    request.session.pop("candidate_id", None)
    request.session.pop("candidate_email", None)
    messages.success(request, _("You have been logged out."))
    return redirect("candidate-login")


# Big enough that the first page already fills the scroll boxes of the tracking
# page (interviews, documents, notes), so nothing grows after the first paint.
TRACKING_PAGE_SIZE = 12


def _candidate_tracking_sections(candidate):
    """
    The three lists shown on the tracking page, keyed by the section name the
    "load more" endpoint uses.
    """
    return {
        "interviews": candidate.candidate_interview.annotate(
            is_today=Case(
                When(interview_date=date.today(), then=0),
                default=1,
                output_field=IntegerField(),
            )
        )
        .prefetch_related("employee_id")
        .order_by("is_today", "-interview_date", "interview_time", "-id"),
        "documents": candidate.candidatedocument_set.select_related(
            "document_request_id"
        ).order_by("-id"),
        "notes": candidate.stagenote_set.filter(candidate_can_view=True)
        .select_related("stage_id", "updated_by")
        .order_by("-id"),
    }


def _employee_role_resolver(candidate):
    """
    Returns `role(employee, stage, default)`: the part an employee plays in the
    candidate's recruitment (Recruitment Manager, then Stage Manager of the given
    stage), else `default`. The tracking page shows this to the candidate in
    place of the badge id in `str(employee)`, which means nothing to them.
    """
    recruitment = candidate.recruitment_id
    recruitment_managers = (
        set(recruitment.recruitment_managers.values_list("id", flat=True))
        if recruitment
        else set()
    )
    stage_managers = {}

    def role(employee, stage, default):
        if employee.id in recruitment_managers:
            return _("Recruitment Manager")
        if stage is None:
            return default
        if stage.id not in stage_managers:
            stage_managers[stage.id] = set(
                stage.stage_managers.values_list("id", flat=True)
            )
        if employee.id in stage_managers[stage.id]:
            return _("Stage Manager")
        return default

    return role


def _label_note_authors(page_obj, candidate):
    """
    Give each note of the page an `author_name` and `author_role` for the
    tracking page; a candidate's own note keeps the candidate's name, no role.
    """
    role = _employee_role_resolver(candidate)
    for note in page_obj:
        employee = note.updated_by
        if employee is None:
            note.author_name = note.candidate_id.get_full_name()
            note.author_role = ""
        else:
            note.author_name = employee.get_full_name()
            note.author_role = role(employee, note.stage_id, _("Recruiter"))
    return page_obj


def _label_interviewers(page_obj, candidate):
    """
    Give each interview of the page its `interviewers`, each an employee's name
    and role in this recruitment (as for the notes), judged by the candidate's
    current stage.
    """
    role = _employee_role_resolver(candidate)
    stage = candidate.stage_id
    for interview in page_obj:
        interview.interviewers = [
            {
                "name": employee.get_full_name(),
                "role": role(employee, stage, _("Interviewer")),
            }
            for employee in interview.employee_id.all()
        ]
    return page_obj


def _filter_tracking_interviews(queryset, status):
    """
    Narrow the tracking page's interviews to one of its filter tabs: completed,
    expired (not completed and past) or upcoming (not completed, today onwards).
    Any other value leaves the list as it is.
    """
    today = date.today()
    if status == "completed":
        return queryset.filter(completed=True)
    if status == "expired":
        return queryset.filter(completed=False, interview_date__lt=today)
    if status == "upcoming":
        return queryset.filter(completed=False, interview_date__gte=today)
    return queryset


def _candidate_tracking_context(candidate):
    """
    Build the context for the candidate application tracking page, including
    the recruitment pipeline progress (done / current / upcoming per stage).
    Interviews, documents and notes are paginated; the first page is rendered
    here and the rest is loaded on scroll by `candidate_tracking_items`.
    """
    sections = _candidate_tracking_sections(candidate)
    pages = {
        name: Paginator(queryset, TRACKING_PAGE_SIZE).get_page(1)
        for name, queryset in sections.items()
    }
    _label_note_authors(pages["notes"], candidate)
    _label_interviewers(pages["interviews"], candidate)

    stages = []
    if candidate.recruitment_id_id:
        # Hired is the end of the pipeline whatever its stored sequence is
        # (stages added later get a higher sequence than the Hired stage).
        pipeline = sorted(
            (
                stage
                for stage in candidate.recruitment_id.stage_set.all()
                if stage.stage_type != "cancelled"
            ),
            key=lambda stage: (
                stage.stage_type == "shortlisted",
                stage.sequence or 0,
                stage.id,
            ),
        )
        current_index = next(
            (
                i
                for i, stage in enumerate(pipeline)
                if stage.id == candidate.stage_id_id
            ),
            -1,
        )
        for index, stage in enumerate(pipeline):
            if candidate.canceled and index == current_index:
                state = "rejected"
            elif candidate.hired or candidate.converted:
                state = "done"
            elif index < current_index:
                state = "done"
            elif index == current_index:
                state = "current"
            else:
                state = "upcoming"
            stages.append({"name": stage.stage, "state": state})

    # "Stage N of M" and the completion percentage in the hero. A hired
    # candidate has been through every stage whatever the current one is.
    stage_total = len(stages)
    if candidate.hired or candidate.converted:
        stage_position = stage_total
    else:
        stage_position = max(current_index + 1, 0) if stages else 0
    progress_percent = round(stage_position / stage_total * 100) if stage_total else 0

    # The page wears the colour theme of the company the candidate is
    # recruited for, not the viewer's session (candidates are anonymous).
    from horilla_theme.models import CompanyTheme, HorillaColorTheme

    company = (
        candidate.recruitment_id.company_id if candidate.recruitment_id_id else None
    )
    company_theme = (
        CompanyTheme.objects.filter(company=company).select_related("theme").first()
        if company
        else None
    )
    theme_obj = (
        company_theme.theme
        if company_theme and company_theme.theme
        else HorillaColorTheme.objects.filter(is_default=True).first()
    )

    return {
        "theme_obj": theme_obj,
        "tracking_company": company,
        "candidate": candidate,
        "stages": stages,
        "candidate_initials": "".join(
            word[0] for word in candidate.get_full_name().split()[:2]
        ).upper(),
        "interview_filters": [
            ("", _("All")),
            ("upcoming", _("Upcoming")),
            ("completed", _("Completed")),
            ("expired", _("Expired")),
        ],
        "stage_total": stage_total,
        "stage_position": stage_position,
        "progress_percent": progress_percent,
        "interviews_page": pages["interviews"],
        "documents_page": pages["documents"],
        "notes_page": pages["notes"],
        "interviews_count": pages["interviews"].paginator.count,
        "documents_count": pages["documents"].paginator.count,
        "notes_count": pages["notes"].paginator.count,
        "pending_documents_count": sections["documents"]
        .filter(Q(document__isnull=True) | Q(document=""))
        .count(),
    }


@candidate_login_required
@hx_request_required
def candidate_tracking_items(request, cand_id, section):
    """
    Next page of one of the tracking page's lists (interviews, documents or
    notes), rendered as rows plus the next "load more" trigger.
    """
    candidate = candidate_reachable_by(request, cand_id)
    if candidate is None:
        return HttpResponse(status=404)
    queryset = _candidate_tracking_sections(candidate).get(section)
    if queryset is None:
        return HttpResponse(status=404)
    status = ""
    if section == "interviews":
        status = request.GET.get("status", "")
        queryset = _filter_tracking_interviews(queryset, status)
    page_obj = Paginator(queryset, TRACKING_PAGE_SIZE).get_page(request.GET.get("page"))
    if section == "notes":
        _label_note_authors(page_obj, candidate)
    elif section == "interviews":
        _label_interviewers(page_obj, candidate)
    return render(
        request,
        f"candidate/tracking/{section}_items.html",
        {"candidate": candidate, "page_obj": page_obj, "status": status},
    )


@candidate_login_required
def candidate_self_status_tracking(request):
    """
    This method is accessed by the candidates
    """
    candidate_id = request.session.get("candidate_id")

    if not candidate_id:
        return redirect("candidate-login/")

    candidate = Candidate.objects.get(pk=candidate_id)
    return render(
        request,
        "candidate/candidate_self_tracking.html",
        _candidate_tracking_context(candidate),
    )


@login_required
@manager_can_enter("recruitment.add_candidate")
def candidate_self_status_tracking_managers_view(request, cand_id):
    """
    This method is accessed by the candidates
    """
    # The candidate's own company decides, not the company picked in the
    # switcher ("All Company" has a setting of its own and may be off).
    target = Candidate.objects.filter(pk=cand_id).first()
    self_tracking_feature = bool(target and target.self_tracking_enabled())
    if self_tracking_feature:
        candidate_id = request.session.get("candidate_id")
        if can_view_candidate(request.user, target):
            request.session["candidate_id"] = cand_id
            candidate_id = cand_id

        if not candidate_id:
            return redirect("candidate-login/")

        candidate = Candidate.objects.get(pk=candidate_id)

        return render(
            request,
            "candidate/candidate_self_tracking.html",
            _candidate_tracking_context(candidate),
        )
    return render(request, "404.html")


@login_required
@hx_request_required
@permission_required("recruitment.add_rejectreason")
def create_reject_reason(request):
    """
    This method is used to create/update the reject reasons
    """
    instance_id = eval_validate(str(request.GET.get("instance_id")))
    instance = None
    if instance_id:
        instance = RejectReason.objects.get(id=instance_id)
    form = RejectReasonForm(instance=instance)
    if request.method == "POST":
        form = RejectReasonForm(request.POST, instance=instance)
        if form.is_valid():
            form.save()
            messages.success(request, _("Reject reason saved"))
            return HorillaRedirect(request)
    return render(request, "settings/reject_reason_form.html", {"form": form})


@login_required
@permission_required("recruitment.view_recruitment")
def self_tracking_feature(request):
    """
    Recruitment optional feature for candidate self tracking
    """
    return render(request, "recruitment/settings/settings.html")


@require_POST
@login_required
@hx_request_required
@permission_required("recruitment.delete_rejectreason")
def delete_reject_reason(request):
    """
    This method is used to delete the reject reasons
    """
    id = request.GET.get("id")
    if not (reason := RejectReason.find(id)):
        messages.error(request, _("No Rejection Reason found matching the query."))
        return HttpResponse("<script>$('.reload-record').click();</script>")

    is_last = RejectReason.objects.count() == 1
    reason.delete()
    messages.success(request, _(f"{reason.title} is deleted."))
    script = (
        "$('.reload-record').click();"
        if is_last
        else "$('#reloadMessagesButton').click();"
    )
    return HttpResponse(f"<script>{script}</script>")


# Loaded once per worker process at import time (spaCy model load is slow;
# never call spacy.load() inside a request-handling function).
_resume_nlp = spacy.load("en_core_web_sm")


def extract_text_with_font_info(pdf):
    """
    This method is used to extract text from the pdf and create a list of dictionaries containing details about the extracted text.
    Args:
        pdf (): pdf file to extract text from
    """
    with open_resume(pdf) as doc:
        return _text_with_font_info(doc)


def _text_with_font_info(doc):
    text_info = []
    length = 0

    for page in doc:
        # Without the pictures of the page: only its text is used.
        blocks = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
        for block in blocks:
            try:
                for line in block["lines"]:
                    for span in line["spans"]:
                        length += len(span["text"])
                        if length > MOST_TEXT:
                            return text_info
                        text_info.append(
                            {
                                "text": span["text"],
                                "font_size": span["size"],
                                "capitalization": sum(
                                    1 for c in span["text"] if c.isupper()
                                )
                                / len(span["text"]),
                            }
                        )
            except:
                pass

    return text_info


def rank_text(text_info):
    """
    This method is used to rank the text

    Args:
        text_info: List of dictionary containing the details

    Returns:
        Returns a sorted list
    """
    ranked_text = sorted(
        text_info, key=lambda x: (x["font_size"], x["capitalization"]), reverse=True
    )
    return ranked_text


# --- Legacy implementation (superseded below, kept for reference) ---
# def dob_matching(dob):
#     """
#     This method is used to change the date format to YYYY-MM-DD
#
#     Args:
#         dob: Date
#
#     Returns:
#         Return date in YYYY-MM-DD
#     """
#     date_formats = [
#         "%Y-%m-%d",
#         "%Y/%m/%d",
#         "%d-%m-%Y",
#         "%d/%m/%Y",
#         "%Y.%m.%d",
#         "%d.%m.%Y",
#     ]
#
#     for fmt in date_formats:
#         try:
#             parsed_date = datetime.strptime(dob, fmt)
#             return parsed_date.strftime("%Y-%m-%d")
#         except ValueError:
#             continue
#
#     return dob


def dob_matching(dob):
    """
    This method is used to change the date format to YYYY-MM-DD

    Args:
        dob: Date

    Returns:
        Return date in YYYY-MM-DD
    """
    try:
        parsed_date = dateutil_parser.parse(dob, dayfirst=True, fuzzy=True)
        return parsed_date.strftime("%Y-%m-%d")
    except (ValueError, OverflowError):
        return dob


# --- Legacy implementation (superseded below, kept for reference) ---
# def extract_info(pdf):
#     """
#     This method creates the contact information dictionary from the provided pdf file
#     Args:
#         pdf_file: pdf file
#     """
#     extracted_info = {
#         "full_name": "",
#         "address": "",
#         "country": "",
#         "state": "",
#         "phone_number": "",
#         "dob": "",
#         "email_id": "",
#         "zip": "",
#     }
#     if not pdf:
#         return extracted_info
#
#     text_info = extract_text_with_font_info(pdf)
#     ranked_text = rank_text(text_info)
#
#     phone_pattern = re.compile(r"\b\+?\d{1,2}\s?\d{9,10}\b")
#     dob_pattern = re.compile(
#         r"\b(?:\d{1,2}|\d{4})[-/.,]\d{1,2}[-/.,](?:\d{1,2}|\d{4})\b"
#     )
#     email_pattern = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b")
#     zip_code_pattern = re.compile(r"\b\d{5,6}(?:-\d{4})?\b")
#
#     name_candidates = [
#         item["text"]
#         for item in ranked_text
#         if item["font_size"] == max(item["font_size"] for item in ranked_text)
#     ]
#
#     if name_candidates:
#         extracted_info["full_name"] = " ".join(name_candidates)
#
#     for item in ranked_text:
#         text = item["text"]
#
#         if not text:
#             continue
#
#         if not extracted_info["phone_number"]:
#             phone_match = phone_pattern.search(text)
#             if phone_match:
#                 extracted_info["phone_number"] = phone_match.group()
#
#         if not extracted_info["dob"]:
#             dob_match = dob_pattern.search(text)
#             if dob_match:
#                 extracted_info["dob"] = dob_matching(dob_match.group())
#
#         if not extracted_info["zip"]:
#             zip_match = zip_code_pattern.search(text)
#             if zip_match:
#                 extracted_info["zip"] = zip_match.group()
#
#         if not extracted_info["email_id"]:
#             email_match = email_pattern.search(text)
#             if email_match:
#                 extracted_info["email_id"] = email_match.group()
#
#         if "address" in text.lower() and not extracted_info["address"]:
#             extracted_info["address"] = text.replace("Address:", "").strip()
#
#         for item in text.split(" "):
#             if item.capitalize() in country_arr:
#                 extracted_info["country"] = item
#
#         for item in text.split(" "):
#             if item.capitalize() in states:
#                 extracted_info["state"] = item
#
#     return extracted_info


def extract_info(pdf):
    """
    This method creates the contact information dictionary from the provided pdf file
    Args:
        pdf_file: pdf file
    """
    extracted_info = {
        "full_name": "",
        "address": "",
        "country": "",
        "state": "",
        "phone_number": "",
        "dob": "",
        "email_id": "",
        "zip": "",
        "portfolio": "",
    }
    if not pdf:
        return extracted_info

    text_info = extract_text_with_font_info(pdf)
    ranked_text = rank_text(text_info)

    if not ranked_text:
        return extracted_info

    # Use text_info (natural document order), not ranked_text (font-size sorted),
    # since spaCy's NER needs coherent word order to detect entities correctly.
    full_text = "\n".join(item["text"] for item in text_info if item["text"])
    # added: line list, so a spaCy entity's char offset can be mapped back to
    # its source line for the address fallback below.
    lines = [item["text"] for item in text_info if item["text"]]

    dob_pattern = re.compile(
        r"\b(?:\d{1,2}|\d{4})[-/.,]\d{1,2}[-/.,](?:\d{1,2}|\d{4})\b"
    )
    email_pattern = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b")
    zip_code_pattern = re.compile(r"\b\d{5,6}(?:-\d{4})?\b")
    dob_keyword_pattern = re.compile(r"\b(dob|date\s+of\s+birth|born)\b", re.IGNORECASE)
    url_pattern = re.compile(
        r"\b(?:https?://\S+|www\.\S+"
        r"|(?:github|linkedin|gitlab|behance|dribbble)\.com/\S+)",
        re.IGNORECASE,
    )

    max_font_size = max(item["font_size"] for item in ranked_text)
    top_spans = [item for item in ranked_text if item["font_size"] == max_font_size]
    name_doc = _resume_nlp(" ".join(item["text"] for item in top_spans))
    person_names = [ent.text for ent in name_doc.ents if ent.label_ == "PERSON"]
    if person_names:
        extracted_info["full_name"] = " ".join(person_names)
    else:
        extracted_info["full_name"] = " ".join(item["text"] for item in top_spans)

    # added: fallback address candidate, taken from the resume line containing
    # the matched country/state entity, used only if the "Address:"-keyword
    # pass above found nothing.
    def _line_for_char_offset(offset):
        """Map a spaCy entity's char offset in full_text back to its source line."""
        pos = 0
        for line in lines:
            end = pos + len(line)
            if pos <= offset <= end:
                return line
            pos = end + 1  # account for the "\n" joiner
        return None

    gpe_address_candidate = None

    doc = _resume_nlp(full_text)
    for ent in doc.ents:
        if ent.label_ != "GPE":
            continue
        if not extracted_info["country"]:
            try:
                country_match = pycountry.countries.lookup(ent.text)
                extracted_info["country"] = getattr(
                    country_match, "common_name", country_match.name
                )
                # added: capture the containing line as an address candidate
                if not gpe_address_candidate:
                    candidate_line = _line_for_char_offset(ent.start_char)
                    if (
                        candidate_line
                        and candidate_line.strip().lower() != ent.text.lower()
                    ):
                        gpe_address_candidate = candidate_line.strip()
                continue
            except LookupError:
                pass
        if not extracted_info["state"]:
            try:
                subdivision_match = pycountry.subdivisions.lookup(ent.text)
                extracted_info["state"] = subdivision_match.name
                # added: capture the containing line as an address candidate
                if not gpe_address_candidate:
                    candidate_line = _line_for_char_offset(ent.start_char)
                    if (
                        candidate_line
                        and candidate_line.strip().lower() != ent.text.lower()
                    ):
                        gpe_address_candidate = candidate_line.strip()
            except LookupError:
                pass

    phone_matches = list(phonenumbers.PhoneNumberMatcher(full_text, None))
    if phone_matches:
        extracted_info["phone_number"] = phonenumbers.format_number(
            phone_matches[0].number, phonenumbers.PhoneNumberFormat.INTERNATIONAL
        )

    for item in ranked_text:
        text = item["text"]

        if not text:
            continue

        if not extracted_info["dob"]:
            dob_match = dob_pattern.search(text)
            if dob_match and dob_keyword_pattern.search(text):
                extracted_info["dob"] = dob_matching(dob_match.group())

        if not extracted_info["zip"]:
            zip_match = zip_code_pattern.search(text)
            if zip_match:
                extracted_info["zip"] = zip_match.group()

        if not extracted_info["email_id"]:
            email_match = email_pattern.search(text)
            if email_match:
                extracted_info["email_id"] = email_match.group()

        if "address" in text.lower() and not extracted_info["address"]:
            extracted_info["address"] = text.replace("Address:", "").strip()

        if not extracted_info["portfolio"]:
            url_match = url_pattern.search(text)
            if url_match:
                extracted_info["portfolio"] = url_match.group()

    # added: fall back to the spaCy-derived address candidate only if the
    # explicit "Address:" keyword pass above found nothing.
    if not extracted_info["address"] and gpe_address_candidate:
        extracted_info["address"] = gpe_address_candidate

    return extracted_info


def resume_completion(request):
    """
    This function is returns the data for completing the candidate creation form
    """
    if not request.user.is_authenticated:
        return redirect(f"{reverse('login')}?next={request.path}")
    return _contact_info_answer(request, request.FILES.get("resume"))


def _contact_info_answer(request, resume_file):
    """What a resume says about the person, or why it was not read."""
    if resume_file and not may_read_resume(request.user):
        message = _("Too many resumes were read. Wait a minute and try again.")
        return JsonResponse({"error": message}, status=429)
    try:
        return JsonResponse(extract_info(resume_file))
    except UploadRefused as refused:
        return JsonResponse({"error": str(refused)}, status=400)


def check_vaccancy(request):
    """
    check vaccancy of recruitment
    """
    stage_id = request.GET.get("stageId")
    stage = Stage.objects.get(id=stage_id)
    message = _("No message")
    if stage and stage.recruitment_id.is_vacancy_filled():
        message = _("Vaccancy is filled")
    return JsonResponse({"message": message})


@login_required
@permission_required("recruitment.view_recruitment")
def skills_view(request):
    """
    This function is used to view skills page in settings
    """
    skills = Skill.objects.all()
    return render(request, "settings/skills/skills_view.html", {"skills": skills})


@login_required
@hx_request_required
def create_skills(request):
    """
    This method is used to create the skills
    """
    instance_id = eval_validate(str(request.GET.get("instance_id")))
    dynamic = request.GET.get("dynamic")
    hx_vals = request.GET.get("data")
    instance = None
    if instance_id:
        instance = Skill.objects.get(id=instance_id)
    form = SkillsForm(instance=instance)
    if request.method == "POST":
        form = SkillsForm(request.POST, instance=instance)
        if form.is_valid():
            form.save()
            messages.success(request, _("Skill created successfully"))

            if request.GET.get("dynamic") == "True":

                url = reverse("recruitment-create")
                instance = Skill.objects.all().last()
                mutable_get = request.GET.copy()
                skills = mutable_get.getlist("skills")
                skills.remove("create")
                skills.append(str(instance.id))
                mutable_get["skills"] = skills[-1]
                skills.pop()
                data = mutable_get.urlencode()
                try:
                    for item in skills:
                        data += f"&skills={item}"
                except:
                    pass
                return redirect(f"{url}?{data}")

            return HttpResponse("<script>window.location.reload()</script>")

    context = {
        "form": form,
        "dynamic": dynamic,
        "hx_vals": hx_vals,
    }

    return render(request, "settings/skills/skills_form.html", context=context)


@require_POST
@login_required
@hx_request_required
@permission_required("recruitment.delete_skill")
def delete_skills(request, id=None):
    """
    This method is used to delete the skills
    """
    ids = request.GET.getlist("ids")

    skills = Skill.objects.filter(id__in=ids)
    titles = list(skills.values_list("title", flat=True))

    count_before = skills.count()
    deleted_count, d = skills.delete()

    for title in titles:
        messages.success(request, _("%(title)s is deleted.") % {"title": title})

    if count_before - deleted_count == 0:
        return HttpResponse("<script>$('#reloadMessagesButton').click()</script>")

    return HttpResponse("<script>$('.reload-record').click()</script>")


@login_required
@hx_request_required
@manager_can_enter("recruitment.add_candidate")
def view_bulk_resumes(request):
    """
    This function returns the bulk_resume.html page to the modal
    """
    rec_id = eval_validate(str(request.GET.get("rec_id")))
    if not rec_id:
        return HttpResponse()
    # Recruitment.objects is company-scoped; Resume is not (it has no
    # company_id of its own), so resolving the recruitment first is what
    # keeps another company's resumes out of this list.
    recruitment = Recruitment.objects.filter(id=rec_id).first()
    if not recruitment:
        return HttpResponse()
    if not can_manage_recruitment(request, recruitment, "recruitment.add_candidate"):
        return handle_no_permission(request)
    resumes = Resume.objects.filter(recruitment_id=recruitment)

    return render(
        request, "pipeline/bulk_resume.html", {"resumes": resumes, "rec_id": rec_id}
    )


@login_required
@manager_can_enter("recruitment.add_candidate")
def resume_application_form(request):
    """
    Application form to create a candidate from a shortlisted resume.
    """
    try:
        recruitment = Recruitment.objects.get(
            id=request.GET.get("recruitmentId"), is_published=True
        )
        resume_obj = Resume.objects.get(
            id=request.GET.get("resumeId"), recruitment_id=recruitment
        )
    except (Recruitment.DoesNotExist, Resume.DoesNotExist, ValueError, TypeError):
        messages.error(request, _("Resume not found"))
        return redirect("cbv-pipeline")
    if not can_manage_recruitment(request, recruitment, "recruitment.add_candidate"):
        return handle_no_permission(request)

    form = ApplicationForm(initial={"resume": resume_obj.file.url}, shortlisted=True)
    if request.method == "POST":
        files = request.FILES.copy()
        if "resume" not in files:
            files["resume"] = SimpleUploadedFile(
                os.path.basename(resume_obj.file.name),
                resume_obj.file.read(),
                content_type="application/pdf",
            )
        form = ApplicationForm(request.POST, files, shortlisted=True)
        if form.is_valid():
            candidate_obj = form.save(commit=False)
            if not can_manage_recruitment(
                request, candidate_obj.recruitment_id, "recruitment.add_candidate"
            ):
                return handle_no_permission(request)
            candidate_obj.source = "application"
            candidate_obj.referral_source = (
                candidate_obj.referral_source or "resume_shortlisting"
            )
            candidate_obj.stage_id = (
                candidate_obj.recruitment_id.get_or_create_applied_stage()
            )
            candidate_obj.save()
            resume_obj.is_candidate = True
            resume_obj.save(update_fields=["is_candidate"])
            CACHE.delete(f"matching_resumes_{recruitment.id}")
            messages.success(request, _("Candidate created from resume."))
            return render(
                request,
                "candidate/success.html",
                {
                    "candidate": candidate_obj,
                    "recruitment": recruitment,
                    "shortlisted": True,
                },
            )
        for name, errors in form.errors.items():
            label = "" if name == "__all__" else f"{form.fields[name].label}: "
            for error in errors:
                messages.error(request, f"{label}{error}")

    return render(
        request,
        "candidate/application_form.html",
        {"form": form, "recruitment": recruitment, "resume": resume_obj},
    )


@login_required
@hx_request_required
@manager_can_enter("recruitment.add_candidate")
def add_bulk_resumes(request):
    """
    This function is used to create bulk resume
    """
    rec_id = eval_validate(str(request.GET.get("rec_id")))
    recruitment = Recruitment.objects.filter(id=rec_id).first()
    if not recruitment:
        return HttpResponse()
    if not can_manage_recruitment(request, recruitment, "recruitment.add_candidate"):
        return handle_no_permission(request)
    if request.method == "POST":
        files = request.FILES.getlist("files")
        for file in files:
            resume = Resume(file=file, recruitment_id=recruitment)
            try:
                resume.full_clean()
            except ValidationError as error:
                messages.error(request, f"{file.name}: {' '.join(error.messages)}")
                continue
            resume.save()
        CACHE.delete(f"matching_resumes_{rec_id}")

    return redirect(f"{reverse('view-bulk-resume')}?rec_id={rec_id}")


@require_POST
@login_required
@hx_request_required
@manager_can_enter("recruitment.add_candidate")
def delete_resume_file(request):
    """
    Used to delete resume
    """
    ids = request.GET.getlist("ids")
    rec_id = request.GET.get("rec_id")
    # Scope the delete to a recruitment this user can actually reach.
    # Resume is not company-scoped, so the recruitment decides.
    recruitment = Recruitment.objects.filter(id=rec_id).first()
    if not recruitment:
        return HttpResponse(status=404)
    if not can_manage_recruitment(request, recruitment, "recruitment.add_candidate"):
        return handle_no_permission(request)
    Resume.objects.filter(id__in=ids, recruitment_id=recruitment).delete()
    CACHE.delete(f"matching_resumes_{rec_id}")

    url = reverse("view-bulk-resume")
    query_params = f"?rec_id={rec_id}"

    return redirect(f"{url}{query_params}")


# --- Legacy implementation (superseded below, kept for reference) ---
# def extract_words_from_pdf(pdf_file):
#     """
#     This method is used to extract the words from the pdf file into a list.
#     Args:
#         pdf_file: pdf file
#
#     """
#     pdf_document = fitz.open(pdf_file.path)
#
#     words = []
#
#     for page_num in range(len(pdf_document)):
#         page = pdf_document.load_page(page_num)
#         page_text = page.get_text()
#
#         page_words = re.findall(r"\b\w+\b", page_text.lower())
#
#         words.extend(page_words)
#
#     pdf_document.close()
#
#     return words


def extract_words_from_pdf(pdf_file):
    """
    This method is used to extract the raw text content from the pdf file.
    Args:
        pdf_file: pdf file

    """
    text_chunks = []
    length = 0

    with open_resume(pdf_file) as pdf_document:
        for page in pdf_document:
            text_chunks.append(page.get_text())
            length += len(text_chunks[-1])
            if length > MOST_TEXT:
                break

    return "\n".join(text_chunks)[:MOST_TEXT].lower()


def skill_match_count(text, skills, threshold=85):
    """
    This method counts how many of the given skills are present in the resume
    text, using fuzzy matching so multi-word skills and near-variant spellings
    (e.g. "Node.js" vs "NodeJS") are still counted as a match.

    Args:
        text: Full lowercased resume text
        skills: Iterable of skill title strings
        threshold: Minimum rapidfuzz partial_ratio score (0-100) to count as a match
    """
    if not text:
        return 0
    text = text.lower()
    return sum(fuzz.partial_ratio(skill.lower(), text) >= threshold for skill in skills)


@login_required
@hx_request_required
@manager_can_enter("recruitment.add_candidate")
def matching_resumes(request, rec_id):
    """
    This function returns the matching resume table after sorting the resumes according to their scores

    Args:
        rec_id: Recruitment ID

    """
    # the company-scoped recruitment first, before anything cached for it is read
    recruitment = Recruitment.objects.filter(id=rec_id).first()
    if not recruitment:
        return HttpResponse()
    if not (
        holds_permission_on(request.user, "recruitment.add_candidate", recruitment)
        or recruitment_manages(request, recruitment)
    ):
        return handle_no_permission(request)
    cache_key = f"matching_resumes_{rec_id}"
    ranked_resumes = CACHE.get(cache_key)
    if ranked_resumes is None:
        skills = recruitment.skills.values_list("title", flat=True)
        resumes = recruitment.resume.all()
        is_candidate = resumes.filter(is_candidate=True)
        is_candidate_ids = set(is_candidate.values_list("id", flat=True))

        resume_ranks = []
        for resume in resumes:
            try:
                text = extract_words_from_pdf(resume.file)
            except (UploadRefused, OSError):
                # Listed as one to look at by hand; the others are still ranked.
                text = ""
            matching_skills_count = skill_match_count(text, skills)

            file_name = re.sub(
                r"-[0-9a-f]{8}(?=\.[^.]+$)", "", os.path.basename(resume.file.name)
            )
            item = {
                "resume": resume,
                "file_name": file_name,
                "matching_skills_count": matching_skills_count,
            }
            if not len(text):
                item["image_pdf"] = True

            resume_ranks.append(item)

        candidate_resumes = [
            rank for rank in resume_ranks if rank["resume"].id in is_candidate_ids
        ]
        non_candidate_resumes = [
            rank for rank in resume_ranks if rank["resume"].id not in is_candidate_ids
        ]

        non_candidate_resumes = sorted(
            non_candidate_resumes,
            key=lambda x: x["matching_skills_count"],
            reverse=True,
        )
        candidate_resumes = sorted(
            candidate_resumes, key=lambda x: x["matching_skills_count"], reverse=True
        )

        ranked_resumes = non_candidate_resumes + candidate_resumes
        CACHE.set(cache_key, ranked_resumes, timeout=900)

    return render(
        request,
        "pipeline/matching_resumes.html",
        {
            "matched_resumes": ranked_resumes,
            "rec_id": rec_id,
        },
    )


@login_required
@manager_can_enter("recruitment.add_candidate")
def matching_resume_completion(request):
    """
    This function is returns the data for completing the candidate creation form
    """
    resume_id = request.GET.get("resume_id")
    resume_obj = get_object_or_404(Resume, id=resume_id)
    # the resume must belong to a recruitment of the caller's company that they
    # may work on (Resume itself has no company scope)
    recruitment = Recruitment.objects.filter(id=resume_obj.recruitment_id_id).first()
    if recruitment is None or not (
        holds_permission_on(request.user, "recruitment.add_candidate", recruitment)
        or recruitment_manages(request, recruitment)
    ):
        return handle_no_permission(request)
    return _contact_info_answer(request, resume_obj.file)


@login_required
@permission_required("recruitment.view_rejectreason")
def candidate_reject_reasons(request):
    """
    This method is used to view all the reject reasons
    """
    reject_reasons = RejectReason.objects.all()
    return render(
        request, "settings/reject_reasons.html", {"reject_reasons": reject_reasons}
    )


@login_required
def hired_candidate_chart(request):
    """
    function used to show hired candidates in all recruitments.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Json response labels, data, background_color, border_color.
    """
    labels = []
    data = []
    background_color = []
    border_color = []
    recruitments = visible_recruitments(
        request.user, Recruitment.objects.filter(closed=False, is_active=True)
    )
    for recruitment in recruitments:
        red = random.randint(0, 255)
        green = random.randint(0, 255)
        blue = random.randint(0, 255)
        background_color.append(f"rgba({red}, {green}, {blue}, 0.2")
        border_color.append(f"rgb({red}, {green}, {blue})")
        labels.append(f"{recruitment}")
        data.append(recruitment.candidate.filter(hired=True).count())
    return JsonResponse(
        {
            "labels": labels,
            "data": data,
            "background_color": background_color,
            "border_color": border_color,
            "message": _("No records available at the moment."),
        },
        safe=False,
    )


@login_required
@hx_request_required
@own_write_rule("the permission or a manager of the candidates")
def candidate_document_request(request):
    """
    This function is used to request documents from candidates: any of them for a
    permission holder, otherwise those of the recruitments the user manages or
    has a stage in.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns: return document_request_create_form template
    """
    permission = "recruitment.add_candidatedocumentrequest"
    candidates = manageable_candidates(
        request, permission, Candidate.objects.get_queryset()
    )
    if not request.user.has_perm(permission) and not candidates.exists():
        return handle_no_permission(request)
    candidate_id = (
        request.GET.get("candidate_id") if request.GET.get("candidate_id") else None
    )
    form = CandidateDocumentRequestForm(
        initial={"candidate_id": candidate_id}, candidates=candidates
    )
    if request.method == "POST":
        form = CandidateDocumentRequestForm(request.POST, candidates=candidates)
        if form.is_valid():
            form.save()
            messages.success(request, _("Document request created successfully"))
            return HttpResponse(
                "<script>"
                "$('.oh-modal--show').removeClass('oh-modal--show');"
                "$('#applyFilter').click();"
                "$('#reloadMessagesButton').click();"
                "</script>"
            )

    context = {
        "form": form,
    }
    return render(
        request, "documents/document_request_create_form.html", context=context
    )


@login_required
@hx_request_required
@own_write_rule("the permission or a manager of the candidate")
def document_create(request, id):
    """
    This function is used to create documents from employee individual & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee

    Returns: return document_tab template
    """
    candidate_id = Candidate.objects.filter(id=id).first()
    if not candidate_id:
        return HttpResponse()
    if not can_manage_candidate_notes(
        request, candidate_id, "recruitment.add_candidatedocument"
    ):
        return handle_no_permission(request)
    form = CandidateDocumentForm(initial={"candidate_id": candidate_id})
    form.fields["candidate_id"].queryset = Candidate.objects.filter(id=id)
    if request.method == "POST":
        form = CandidateDocumentForm(request.POST, request.FILES)
        # the candidate of the address, the one that was checked
        form.fields["candidate_id"].queryset = Candidate.objects.filter(id=id)
        if form.is_valid():
            document = form.save(commit=False)
            # A document uploaded by a user who is allowed to add documents
            # (admin / permitted employee) needs no further review.
            if holds_permission_on(
                request.user, "recruitment.add_candidatedocument", document
            ):
                document.status = "approved"
            document.save()
            messages.success(request, _("Document created successfully."))
            return HorillaRedirect(request)

    context = {
        "form": form,
        "candidate_id": candidate_id,
    }
    return render(request, "candidate/document_create_form.html", context=context)


@login_required
def update_document_title(request, id):
    """
    This function is used to create documents from employee individual & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns: return document_tab template
    """
    document = get_object_or_404(CandidateDocument, id=id)
    if not can_manage_candidate_notes(
        request, document.candidate_id, "recruitment.change_candidatedocument"
    ):
        return handle_no_permission(request)
    name = request.POST.get("title")
    if request.method == "POST":
        document.title = name
        document.save()

        return JsonResponse(
            {"success": True, "message": "Document title updated successfully"}
        )
    else:
        return JsonResponse(
            {"success": False, "message": "Invalid request"}, status=400
        )


@require_POST
@login_required
@hx_request_required
def document_delete(request, id):
    """
    Handle the deletion of a document, with permissions and error handling.

    This view function attempts to delete a document specified by its ID.
    If the user does not have the "delete_document" permission, it restricts
    deletion to documents owned by the user. It provides appropriate success
    or error messages based on the outcome. If the document is protected and
    cannot be deleted, it handles the exception and informs the user.
    """
    try:
        document = CandidateDocument.objects.filter(id=id)
        if document and not can_manage_candidate_notes(
            request,
            document.first().candidate_id,
            "recruitment.delete_candidatedocument",
        ):
            return handle_no_permission(request)
        if document:
            label = str(document.first())
            document.delete()
            messages.success(
                request,
                _("Document request %(document)s deleted successfully")
                % {"document": label},
            )
        else:
            messages.error(request, _("Document not found"))

    except ProtectedError:
        messages.error(request, _("You cannot delete this document."))

    if "HTTP_HX_TARGET" in request.META and request.META.get(
        "HTTP_HX_TARGET"
    ).startswith("document"):
        clear_messages(request)
        return HttpResponse()
    else:
        return HorillaRedirect(request)


def candidate_documents_visible_to(request):
    """CandidateDocument rows the current requester is allowed to touch.

    `candidate_login_required` only asserts that *some* candidate is logged in
    (`"candidate_id" in request.session`), so a view resolving a document by
    client-supplied id alone serves any candidate's file to any other -- the
    ids are sequential, so one self-registered account can harvest every
    applicant's resume and identity documents. Reported as
    GHSA-p745-9729-g8jw.

    Recruiters keep full access through the model permission; a candidate is
    scoped to their own session id. Mirrors the scoping employee/views.py
    already applies to document_delete.
    """
    if request.user.is_authenticated and request.user.has_perm(
        "recruitment.view_candidatedocument"
    ):
        return rows_with_permission(
            request.user,
            CandidateDocument.objects.all(),
            "recruitment.view_candidatedocument",
        )
    queryset = CandidateDocument.objects.all()

    candidate_id = request.session.get("candidate_id")
    if candidate_id is None:
        return queryset.none()
    return queryset.filter(candidate_id__id=candidate_id)


def _is_the_signed_in_candidate(request, candidate_id):
    """Whether the portal session of this browser is that of the candidate."""
    signed_in = request.session.get("candidate_id")
    return signed_in is not None and str(signed_in) == str(candidate_id)


def candidate_reachable_by(request, cand_id):
    """The Candidate the requester may act on, or None.

    `candidate_login_required` asserts only that *some* candidate session
    exists (`"candidate_id" in request.session`), never that it is the
    candidate named in the URL. A view that resolves its target from `cand_id`
    alone therefore lets any logged-in candidate act on any other candidate's
    record. Reported as GHSA-v963-hrfx-34mw.

    The portal request carries no authenticated employee, so no company scoping
    applies to it either, and the write crosses tenants: a candidate registered
    under one company can reach a candidate belonging to another. Self
    registration through `application-form/` is open, so the privilege needed
    is nil.

    Staff reach the candidates they may read (`can_view_candidate`): all of them
    with the view permission, otherwise those of the recruitments they manage or
    have a stage in. A candidate reaches only their own record.

    Companion to `candidate_documents_visible_to`, which scoped the document
    views for GHSA-p745-9729-g8jw. `candidate_add_notes` is the third view on
    the same decorator and was missed by that fix.
    """
    candidate = Candidate.find(cand_id)
    if candidate is None:
        return None

    user = request.user
    if user.is_authenticated and can_view_candidate(user, candidate):
        return candidate

    if _is_the_signed_in_candidate(request, candidate.pk):
        return candidate
    return None


@candidate_login_required
@hx_request_required
def file_upload(request, id):
    """
    This function is used to upload documents of an employee in employee individual & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id (int): The id of the document.

    Returns: return document_form template
    """
    document_item = candidate_documents_visible_to(request).filter(id=id).first()
    if not document_item:
        return HttpResponse()
    if _is_the_signed_in_candidate(request, document_item.candidate_id_id):
        declare_write_rule(request, "own rule: a document of the candidate")
    form = CandidateDocumentUploadForm(instance=document_item)
    if request.method == "POST":
        form = CandidateDocumentUploadForm(
            request.POST, request.FILES, instance=document_item
        )
        if form.is_valid():
            document = form.save(commit=False)
            # A new upload always waits for the recruiter's review.
            document.status = "requested"
            document.save()
            messages.success(request, _("Document uploaded successfully"))
            return HorillaRedirect(request)

    context = {
        "form": form,
        "document": document_item,
    }
    return render(request, "candidate/document_form.html", context=context)


@candidate_login_required
@hx_request_required
def view_file(request, id):
    """
    This function used to view the uploaded document in the modal.
    Parameters:

    request (HttpRequest): The HTTP request object.
    id (int): The id of the document.

    Returns: return view_file template
    """
    document_obj = candidate_documents_visible_to(request).filter(id=id).first()
    if not document_obj:
        return HttpResponse()
    context = {
        "document": document_obj,
    }
    if document_obj.document:
        # By its name, so it is found on every storage.
        file_extension = os.path.splitext(document_obj.document.name)[1][1:].lower()

        content_type = get_content_type(file_extension)

        try:
            with document_obj.document.open("rb") as file:
                file_content = file.read()
        except Exception:
            file_content = None

        context["file_content"] = file_content
        context["file_extension"] = file_extension
        context["content_type"] = content_type

    return render(request, "candidate/view_file.html", context)


@require_POST
@login_required
@hx_request_required
@manager_can_enter("recruitment.change_candidatedocument")
def document_approve(request, id):
    """
    This function used to view the approve uploaded document.
    Parameters:

    request (HttpRequest): The HTTP request object.
    id (int): The id of the document.

    Returns:
    """
    document_obj = get_object_or_404(CandidateDocument, id=id)
    if not can_manage_candidate(
        request, document_obj.candidate_id, "recruitment.change_candidatedocument"
    ):
        return handle_no_permission(request)
    refused = decide_candidate_document(request.user, document_obj, "approved")
    if refused:
        messages.error(request, refused)
    else:
        messages.success(request, _("Document request approved"))

    return HorillaRedirect(request)


@login_required
@hx_request_required
@manager_can_enter("recruitment.change_candidatedocument")
def document_reject(request, id):
    """
    This function used to view the reject uploaded document.
    Parameters:

    request (HttpRequest): The HTTP request object.
    id (int): The id of the document.

    Returns:
    """
    document_obj = get_object_or_404(CandidateDocument, id=id)
    if not can_manage_candidate(
        request, document_obj.candidate_id, "recruitment.change_candidatedocument"
    ):
        return handle_no_permission(request)
    form = CandidateDocumentRejectForm()
    if document_obj.document:
        if request.method == "POST":
            form = CandidateDocumentRejectForm(request.POST, instance=document_obj)
            if form.is_valid():
                refused = decide_candidate_document(
                    request.user,
                    document_obj,
                    "rejected",
                    form.cleaned_data["reject_reason"],
                )
                messages.error(request, refused or _("Document request rejected"))

                return HorillaRedirect(request)
    else:
        messages.error(request, _("No document uploaded"))
        return HorillaRedirect(request)

    return render(
        request,
        "candidate/reject_form.html",
        {"form": form, "document_obj": document_obj},
    )


@candidate_login_required
def candidate_add_notes(request, cand_id):
    """
    This method renders template component to add candidate remark
    """

    # Same message whether the candidate does not exist or is not the caller's:
    # a distinct "not yours" would confirm which sequential ids are real.
    candidate = candidate_reachable_by(request, cand_id)
    if not candidate:
        return HorillaRedirect(
            request, message=_("No Candidate found matching the query.")
        )

    if _is_the_signed_in_candidate(request, candidate.pk) or (
        request.user.is_authenticated and can_manage_candidate_notes(request, candidate)
    ):
        declare_write_rule(request, "own rule: the candidate, or a manager")

    updated_by = request.user.employee_get if request.user.is_authenticated else None
    label = (
        request.user.employee_get.get_full_name()
        if request.user.is_authenticated
        else candidate.name
    )

    form = StageNoteForm(initial={"candidate_id": cand_id})
    if request.method == "POST":
        form = StageNoteForm(
            request.POST,
            request.FILES,
        )
        if form.is_valid():
            note, attachment_ids = form.save(commit=False)
            note.candidate_id = candidate
            note.stage_id = candidate.stage_id
            note.updated_by = updated_by
            note.candidate_can_view = True
            note.save()
            note.stage_files.set(attachment_ids)
            messages.success(request, _("Note added successfully.."))
            with contextlib.suppress(Exception):
                managers = candidate.recruitment_id.recruitment_managers.all()
                stage_managers = candidate.stage_id.stage_managers.all()

                all_managers = managers | stage_managers
                users = [
                    employee.employee_user_id for employee in all_managers.distinct()
                ]

                notify.send(
                    candidate,
                    label=label,
                    recipient=users,
                    verb=gettext_noop(
                        "%(label)s has added a note on the candidate %(candidate)s"
                    ),
                    verb_params={"label": str(label), "candidate": str(candidate)},
                    icon="people-circle",
                    redirect=reverse(
                        "candidate-view-individual", kwargs={"cand_id": cand_id}
                    ),
                )

    return render(
        request,
        "candidate/candidate_self_tracking.html",
        {**_candidate_tracking_context(candidate), "note_form": form},
    )


@login_required
@hx_request_required
def employee_profile_interview_tab(request):
    employee = request.user.employee_get

    interviews = employee.interviewschedule_set.annotate(
        is_today=Case(
            When(interview_date=date.today(), then=0),
            default=1,
            output_field=IntegerField(),
        )
    ).order_by("is_today", "-interview_date", "interview_time")

    return render(request, "tabs/scheduled_interview.html", {"interviews": interviews})


@require_POST
@login_required
@hx_request_required
@permission_required("recruitment.delete_rejectedcandidate")
def delete_candidate_rejection(request, rej_id):
    """
    This method is used to delete candidate rejection
    """
    try:
        instance = RejectedCandidate.objects.filter(id=rej_id).first()
        if instance:
            candidate = instance.candidate_id
            instance.delete()
            # Deleting the reason record alone leaves the candidate sitting in
            # the rejected stage with canceled=True -- nothing cascades from
            # RejectedCandidate to Candidate. Move them back to the
            # recruitment's Applied stage so this is a real "un-reject", not
            # just deleting the stored reason text.
            candidate.move_to_applied_stage()
            candidate.save()
            messages.success(request, _("Candidate rejection deleted successfully"))
        else:
            messages.error(request, _("Candidate rejection not found"))
    except Exception as e:
        messages.error(request, _("Error occurred while deleting candidate rejection"))
    return HorillaRedirect(request)
