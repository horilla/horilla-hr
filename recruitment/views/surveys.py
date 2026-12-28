"""
surveys.py

This module is used to write views related to the survey features
"""

import json
import os
from datetime import datetime
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.db.models import ProtectedError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from base.methods import closest_numbers
from horilla.company_scope import (
    holds_everywhere,
    holds_permission_on,
    rows_or_own,
    work_in_company_of,
)
from horilla.decorators import (
    hx_request_required,
    is_recruitment_manager,
    login_required,
    permission_required,
)
from horilla.http import HorillaRedirect
from horilla.methods import handle_no_permission
from horilla.write_rules import own_write_rule
from recruitment.filters import SurveyFilter
from recruitment.forms import (
    AddQuestionForm,
    ApplicationForm,
    QuestionForm,
    SurveyForm,
    SurveyPreviewForm,
    TemplateForm,
)
from recruitment.methods import (
    can_view_recruitment,
    visible_survey_questions,
    visible_survey_templates,
)
from recruitment.models import (
    Candidate,
    JobPosition,
    Recruitment,
    RecruitmentSurvey,
    RecruitmentSurveyAnswer,
    Stage,
    SurveyTemplate,
)
from recruitment.pipeline_grouper import group_by_queryset
from recruitment.views.paginator_qry import paginator_qry

# candidate_survey() writes uploads under MEDIA_ROOT with the extension the
# uploader chose, on a public, unauthenticated endpoint. MEDIA_ROOT sits
# under the app's own working directory (a namespace package with no
# __init__.py), so a saved .py file is importable by anything that later
# does a dotted-path import against it -- reject server-executable
# extensions outright rather than trust what gets done with the file later.
DISALLOWED_ATTACHMENT_EXTENSIONS = {
    ".py",
    ".pyc",
    ".pyo",
    ".pyw",
    ".php",
    ".php3",
    ".php4",
    ".php5",
    ".phtml",
    ".cgi",
    ".pl",
    ".sh",
    ".bash",
    ".exe",
    ".dll",
    ".so",
    ".jsp",
    ".jspx",
    ".asp",
    ".aspx",
}


@login_required
@is_recruitment_manager(perm="recruitment.add_recruitmentsurvey")
def survey_form(request):
    """
    This method is used to render survey wform
    """
    recruitment_id = request.GET.get("recId")
    recruitment = Recruitment.find(recruitment_id)
    if not recruitment_id or not recruitment:
        message = (
            _("Missing Recruitment ID")
            if not recruitment_id
            else _("No Recruitment found matching the query.")
        )
        return HorillaRedirect(request, message=message)
    if not (
        holds_permission_on(
            request.user, "recruitment.view_recruitmentsurvey", recruitment
        )
        or can_view_recruitment(request.user, recruitment)
    ):
        return handle_no_permission(request)

    form = SurveyForm(recruitment=recruitment).form
    return render(request, "survey/form.html", {"form": form})


@login_required
@is_recruitment_manager(perm="recruitment.add_recruitmentsurvey")
def survey_preview(request, pk=None):
    """
    Used to render survey form to the candidate
    """
    title = request.GET.get("title")
    template = SurveyTemplate.objects.filter(title=title).first()
    if not title or not template:
        message = (
            _("Missing Survey Template Title")
            if not title
            else _("No Survey Template found matching the query.")
        )
        return HorillaRedirect(request, message=message)
    if not visible_survey_templates(request.user).filter(pk=template.pk).exists():
        return handle_no_permission(request)

    form = SurveyPreviewForm(template=template, request=request).form
    preview_template = "survey/survey_preview.html"
    if request.META.get("HTTP_HX_REQUEST") == "true":
        preview_template = "survey/survey_preview_container.html"
    return render(
        request,
        preview_template,
        {"form": form, "template": template},
    )


@login_required
@permission_required(perm="recruitment.change_recruitmentsurvey")
def question_order_update(request):
    if request.method == "POST":
        # Extract data from the request
        question_id = request.POST.get("question_id")
        try:
            new_position = int(request.POST.get("new_position"))
        except (TypeError, ValueError):
            return JsonResponse({"error": "Invalid new position"}, status=400)
        qs = RecruitmentSurvey.objects.filter(id=question_id).first()
        if qs is None:
            return JsonResponse({"error": "Question not found"}, status=400)

        if qs.sequence > new_position:
            new_position = new_position
        if qs.sequence <= new_position:
            new_position = new_position - 1

        old_qs = RecruitmentSurvey.objects.filter(sequence=new_position)
        for i in old_qs:

            i.sequence = new_position + 1
            i.save()
        qs.sequence = int(new_position)
        qs.save()
        return JsonResponse(
            {"success": True, "message": "Question order updated successfully"}
        )

    return JsonResponse({"error": "Invalid request method"}, status=405)


