"""The survey page (constructor, audience, results), its actions, loading the
standard questionnaires, the dashboard."""

import csv
import json
import random
from collections import Counter, defaultdict
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_POST

from base.backends import ConfiguredEmailBackend
from base.email_redaction import mark_personal_link
from base.methods import export_access_granted
from horilla.base_address import mail_base_address
from horilla.decorators import login_required, permission_required
from horilla.export_safety import safe_cell
from horilla.http.response import HorillaRedirect
from horilla_views.generic.cbv.views import HorillaFormView
from notifications.signals import notify
from surveys import answers as answer_rules
from surveys.access import can_manage, can_view, can_view_results
from surveys.library import load_standard
from surveys.models import (
    Survey,
    SurveyAnswer,
    SurveyInvitation,
    SurveyQuestion,
    SurveyResponse,
)


def _survey_for(request, pk, check):
    survey = get_object_or_404(Survey, pk=pk)
    if not check(request.user, survey):
        messages.error(request, _("You do not have permission for this."))
        return survey, HorillaRedirect(request)
    return survey, None


# --- the survey page -------------------------------------------------------


@login_required
def survey_detail(request, pk):
    survey, denied = _survey_for(request, pk, can_view)
    if denied:
        return denied
    return render(
        request,
        "surveys/detail.html",
        {
            "survey": survey,
            "can_manage": can_manage(request.user, survey),
            "can_results": can_view_results(request.user, survey),
            "can_save_to_library": request.user.has_perm("surveys.add_questionnaire"),
        },
    )


@login_required
def questions_tab(request, pk):
    survey, denied = _survey_for(request, pk, can_view)
    if denied:
        return denied
    return render(
        request,
        "surveys/tabs/questions.html",
        {"survey": survey, "can_manage": can_manage(request.user, survey)},
    )


@login_required
@require_POST
def reorder_questions(request, pk):
    survey, denied = _survey_for(request, pk, can_manage)
    if denied:
        return JsonResponse({"status": "forbidden"}, status=403)
    try:
        order = [int(x) for x in json.loads(request.POST.get("order", "[]"))]
    except (ValueError, TypeError):
        return JsonResponse({"status": "error"}, status=400)
    with transaction.atomic():
        for index, question_pk in enumerate(order, start=1):
            survey.questions.filter(pk=question_pk).update(sequence=index)
    return JsonResponse({"status": "success"})


@login_required
@require_POST
def delete_question(request, pk):
    question = get_object_or_404(SurveyQuestion, pk=pk)
    if not can_manage(request.user, question.survey):
        messages.error(request, _("You do not have permission for this."))
    elif question.survey.status != Survey.STATUS_DRAFT and question.answers.exists():
        messages.error(
            request, _("This question already has answers; close the survey instead.")
        )
    else:
        question.delete()
        messages.success(request, _("Question deleted."))
    return HorillaRedirect(request)


@login_required
def audience_tab(request, pk):
    survey, denied = _survey_for(request, pk, can_view)
    if denied:
        return denied
    invited = survey.invitations.count()
    return render(
        request,
        "surveys/tabs/audience.html",
        {
            "survey": survey,
            "can_manage": can_manage(request.user, survey),
            "audience_count": survey.audience_employees().count(),
            "invited": invited,
            "pending": survey.invitations.exclude(
                status=SurveyInvitation.STATUS_SUBMITTED
            ).count(),
        },
    )


# --- actions ---------------------------------------------------------------


def _answer_url(request, invitation):
    path = reverse("survey-answer", args=[invitation.token])
    return mail_base_address(request).url + path


