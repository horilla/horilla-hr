"""The page an employee answers on - reached by the personal link, no login.

/surveys/s/<token>/ shows the questionnaire with whatever was saved before;
every change is autosaved (POST ?autosave=1 from htmx), "Submit" validates
everything and closes the response. An anonymous survey forgets which
invitation the response came from at that moment, in the same transaction,
together with who was signed in and the time of day.

The link decides everything here: whoever opens it may be signed in with another
company selected, so the rows are read and written through the managers without a
company filter, always those of the survey or the response of this invitation.

Unknown tokens are rate-limited per client address so the token space cannot
be probed: TOKEN_PROBE_LIMIT misses within TOKEN_PROBE_WINDOW seconds answer
429 for the rest of the window.
"""

import hmac

from django.core.cache import cache
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods

import horilla.client_ip as client_address
from surveys import answers as answer_rules
from surveys.models import (
    Survey,
    SurveyAnswer,
    SurveyInvitation,
    SurveyQuestion,
    SurveyResponse,
)

TOKEN_PROBE_LIMIT = 30
TOKEN_PROBE_WINDOW = 600


def find_invitation(request, token):
    """The invitation for `token`, or None after counting a miss against the client."""
    key = f"surveys:probe:{client_address.client_ip(request)}"
    if cache.get(key, 0) >= TOKEN_PROBE_LIMIT:
        return None, True
    # Constant-time compare on the candidate row, so a near-miss costs the same
    candidate = (
        SurveyInvitation._base_manager.filter(token=token)
        .select_related("survey", "employee")
        .first()
    )
    if candidate is not None and hmac.compare_digest(candidate.token, token):
        return candidate, False
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, TOKEN_PROBE_WINDOW)
    return None, False


class ResponseNotClosed(RuntimeError):
    """The answers could not be closed; nothing of the submission is kept."""


def _questions_of(survey):
    return list(SurveyQuestion._base_manager.filter(survey=survey))


def _response_of(invitation):
    return SurveyResponse._base_manager.filter(invitation=invitation).first()


def _saved_answers(response):
    if response is None:
        return {}
    return dict(
        SurveyAnswer._base_manager.filter(response=response).values_list(
            "question_id", "value"
        )
    )


def _close_response(response, invitation, survey, now):
    """Mark the response as submitted; the number of rows changed."""
    # An anonymous answer keeps only the day it came in and nobody's name, and its
    # invitation no time at all: a time on both would let the two be matched up again.
    if survey.is_anonymous:
        day = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
        values = {
            "submitted_at": day,
            "started_at": day,
            "created_at": day,
            "created_by": None,
            "modified_by": None,
            "invitation": None,
        }
    else:
        values = {"submitted_at": now, "invitation": invitation}
    return SurveyResponse._base_manager.filter(pk=response.pk, survey=survey).update(
        is_draft=False, **values
    )


def _without_trace(draft):
    """
    The answers of a draft in rows of their own, and the draft gone: its number was
    connected with a name for as long as it was a draft.
    """
    fresh = SurveyResponse._base_manager.create(survey_id=draft.survey_id)
    answers = SurveyAnswer._base_manager.filter(response=draft)
    SurveyAnswer._base_manager.bulk_create(
        SurveyAnswer(response=fresh, question_id=question, value=value)
        for question, value in answers.values_list("question_id", "value")
    )
    SurveyResponse._base_manager.filter(pk=draft.pk).delete()
    return fresh


def _submit(response, invitation, survey):
    now = timezone.now()
    if survey.is_anonymous:
        response = _without_trace(response)
    if _close_response(response, invitation, survey, now) != 1:
        raise ResponseNotClosed(f"survey {survey.pk}: the response was not closed")
    SurveyInvitation._base_manager.filter(pk=invitation.pk).update(
        status=SurveyInvitation.STATUS_SUBMITTED,
        submitted_at=None if survey.is_anonymous else now,
    )
    survey.release_waiting_answers()


@require_http_methods(["GET", "POST"])
def answer(request, token):
    invitation, throttled = find_invitation(request, token)
    if throttled:
        return HttpResponse(_("Too many attempts. Try again later."), status=429)
    if invitation is None:
        return render(request, "surveys/public/not_found.html", status=404)

    survey = invitation.survey
    autosave = request.GET.get("autosave") == "1"

    already = {"survey": survey, "already": True}
    if invitation.submitted():
        return render(request, "surveys/public/done.html", already)
    if not survey.is_accepting():
        return render(request, "surveys/public/closed.html", {"survey": survey})

    if request.method == "POST":
        with transaction.atomic():
            # One answer at a time: a save that arrives beside the submission
            # must not start a new draft that carries the name again.
            invitation = SurveyInvitation._base_manager.select_for_update().get(
                pk=invitation.pk
            )
            if invitation.submitted():
                return render(request, "surveys/public/done.html", already)
            response = _response_of(invitation)
            if response is None or not autosave:
                # The first answer fixes the questions, and a submission may
                # release a group of answers: one after the other per survey.
                survey = Survey._base_manager.select_for_update().get(pk=survey.pk)
            questions = _questions_of(survey)
            values, errors = answer_rules.collect(
                questions, request.POST, strict=not autosave
            )
            if response is None:
                response = SurveyResponse._base_manager.create(
                    survey=survey, invitation=invitation
                )
                SurveyInvitation._base_manager.filter(pk=invitation.pk).update(
                    status=SurveyInvitation.STATUS_STARTED
                )
            for question, value in values.items():
                SurveyAnswer._base_manager.update_or_create(
                    response=response, question=question, defaults={"value": value}
                )
            if autosave:
                return JsonResponse(
                    {"saved": True, "at": timezone.localtime().strftime("%H:%M")}
                )
            if not errors:
                _submit(response, invitation, survey)
                return render(request, "surveys/public/done.html", {"survey": survey})
        saved = {q.pk: v for q, v in values.items()}
    else:
        errors = {}
        questions = _questions_of(survey)
        saved = _saved_answers(_response_of(invitation))

    return render(
        request,
        "surveys/public/answer.html",
        {
            "survey": survey,
            "invitation": invitation,
            "questions": [
                {
                    "q": question,
                    "name": answer_rules.field_name(question),
                    "value": saved.get(question.pk),
                    "error": errors.get(question),
                    "choices": question.choices(),
                }
                for question in questions
            ],
            "answered": sum(
                1 for q in questions if saved.get(q.pk) not in (None, "", [])
            ),
            "errors": errors,
        },
    )