def candidate_survey(request):
    """
    Used to render survey form to the candidate
    """
    MAX_FILE_SIZE = 5 * 1024 * 1024  # 5 MB in bytes
    if not request.session.get("candidate"):
        return HorillaRedirect(
            request, message=_("No candidate found matching the query.")
        )
    candidate_json = request.session["candidate"]
    candidate_dict = json.loads(candidate_json)
    rec_id = candidate_dict[0]["fields"]["recruitment_id"]
    job_id = candidate_dict[0]["fields"]["job_position_id"]
    job = JobPosition.objects.get(id=job_id)
    # Public/unauthenticated flow (candidate just applied) -- Recruitment.objects
    # is company-scoped to whatever company is "selected" in this browser's
    # session, which for a public visitor has nothing to do with the
    # recruitment's own company and would raise DoesNotExist for a valid
    # recruitment. Use the unscoped manager, same as open_recruitments/
    # recruitment_details/application_form.
    recruitment = Recruitment.default.get(id=rec_id)
    stage_id = candidate_dict[0]["fields"]["stage_id"]
    created_by = candidate_dict[0]["fields"].get("created_by")
    modified_by = candidate_dict[0]["fields"].get("modified_by")
    candidate_dict[0]["fields"]["recruitment_id"] = recruitment
    candidate_dict[0]["fields"]["job_position_id"] = job
    candidate_dict[0]["fields"]["stage_id"] = Stage.objects.get(id=stage_id)
    UserModel = get_user_model()
    if created_by:
        candidate_dict[0]["fields"]["created_by"] = UserModel(id=created_by)
    if modified_by:
        candidate_dict[0]["fields"]["modified_by"] = UserModel(id=modified_by)
    candidate = Candidate(**candidate_dict[0]["fields"])
    form = SurveyForm(recruitment=recruitment).form
    if request.method == "POST":
        if not Candidate.objects.filter(
            email=candidate.email, recruitment_id=candidate.recruitment_id
        ).exists():
            candidate.save()
        else:
            candidate = Candidate.objects.filter(
                email=candidate.email, recruitment_id=candidate.recruitment_id
            ).first()
        answer = (
            RecruitmentSurveyAnswer()
            if candidate.recruitmentsurveyanswer_set.first() is None
            else candidate.recruitmentsurveyanswer_set.first()
        )
        answer.candidate_id = candidate

        # Process the POST data to properly handle multiple values
        answer_data = {}
        for key, value in request.POST.items():
            if key.startswith("multiple_choices_"):
                parts = key.split("_", 2)
                question_text = parts[2]
                selected_choices = request.POST.getlist(key)
                answer_data[question_text] = selected_choices
            elif key.startswith("date_"):
                parts = key.split("_", 1)
                question_text = parts[1]
                selected_choices = request.POST.getlist(key)
                if selected_choices and selected_choices[0] != "":
                    formatted_dates = [
                        datetime.strptime(date, "%Y-%m-%d").strftime("%d-%m-%Y")
                        for date in selected_choices
                    ]
                    answer_data[question_text] = formatted_dates
            else:
                answer_data[key] = [value]
        for key, value in request.FILES.items():
            attachment = request.FILES[key]
            if attachment.size > MAX_FILE_SIZE:
                messages.error(
                    request, _("File size exceeds the limit. Maximum size is 5 MB")
                )
                return render(
                    request,
                    "survey/candidate_survey_form.html",
                    {"form": form, "candidate": candidate},
                )
            if (
                os.path.splitext(attachment.name)[1].lower()
                in DISALLOWED_ATTACHMENT_EXTENSIONS
            ):
                messages.error(request, _("That file type isn't allowed."))
                return render(
                    request,
                    "survey/candidate_survey_form.html",
                    {"form": form, "candidate": candidate},
                )
            original_name = os.path.basename(attachment.name)
            safe_name = f"{uuid4().hex}_{original_name}"
            attachment_path = default_storage.save(
                f"recruitment_attachment/{safe_name}", attachment
            )
            answer.attachment = attachment_path
            answer_data[key] = [attachment_path]
        answer.answer_json = json.dumps(answer_data)
        answer.save()
        messages.success(request, _("Your answers are submitted."))
        return render(
            request,
            "candidate/success.html",
            {"candidate": candidate, "recruitment": recruitment},
        )
    return render(
        request,
        "survey/candidate_survey_form.html",
        {"form": form, "candidate": candidate},
    )