def _send_invitations(request, survey, invitations, *, reminder=False):
    """A Horilla notification and an e-mail with the personal link, per invitation."""
    sender = request.user.employee_get
    backend = ConfiguredEmailBackend()
    mail_ok = bool(backend.configuration)
    sent = 0
    now = timezone.now()
    for invitation in invitations:
        url = _answer_url(request, invitation)
        user = invitation.employee.employee_user_id
        if user:
            notify.send(
                sender,
                recipient=user,
                verb=(
                    gettext_noop(
                        "Reminder: survey '%(title)s' is waiting for your answers"
                    )
                    if reminder
                    else gettext_noop("You are invited to the survey '%(title)s'")
                ),
                verb_params={"title": survey.title},
                icon="clipboard",
                redirect=url,
            )
        if mail_ok and invitation.employee.get_mail():
            context = {
                "survey": survey,
                "employee": invitation.employee,
                "url": url,
                "reminder": reminder,
            }
            message = EmailMultiAlternatives(
                subject=render_to_string(
                    "surveys/mail/invitation_subject.txt", context
                ).strip(),
                body=render_to_string("surveys/mail/invitation.txt", context),
                from_email=backend.dynamic_from_email_with_display_name,
                to=[invitation.employee.get_mail()],
                connection=backend,
            )
            message.attach_alternative(
                render_to_string("surveys/mail/invitation.html", context), "text/html"
            )
            try:
                mark_personal_link(message).send()
            except Exception:  # the notification is still delivered
                pass
        field = "reminded_at" if reminder else "sent_at"
        SurveyInvitation._base_manager.filter(pk=invitation.pk).update(**{field: now})
        sent += 1
    return sent, mail_ok


@login_required
@require_POST
def open_survey(request, pk):
    survey, denied = _survey_for(request, pk, can_manage)
    if denied:
        return denied
    if not survey.questions.exists():
        messages.error(
            request, _("Add at least one question before opening the survey.")
        )
        return HorillaRedirect(request)
    with transaction.atomic():
        if survey.status != Survey.STATUS_OPEN:
            survey.status = Survey.STATUS_OPEN
            survey.save()
        new = survey.invite()
    sent, mail_ok = _send_invitations(request, survey, new)
    messages.success(
        request, _("Survey opened: %(n)s invitation(s) sent.") % {"n": sent}
    )
    if sent and not mail_ok:
        messages.warning(
            request,
            _("No mail server is set up - employees were notified in Horilla only."),
        )
    return HorillaRedirect(request)


@login_required
@require_POST
def close_survey(request, pk):
    survey, denied = _survey_for(request, pk, can_manage)
    if denied:
        return denied
    Survey.objects.filter(pk=pk).update(status=Survey.STATUS_CLOSED)
    messages.success(request, _("Survey closed."))
    return HorillaRedirect(request)


@login_required
@require_POST
def remind(request, pk):
    survey, denied = _survey_for(request, pk, can_manage)
    if denied:
        return denied
    if not survey.is_accepting():
        messages.error(request, _("The survey is not open."))
        return HorillaRedirect(request)
    pending = survey.invitations.exclude(
        status=SurveyInvitation.STATUS_SUBMITTED
    ).select_related("employee")
    sent, _mail = _send_invitations(request, survey, pending, reminder=True)
    messages.success(request, _("Reminder sent to %(n)s employee(s).") % {"n": sent})
    return HorillaRedirect(request)


# --- results ---------------------------------------------------------------


def _answers_still_needed(survey):
    """
    How many answers an anonymous survey needs before its results are shown; 0 when
    they can be shown. With one or two answers the list of who has answered would
    tell who wrote what.
    """
    minimum = settings.HORILLA_SURVEY_MIN_ANONYMOUS_ANSWERS
    if not survey.is_anonymous:
        return 0
    given = SurveyResponse.objects.filter(survey=survey, is_draft=False).count()
    return minimum if given < minimum else 0


def _results(survey, department=None):
    """Per question: counts for charted types, averages for scales, texts otherwise."""
    responses = SurveyResponse.objects.filter(survey=survey, is_draft=False)
    if _answers_still_needed(survey):
        return responses.count(), []
    if department and not survey.is_anonymous:
        responses = responses.filter(
            invitation__employee__employee_work_info__department_id=department
        )
    answers = SurveyAnswer.objects.filter(response__in=responses).select_related(
        "question"
    )
    by_question = defaultdict(list)
    for answer in answers:
        if answer.value not in (None, "", []):
            by_question[answer.question_id].append(answer.value)

    results = []
    for question in survey.questions.all():
        values = by_question.get(question.pk, [])
        if survey.is_anonymous:
            # Not in the order the answers came in.
            random.shuffle(values)
        item = {"question": question, "answered": len(values)}
        if question.type in question.CHOICE_TYPES or question.type in (
            question.TYPE_LIKERT,
            question.TYPE_YES_NO,
            question.TYPE_RATING,
            question.TYPE_NPS,
        ):
            counts = Counter()
            for value in values:
                for v in value if isinstance(value, list) else [value]:
                    counts[str(v)] += 1
            labels = [(v, str(label)) for v, label in question.choices()]
            item["labels"] = [label for _v, label in labels]
            item["series"] = [counts.get(v, 0) for v, _label in labels]
            if (
                question.type
                in (question.TYPE_RATING, question.TYPE_LIKERT, question.TYPE_NPS)
                and values
            ):
                item["average"] = round(sum(int(v) for v in values) / len(values), 2)
            if question.type == question.TYPE_NPS and values:
                item["nps"] = _nps(question, [int(v) for v in values])
        elif question.type == question.TYPE_NUMBER:
            numbers = [float(v) for v in values]
            if numbers:
                item.update(
                    average=round(sum(numbers) / len(numbers), 2),
                    minimum=min(numbers),
                    maximum=max(numbers),
                )
            item["texts"] = [str(v) for v in values]
        else:
            item["texts"] = [str(v) for v in values]
        results.append(item)
    return responses.count(), results


