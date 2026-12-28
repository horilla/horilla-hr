"""
search.py

This module is used to register search/filter views methods
"""

import json
from urllib.parse import parse_qs

from django.core.paginator import Paginator
from django.shortcuts import render

from base.methods import get_key_instances, sortby
from horilla.company_scope import holds_everywhere, rows_or_own
from horilla.decorators import (
    hx_request_required,
    is_recruitment_manager,
    login_required,
    permission_required,
)
from horilla.group_by import group_by_queryset
from horilla.group_by import group_by_queryset as general_group_by
from horilla_auth.models import HorillaUser
from recruitment.filters import (
    CandidateFilter,
    RecruitmentFilter,
    StageFilter,
    SurveyFilter,
    SurveyTemplateFilter,
)
from recruitment.models import (
    Candidate,
    Recruitment,
    RecruitmentSurvey,
    Stage,
    SurveyTemplate,
)
from recruitment.views.paginator_qry import paginator_qry


@login_required
@hx_request_required
@permission_required(perm="recruitment.view_recruitment")
def recruitment_search(request):
    """
    This method is used to search recruitment
    """
    if not request.GET:
        request.GET.copy().update({"is_active": "on"})
    queryset = Recruitment.objects.all()
    if not request.GET.get("is_active"):
        queryset = Recruitment.objects.filter(is_active=True)
    filter_obj = RecruitmentFilter(request.GET, queryset)
    previous_data = request.GET.urlencode()
    recruitment_obj = sortby(request, filter_obj.qs, "orderby")
    data_dict = parse_qs(previous_data)
    get_key_instances(Recruitment, data_dict)

    return render(
        request,
        "recruitment/recruitment_component.html",
        {
            "data": paginator_qry(recruitment_obj, request.GET.get("page")),
            "pd": previous_data,
            "filter_dict": data_dict,
        },
    )


@login_required
@hx_request_required
@permission_required(perm="recruitment.view_stage")
def stage_search(request):
    """
    This method is used to search stage
    """
    queryset = Stage.objects.filter(recruitment_id__is_active=True)
    stages = StageFilter(request.GET, queryset).qs
    previous_data = request.GET.urlencode()
    stages = sortby(request, stages, "orderby")
    data_dict = parse_qs(previous_data)
    get_key_instances(Stage, data_dict)
    recruitments = group_by_queryset(
        stages, "recruitment_id", request.GET.get("rpage"), "rpage"
    )

    return render(
        request,
        "stage/stage_group.html",
        {
            "data": paginator_qry(stages, request.GET.get("page")),
            "recruitments": recruitments,
            "pd": previous_data,
            "filter_dict": data_dict,
        },
    )


@login_required
@hx_request_required
@permission_required(perm="recruitment.view_candidate")
def candidate_search(request):
    """
    This method is used to search candidate model and return matching objects
    """
    previous_data = request.GET.urlencode()
    search = request.GET.get("search")
    if search is None:
        search = ""
    candidates = Candidate.objects.filter(name__icontains=search)
    candidates = CandidateFilter(request.GET, queryset=candidates).qs
    data_dict = []
    if not request.GET.get("dashboard"):
        data_dict = parse_qs(previous_data)
        get_key_instances(Candidate, data_dict)

    template = "candidate/candidate_card.html"
    if request.GET.get("view") == "list":
        template = "candidate/candidate_list.html"
    candidates = sortby(request, candidates, "orderby")

    field = request.GET.get("field")
    if field != "" and field is not None:
        candidates = general_group_by(
            candidates, field, request.GET.get("page"), "page"
        )
        template = "candidate/group_by.html"
    else:
        # Store the Candidates in the session
        request.session["filtered_candidates"] = [
            candidate.id for candidate in candidates
        ]

    candidates = paginator_qry(candidates, request.GET.get("page"))

    mails = list(Candidate.objects.values_list("email", flat=True))
    # Query the HorillaUser model to check if any email is present
    existing_emails = list(
        HorillaUser.objects.filter(username__in=mails).values_list("email", flat=True)
    )

    return render(
        request,
        template,
        {
            "data": candidates,
            "pd": previous_data,
            "filter_dict": data_dict,
            "field": field,
            "emp_list": existing_emails,
        },
    )