@login_required
@is_recruitment_manager(perm="recruitment.view_recruitmentsurvey")
def view_question_template(request):
    """
    This method is used to view the question template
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
    # See the matching fix/comment in recruitment/views/search.py's
    # filter_survey() - group_by_queryset() already paginates correctly, but
    # the unused (0-question) templates it can't see get appended afterward
    # and the combined list gets paginated a second time on the same
    # "template_page" param, so page 2+ silently lost has_previous. Fetch
    # every templates-with-questions group here (unpaginated) and paginate
    # the merged list exactly once below instead.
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

    survey_templates = SurveyTemplate.objects.all()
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
    filter_obj = SurveyFilter()
    requests_ids = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                questions, request.GET.get("page")
            ).object_list
        ]
    )
    return render(
        request,
        "survey/view_question_templates.html",
        {
            "questions": paginator_qry(questions, request.GET.get("page")),
            "templates": templates,
            "survey_templates": survey_templates,
            "f": filter_obj,
            "requests_ids": requests_ids,
        },
    )


@login_required
@hx_request_required
@permission_required(perm="recruitment.change_recruitmentsurvey")
def update_question_template(request, survey_id):
    """
    This view method is used to update question template
    """
    instance = RecruitmentSurvey.objects.get(id=survey_id)
    form = QuestionForm(
        instance=instance,
    )
    if request.method == "POST":
        form = QuestionForm(request.POST, instance=instance)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.save()
            messages.success(request, _("New survey question updated."))
            return HorillaRedirect(request)
    return render(request, "survey/template_update_form.html", {"form": form})


@login_required
@hx_request_required
@permission_required(perm="recruitment.add_recruitmentsurvey")
def create_question_template(request):
    """
    This view method is used to create question template
    """
    form = QuestionForm()
    if request.method == "POST":
        form = QuestionForm(request.POST)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.save()
            messages.success(request, _("New survey question created."))
            return HorillaRedirect(request)
    return render(request, "survey/template_form.html", {"form": form})


@login_required
@hx_request_required
@is_recruitment_manager(perm="recruitment.view_recruitmentsurvey")
def survey_template_tab(request):
    """
    Root of the Template tab: loads its own navbar, then its own list
    container.
    """
    return render(request, "survey/template_tab_root.html", {})


@login_required
@hx_request_required
@is_recruitment_manager(perm="recruitment.view_recruitmentsurvey")
def survey_template_tab_list(request):
    """
    Template accordion content for the Template tab, and the hx-get target
    for that tab's own navbar (recruitment.cbv.recruitment_survey.SurveyTemplateNavView)
    search box and pagination.
    """
    survey_templates = visible_survey_templates(request.user)
    search = request.GET.get("search", "").strip()
    if search:
        survey_templates = survey_templates.filter(title__icontains=search)
    questions = SurveyFilter(request.GET, visible_survey_questions(request.user)).qs

    previous_data = request.GET.urlencode()
    templates = group_by_queryset(
        questions.filter(template_id__isnull=False).distinct(),
        "template_id__title",
        page=1,
        page_name="template_page",
        records_per_page=1000000,
    )
    all_template_object_list = list(templates)

    all_templates = survey_templates.values_list("title", flat=True)
    used_templates = questions.values_list("template_id__title", flat=True)
    unused_templates = list(set(all_templates) - set(used_templates))
    for template_name in unused_templates:
        all_template_object_list.append(
            {"grouper": template_name, "list": [], "dynamic_name": ""}
        )

    templates = paginator_qry(
        all_template_object_list, request.GET.get("template_page")
    )
    requests_ids = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                questions, request.GET.get("page")
            ).object_list
        ]
    )
    return render(
        request,
        "survey/template_accordion.html",
        {
            "templates": templates,
            "pd": previous_data,
            "requests_ids": requests_ids,
        },
    )


@login_required
@hx_request_required
@is_recruitment_manager(perm="recruitment.view_recruitmentsurvey")
def survey_question_tab(request):
    """
    Root of the Questions tab: loads its own navbar, then its own list
    container.
    """
    return render(request, "survey/question_tab_root.html", {})


@login_required
@hx_request_required
@is_recruitment_manager(perm="recruitment.view_recruitmentsurvey")
def survey_question_tab_list(request):
    """
    Question grid content for the Questions tab, and the hx-get target for
    that tab's own navbar (recruitment.cbv.recruitment_survey.SurveyQuestionNavView)
    search box and pagination.
    """
    questions = SurveyFilter(request.GET, visible_survey_questions(request.user)).qs

    previous_data = request.GET.urlencode()
    requests_ids = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                questions, request.GET.get("page")
            ).object_list
        ]
    )
    return render(
        request,
        "survey/question_card.html",
        {
            "questions": paginator_qry(questions, request.GET.get("page")),
            "pd": previous_data,
            "requests_ids": requests_ids,
        },
    )


@require_POST
@login_required
@permission_required(perm="recruitment.delete_recruitmentsurvey")
def delete_survey_question(request, survey_id):
    """
    This method is used to delete the survey instance
    """
    try:
        RecruitmentSurvey.objects.get(id=survey_id).delete()
        messages.success(request, _("Question was deleted successfully"))
    except RecruitmentSurvey.DoesNotExist:
        messages.error(request, _("Question not found."))
    except ProtectedError:
        messages.error(request, _("You cannot delete this question"))
    if request.META.get("HTTP_HX_REQUEST") == "true":
        # Reached from two different places sharing this one delete route -
        # a question row nested inside the Templates accordion, and a
        # question card on the Questions tab - each targeting its own list
        # container. Redirect back to whichever list actually asked, so
        # only that container is refreshed.
        hx_target = request.META.get("HTTP_HX_TARGET")
        if hx_target == "survey-templates-container":
            return redirect(reverse("list-survey-templates"))
        # Restored previous implementation's containers (view_question_templates.html)
        if hx_target == "view-container":
            return redirect(reverse("survey-template-tab-list"))
        if hx_target == "questionViewContainer":
            return redirect(reverse("survey-question-tab-list"))
        return redirect(reverse("list-survey-questions"))
    return redirect("recruitment-survey-question-template-view")


# The application form is open to everybody: only so many forms per address and
# time window are read, so it cannot be used to send or test addresses in bulk.
APPLICATION_WINDOW = 15 * 60
APPLICATION_ADDRESS_LIMIT = 100


def _too_many_applications(request):
    """Count this form for the sender's address; true once over the limit."""
    from horilla.client_ip import client_ip

    key = f"job-application:address:{client_ip(request) or 'unknown'}"
    if cache.add(key, 1, APPLICATION_WINDOW):
        return False
    try:
        return cache.incr(key) > APPLICATION_ADDRESS_LIMIT
    except ValueError:
        cache.set(key, 1, APPLICATION_WINDOW)
        return False