def _nps(question, scores):
    """Net Promoter Score of the answers: % of promoters minus % of detractors."""
    promoters = sum(score >= question.NPS_PROMOTER_FROM for score in scores)
    detractors = sum(score <= question.NPS_DETRACTOR_TILL for score in scores)
    return {
        "score": round(100 * (promoters - detractors) / len(scores)),
        "promoters": promoters,
        "passives": len(scores) - promoters - detractors,
        "detractors": detractors,
    }


@login_required
def results_tab(request, pk):
    survey, denied = _survey_for(request, pk, can_view_results)
    if denied:
        return denied
    department = request.GET.get("department") or None
    total, results = _results(survey, department)
    from base.models import Department

    return render(
        request,
        "surveys/tabs/results.html",
        {
            "survey": survey,
            "total": total,
            "results": results,
            "answers_needed": _answers_still_needed(survey),
            "departments": Department.objects.all() if not survey.is_anonymous else [],
            "department": department,
            "can_export": export_access_granted(request, Survey),
            "chart_data": json.dumps(
                [
                    {
                        "id": r["question"].pk,
                        "labels": r.get("labels"),
                        "series": r.get("series"),
                        "type": r["question"].type,
                    }
                    for r in results
                    if "series" in r
                ]
            ),
        },
    )


@login_required
def export_results(request, pk):
    survey, denied = _survey_for(request, pk, can_view_results)
    if denied:
        return denied
    if not export_access_granted(request, Survey):
        return HorillaRedirect(
            request, message=_("You don't have access to export this data")
        )
    needed = _answers_still_needed(survey)
    if needed:
        return HorillaRedirect(
            request,
            message=_(
                "The results of an anonymous survey are shown from %(n)s answers on."
            )
            % {"n": needed},
        )
    questions = list(survey.questions.all())
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="survey-{survey.pk}.csv"'
    response.write("﻿")
    writer = csv.writer(response)
    anonymous = survey.is_anonymous
    # An anonymous export carries no row number and no time of day, and its rows
    # come in random order: any of them would line the answers up with the
    # Audience list again.
    header = [_("Submitted on")] if anonymous else ["#", _("Submitted at")]
    if not anonymous:
        header += [_("Employee"), _("Department")]
    # Answers are free text typed by respondents: guard every cell so none
    # runs as a formula when the file is opened.
    writer.writerow(
        [safe_cell(cell) for cell in header + [q.question for q in questions]]
    )
    rows = SurveyResponse.objects.filter(survey=survey, is_draft=False).select_related(
        "invitation__employee__employee_work_info__department_id"
    )
    rows = rows.order_by("?") if anonymous else rows.order_by("submitted_at")
    for index, row in enumerate(rows, start=1):
        values = row.answers_by_question()
        moment = (
            timezone.localtime(row.submitted_at).strftime(
                "%Y-%m-%d" if anonymous else "%Y-%m-%d %H:%M"
            )
            if row.submitted_at
            else ""
        )
        line = [moment] if anonymous else [index, moment]
        if not anonymous:
            employee = row.invitation.employee if row.invitation else None
            line += [
                employee.get_full_name() if employee else "",
                str(employee.get_department() or "") if employee else "",
            ]
        writer.writerow(
            [
                safe_cell(cell)
                for cell in line
                + [answer_rules.label(q, values.get(q.pk)) for q in questions]
            ]
        )
    return response