@login_required
@hx_request_required
@permission_required(perm="recruitment.view_candidate")
def candidate_filter_view(request):
    """
    This method is used for filter,pagination and search candidate.
    """
    candidates = Candidate.objects.filter(is_active=True)
    template = "candidate/candidate_card.html"
    if request.GET.get("view") == "list":
        template = "candidate/candidate_list.html"

    previous_data = request.GET.urlencode()
    filter_obj = CandidateFilter(request.GET, queryset=candidates)
    paginator = Paginator(filter_obj.qs, 24)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    return render(
        request,
        template,
        {"data": page_obj, "pd": previous_data},
    )


@login_required
@hx_request_required
@is_recruitment_manager(perm="recruitment.view_recruitmentsurvey")
def filter_survey(request):
    """
    This method is used to filter/search the recruitment surveys
    """

    recs = Recruitment.objects.all()
    ids = []
    for i in recs:
        for manager in i.recruitment_managers.all():
            if request.user.employee_get == manager:
                ids.append(i.id)
    if holds_everywhere(request.user, "recruitment.view_recruitmentsurvey"):
        questions = RecruitmentSurvey.objects.all()
    else:
        questions = RecruitmentSurvey.objects.filter(
            template_id__recruitment__in=ids
        ).distinct()
        questions = rows_or_own(
            request.user,
            RecruitmentSurvey.objects.all(),
            questions,
            "recruitment.view_recruitmentsurvey",
        )

    previous_data = request.GET.urlencode()
    filter_obj = SurveyFilter(request.GET, questions)
    questions = filter_obj.qs
    # group_by_queryset() already returns a correctly paginated Page (with
    # working has_next/has_previous) - templates-with-questions only, though,
    # since unused (0-question) templates aren't rows in `questions` to group
    # in the first place. Unused templates still need to show up in the same
    # accordion, so fetch every templates-with-questions group here (no
    # pagination at this step - a large records_per_page makes group_by_queryset
    # compute the full set instead of slicing it), append the unused ones, then
    # paginate the combined list exactly once below. Paginating here *and* via
    # paginator_qry() below on the merged list double-applied "template_page",
    # so page 2 sliced a different (and often empty/short) already-sliced
    # subset instead of the real page 2 - has_previous silently came out
    # False there, which is why the pagination controls vanished after
    # clicking "next".
    templates = group_by_queryset(
        questions.filter(template_id__isnull=False).distinct(),
        "template_id__title",
        page=1,
        page_name="template_page",
        records_per_page=1000000,
    )
    all_template_object_list = []
    for template in templates:
        all_template_object_list.append(template)

    survey_templates = SurveyTemplateFilter(request.GET).qs

    all_templates = survey_templates.values_list("title", flat=True)
    used_templates = questions.values_list("template_id__title", flat=True)

    unused_templates = list(set(all_templates) - set(used_templates))
    unused_groups = []
    for template_name in unused_templates:
        unused_groups.append(
            {
                "grouper": template_name,
                "list": [],
                "dynamic_name": "",
            }
        )
    all_template_object_list = all_template_object_list + unused_groups
    templates = paginator_qry(
        all_template_object_list, request.GET.get("template_page")
    )
    survey_templates = paginator_qry(
        survey_templates, request.GET.get("survey_template_page")
    )
    requests_ids = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                questions, request.GET.get("page")
            ).object_list
        ]
    )
    data_dict = parse_qs(previous_data)
    get_key_instances(RecruitmentSurvey, data_dict)
    return render(
        request,
        "survey/survey_card.html",
        {
            "questions": paginator_qry(questions, request.GET.get("page")),
            "templates": templates,
            "survey_templates": survey_templates,
            "pd": previous_data,
            "filter_dict": data_dict,
            "requests_ids": requests_ids,
        },
    )