@own_write_rule("public application form")
def application_form(request):
    """
    This method renders candidate form to create candidate
    """
    recruitment = None
    recruitment_id = request.GET.get("recruitmentId")

    if request.method == "GET" and not recruitment_id:
        messages.error(request, _("Recruitment ID is missing"))
        return redirect("open-recruitments")

    try:
        # The same rule as the public listing: open, published and active.
        recruitment = Recruitment.default.filter(
            id=recruitment_id, closed=False, is_published=True, is_active=True
        ).first()
        if not recruitment:
            messages.error(request, _("Recruitment not found"))
            return redirect("open-recruitments")
    except (ValueError, OverflowError):
        messages.error(request, _("Invalid Recruitment ID"))
        return redirect("open-recruitments")

    if request.method == "POST":
        if _too_many_applications(request):
            messages.error(
                request, _("Too many attempts. Please try again in a few minutes.")
            )
            return render(
                request,
                "candidate/application_form.html",
                {
                    "form": ApplicationForm(initial=request.POST.dict()),
                    "recruitment": recruitment,
                },
                status=429,
            )
        form = ApplicationForm(request.POST, request.FILES)
        if form.is_valid():
            candidate_obj = form.save(commit=False)
            candidate_obj.source = "application"
            recruitment_obj = candidate_obj.recruitment_id
            candidate_obj.stage_id = recruitment_obj.get_or_create_applied_stage()
            messages.success(request, _("Application saved."))
            candidate_obj.save()
            has_template_survey = RecruitmentSurvey.objects.filter(
                template_id__in=recruitment.survey_templates.all()
            ).exists()
            if has_template_survey:
                request.session["candidate"] = serializers.serialize(
                    "json", [candidate_obj]
                )
                return redirect(candidate_survey)

            return render(
                request,
                "candidate/success.html",
                {"candidate": candidate_obj, "recruitment": recruitment_obj},
            )
        for field_name, field_errors in form.errors.items():
            if field_name == "__all__":
                for error in field_errors:
                    messages.error(request, error)
            else:
                field_label = form.fields[field_name].label
                for error in field_errors:
                    messages.error(
                        request,
                        _("%(field_label)s: %(error)s")
                        % {"field_label": field_label, "error": error},
                    )
    else:
        form = ApplicationForm()

    return render(
        request,
        "candidate/application_form.html",
        {"form": form, "recruitment": recruitment},
    )