# --- library ---------------------------------------------------------------


@login_required
@require_POST
@permission_required("surveys.add_questionnaire")
def load_standard_questionnaires(request):
    added = load_standard()
    if added:
        messages.success(
            request, _("%(n)s standard questionnaire(s) added.") % {"n": len(added)}
        )
    else:
        messages.info(request, _("The standard questionnaires are already there."))
    if request.headers.get("HX-Request"):
        # the Actions menu of the library: show the messages; the cards and the
        # list reload themselves (their .reload-record button)
        return HorillaFormView.HttpResponse()
    return HorillaRedirect(request)


# --- dashboard -------------------------------------------------------------


@login_required
@permission_required("surveys.view_survey")
def dashboard(request):
    open_url = reverse("surveys-view") + "?status=open&filter_applied=on"
    # "Answered" is counted across INVITATIONS (one per employee per
    # survey), not a field on Survey itself, so there's no literal
    # "answered" filter on the survey list -- has_answers (SurveyFilter)
    # surfaces the surveys that contributed to that count instead, the
    # closest real drill-down target.
    answered_url = reverse("surveys-view") + "?has_answers=true&filter_applied=on"
    # Response rate has no destination at all, not even that -- it's a
    # single derived percentage, not a count of anything filterable -- so
    # it's rendered separately below as a static card showing the formula
    # as a tooltip instead, same treatment recruitment's dashboard gives
    # Conversion/Acceptance Rate.
    tiles = [
        ("kOpen", _("Open surveys"), "clipboard-outline", "indigo", open_url),
        ("kInvited", _("Invited (open surveys)"), "people-outline", "blue", open_url),
        ("kAnswered", _("Answered"), "checkmark-done-outline", "green", answered_url),
    ]
    return render(request, "surveys/dashboard.html", {"tiles": tiles})


@login_required
@permission_required("surveys.view_survey")
def dashboard_data(request):
    surveys = Survey.objects.all()
    open_surveys = surveys.filter(status=Survey.STATUS_OPEN)
    invitations = SurveyInvitation.objects.filter(survey__in=open_surveys)
    # All-time, across every survey regardless of status -- paired together
    # so "Response rate" always matches the "Answered" tile it's shown next
    # to (both all-time), rather than silently mixing an all-time count
    # with an open-surveys-only one.
    all_time_invited = SurveyInvitation.objects.count()
    all_time_answered = SurveyInvitation.objects.filter(
        status=SurveyInvitation.STATUS_SUBMITTED
    ).count()
    since = timezone.now() - timezone.timedelta(days=30)
    per_day = (
        SurveyResponse.objects.filter(is_draft=False, submitted_at__gte=since)
        .annotate(day=TruncDate("submitted_at"))
        .values("day")
        .annotate(n=Count("id"))
        .order_by("day")
    )
    per_department = (
        SurveyInvitation.objects.filter(survey__in=open_surveys)
        .values("employee__employee_work_info__department_id__department")
        .annotate(
            total=Count("id"),
            done=Count("id", filter=Q(status=SurveyInvitation.STATUS_SUBMITTED)),
        )
        .order_by("-total")
    )
    counts = {r["day"]: r["n"] for r in per_day}
    recent = [
        {
            "id": s.pk,
            "title": s.title,
            "status": s.get_status_display(),
            "status_code": s.status,
            "answered": s.answered_count(),
            "invited": s.invited_count(),
            "rate": s.response_rate(),
            "url": s.get_detail_url(),
        }
        for s in surveys.order_by("-created_at")[:8]
    ]
    total_inv = invitations.count()
    return JsonResponse(
        {
            "kpi": {
                "open": open_surveys.count(),
                "invited": total_inv,
                "answered": all_time_answered,
                "invited_all": all_time_invited,
                "rate": (
                    round(100 * all_time_answered / all_time_invited)
                    if all_time_invited
                    else 0
                ),
                "total": surveys.count(),
            },
            "per_day": [
                {"day": day.isoformat(), "n": counts.get(day, 0)}
                for day in (since.date() + timedelta(days=i) for i in range(31))
            ],
            "per_department": [
                {
                    "department": r[
                        "employee__employee_work_info__department_id__department"
                    ]
                    or _("No department"),
                    "total": r["total"],
                    "done": r["done"],
                }
                for r in per_department
            ],
            "recent": recent,
        }
    )