@login_required
@hx_request_required
@is_recruitment_manager(perm="recruitment.view_recruitmentsurvey")
def single_survey(request, survey_id):
    """
    This view method is used to single view of question template
    """
    question = RecruitmentSurvey.objects.get(id=survey_id)
    requests_ids_json = request.GET.get("instances_ids")
    context = {"question": question}
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, survey_id)
        context["previous"] = previous_id
        context["next"] = next_id
        context["requests_ids"] = requests_ids_json
    return render(request, "survey/view_single_template.html", context)


@login_required
@hx_request_required
@own_write_rule("the add or the change permission of survey templates")
def create_template(request):
    """
    Create question template views
    """
    # Check if the user has any of the two permissions
    if not (
        request.user.has_perm("recruitment.add_surveytemplate")
        or request.user.has_perm("recruitment.change_surveytemplate")
    ):
        messages.info(request, _("You don't have permission."))
        return HorillaRedirect(request)

    title = request.GET.get("title")
    instance = None
    if title:
        instance = SurveyTemplate.objects.filter(title=title).first()
        work_in_company_of(request.user, instance)
    form = TemplateForm(instance=instance)
    if request.method == "POST":
        form = TemplateForm(request.POST, instance=instance)
        if form.is_valid():
            form.save()
            messages.success(request, _("Template saved"))
            return HorillaRedirect(request)
    return render(request, "survey/main_form.html", {"form": form})


@require_POST
@login_required
@permission_required("recruitment.delete_surveytemplate")
def delete_template(request):
    """
    This method is used to delete the survey template group
    """
    title = request.GET.get("title")
    SurveyTemplate.objects.filter(title=str(title)).delete()
    if title == "None":
        messages.info(request, _("This template group cannot be deleted"))
    else:
        messages.success(request, _("Template group deleted"))

    if request.META.get("HTTP_HX_REQUEST") == "true":
        return HttpResponse(
            "<script>$('.navFilterForm .filterButton').click();</script>"
        )
    return HorillaRedirect(request)


@require_POST
@login_required
@permission_required("recruitment.delete_surveytemplate")
def delete_survey_template(request, pk):
    """
    This method is used to delete a single survey template by its pk, used
    by the Survey Templates page's Templates accordion.
    """
    template = SurveyTemplate.objects.filter(pk=pk).first()
    if template is None:
        messages.error(request, _("Template not found."))
    elif template.is_general_template:
        messages.info(request, _("This template group cannot be deleted"))
    else:
        template.delete()
        messages.success(request, _("Template group deleted"))

    if request.META.get("HTTP_HX_REQUEST") == "true":
        return HttpResponse(
            "<script>$('.navFilterForm .filterButton').click();</script>"
        )
    return HorillaRedirect(request)


@login_required
@hx_request_required
@permission_required("recruitment.change_surveytemplate")
def question_add(request):
    """
    This method is used to add survey question to the templates
    """
    template = None
    title = request.GET.get("title")
    if title:
        template = SurveyTemplate.objects.filter(title=title).first()

    form = AddQuestionForm(initial={"template_ids": template})
    if request.method == "POST":
        form = AddQuestionForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, _("Question added"))
            if request.META.get("HTTP_HX_REQUEST") == "true":
                return HttpResponse(
                    "<script>"
                    "$('#genericModal').removeClass('oh-modal--show');"
                    "$('#reloadMessagesButton').click();"
                    "$('.reload-record').click();"
                    "</script>"
                )
            return HorillaRedirect(request)
    return render(request, "survey/add_form.html", {"form": form})
