"""Record-level read rules for PMS records (API detail routes and web views).

The list routes narrow their queryset, but the ``<pk>`` routes loaded any
record by id. ``visible_object`` applies the rule below: a holder of the
model's view permission (or a superuser) sees every record the company scope
allows; anyone else sees only the records they take part in.
"""

import contextlib
import contextvars

from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from pms.models import (
    AnonymousFeedback,
    Answer,
    Comment,
    EmployeeBonusPoint,
    EmployeeKeyResult,
    EmployeeObjective,
    Feedback,
    KeyResultFeedback,
    Meetings,
    MeetingsAnswer,
    Objective,
)

REPORTS_TO = "employee_work_info__reporting_manager_id"


def _employee_objective_q(employee, prefix=""):
    """The owner, the owner's reporting manager and the objective's managers."""
    return (
        Q(**{f"{prefix}employee_id": employee})
        | Q(**{f"{prefix}employee_id__{REPORTS_TO}": employee})
        | Q(**{f"{prefix}objective_id__managers": employee})
    )


def _feedback_answer_q(employee):
    """The answer's author, the review's manager and the reviewee's manager."""
    return (
        Q(employee_id=employee)
        | Q(feedback_id__manager_id=employee)
        | Q(**{f"feedback_id__employee_id__{REPORTS_TO}": employee})
    )


# model -> (view permission, participant filter for the caller)
RULES = {
    Objective: (
        "pms.view_objective",
        lambda e, user: Q(managers=e)
        | Q(assignees=e)
        | Q(**{f"assignees__{REPORTS_TO}": e}),
    ),
    EmployeeObjective: (
        "pms.view_employeeobjective",
        lambda e, user: _employee_objective_q(e),
    ),
    EmployeeKeyResult: (
        "pms.view_employeekeyresult",
        lambda e, user: _employee_objective_q(e, "employee_objective_id__"),
    ),
    Comment: (
        "pms.view_comment",
        lambda e, user: Q(employee_id=e)
        | _employee_objective_q(e, "employee_objective_id__"),
    ),
    Feedback: (
        "pms.view_feedback",
        lambda e, user: Q(employee_id=e)
        | Q(manager_id=e)
        | Q(colleague_id=e)
        | Q(subordinate_id=e)
        | Q(others_id=e)
        | Q(**{f"employee_id__{REPORTS_TO}": e}),
    ),
    Answer: ("pms.view_answer", lambda e, user: _feedback_answer_q(e)),
    KeyResultFeedback: (
        "pms.view_keyresultfeedback",
        lambda e, user: _feedback_answer_q(e),
    ),
    Meetings: (
        "pms.view_meetings",
        lambda e, user: Q(employee_id=e) | Q(manager=e) | Q(answer_employees=e),
    ),
    MeetingsAnswer: (
        "pms.view_meetingsanswer",
        lambda e, user: Q(employee_id=e) | Q(meeting_id__manager=e),
    ),
    EmployeeBonusPoint: (
        "pms.view_employeebonuspoint",
        lambda e, user: Q(employee_id=e) | Q(**{f"employee_id__{REPORTS_TO}": e}),
    ),
    # the web app shows an anonymous feedback only to its author and to HR
    AnonymousFeedback: (
        "pms.view_anonymousfeedback",
        lambda e, user: Q(anonymous_feedback_id=str(user.pk)),
    ),
}


def can_view(user, obj):
    """May ``user`` read ``obj`` through a PMS API detail route?"""
    rule = RULES.get(type(obj))
    if rule is None:  # templates and settings: company scope only
        return True
    perm, participant_q = rule
    if user.is_superuser or user.has_perm(perm):
        return True
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return False
    return (
        type(obj)
        .objects.filter(pk=obj.pk)
        .filter(participant_q(employee, user))
        .exists()
    )


def visible_queryset(user, model, queryset=None):
    """``queryset`` (default: every ``model`` row of the company) narrowed to the
    records ``user`` may read, by the same rule ``can_view`` applies to one."""
    queryset = model.objects.all() if queryset is None else queryset
    rule = RULES.get(model)
    if rule is None:
        return queryset
    perm, participant_q = rule
    if user.is_superuser or user.has_perm(perm):
        return queryset
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return queryset.none()
    return queryset.filter(participant_q(employee, user)).distinct()


def visible_object(user, model, pk):
    """The record, or None when it does not exist or the user may not read it.

    Callers answer 404 either way, so an id the user may not read is not
    confirmed to exist.
    """
    obj = model.objects.filter(pk=pk).first()
    if obj is None or not can_view(user, obj):
        return None
    return obj


def feedback_participants(feedback):
    """Everyone asked to answer a feedback (the people the answer form allows)."""
    people = [feedback.employee_id, feedback.manager_id]
    people += list(feedback.colleague_id.all())
    people += list(feedback.subordinate_id.all())
    people += list(feedback.others_id.all())
    return [person for person in people if person is not None]


def can_comment_on_objective(user, employee_objective):
    """The owner, the owner's reporting manager, the objective's managers, or a
    holder of the add permission (the people who see the activity feed)."""
    if user.is_superuser or user.has_perm("pms.add_comment"):
        return True
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return False
    return (
        EmployeeObjective.objects.filter(pk=employee_objective.pk)
        .filter(_employee_objective_q(employee))
        .exists()
    )


def can_archive_employee_objective(user, employee_objective):
    """A holder of the change permission, the owner's reporting manager or a
    manager of the objective."""
    if user.is_superuser or user.has_perm("pms.change_employeeobjective"):
        return True
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return False
    return (
        EmployeeObjective.objects.filter(pk=employee_objective.pk)
        .filter(
            Q(**{f"employee_id__{REPORTS_TO}": employee})
            | Q(objective_id__managers=employee)
        )
        .exists()
    )


def can_archive_feedback(user, feedback):
    """A holder of the change permission, the feedback's manager or the
    reviewee's reporting manager."""
    if user.is_superuser or user.has_perm("pms.change_feedback"):
        return True
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return False
    return (
        Feedback.objects.filter(pk=feedback.pk)
        .filter(Q(manager_id=employee) | Q(**{f"employee_id__{REPORTS_TO}": employee}))
        .exists()
    )


def can_delete_employee_objective(user, employee_objective):
    """The rule of the single delete view: a holder of the delete permission, a
    manager of the objective or the owner."""
    if user.is_superuser or user.has_perm("pms.delete_employeeobjective"):
        return True
    employee = getattr(user, "employee_get", None)
    return bool(
        employee
        and (
            employee_objective.employee_id_id == employee.pk
            or employee_objective.objective_id.managers.filter(pk=employee.pk).exists()
        )
    )


def can_delete_feedback(user, feedback):
    """A holder of the delete permission, the feedback's manager or the
    reviewee's reporting manager."""
    if user.is_superuser or user.has_perm("pms.delete_feedback"):
        return True
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return False
    return (
        Feedback.objects.filter(pk=feedback.pk)
        .filter(Q(manager_id=employee) | Q(**{f"employee_id__{REPORTS_TO}": employee}))
        .exists()
    )


def can_archive_anonymous_feedback(user, feedback):
    """Its author, or a holder of the change permission."""
    return bool(
        user.is_superuser
        or user.has_perm("pms.change_anonymousfeedback")
        or str(user.pk) == str(feedback.anonymous_feedback_id)
    )


def _is_meeting_manager(user, meeting):
    employee = getattr(user, "employee_get", None)
    return bool(employee and meeting.manager.filter(pk=employee.pk).exists())


def can_change_meeting(user, meeting):
    """The rule the edit button uses: the change permission or a manager of
    the meeting."""
    return bool(
        user.is_superuser
        or user.has_perm("pms.change_meetings")
        or _is_meeting_manager(user, meeting)
    )


def can_respond_to_meeting(user, meeting):
    """The rule the minutes button uses: the add permission, a manager of the
    meeting or one of its answerable employees."""
    employee = getattr(user, "employee_get", None)
    return bool(
        user.is_superuser
        or user.has_perm("pms.add_meetings")
        or _is_meeting_manager(user, meeting)
        or (employee and meeting.answer_employees.filter(pk=employee.pk).exists())
    )


def can_read_meeting_answers(user, meeting, employee):
    """The answers ``employee`` gave to a meeting: that employee, a manager of
    the meeting or a holder of the view permission."""
    if user.is_superuser or user.has_perm("pms.view_meetings"):
        return True
    if _is_meeting_manager(user, meeting):
        return True
    own = getattr(user, "employee_get", None)
    return bool(own and own == employee and can_respond_to_meeting(user, meeting))


def can_share_feedback(user, feedback):
    """The rule the request-feedback button uses: the reviewee or a holder of
    the change permission."""
    employee = getattr(user, "employee_get", None)
    return bool(
        user.is_superuser
        or user.has_perm("pms.change_feedback")
        or (employee is not None and feedback.employee_id_id == employee.pk)
    )


def can_update_key_result_progress(user, employee_objective):
    """The rule the progress controls use: a holder of the change permission,
    the owner, the owner's reporting manager or a manager of the objective."""
    if user.is_superuser or user.has_perm("pms.change_employeekeyresult"):
        return True
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return False
    return (
        EmployeeObjective.objects.filter(pk=employee_objective.pk)
        .filter(_employee_objective_q(employee))
        .exists()
    )


def can_edit_employee_key_result(user, key_result_or_objective):
    """
    Editing a key result of an employee: the objective or key result change
    permissions, or a manager of the objective.
    """
    if (
        user.has_perm("pms.change_objective")
        or user.has_perm("pms.change_employeeobjective")
        or user.has_perm("pms.change_employeekeyresult")
    ):
        return True
    employee_objective = getattr(
        key_result_or_objective, "employee_objective_id", key_result_or_objective
    )
    if not employee_objective:
        return False
    employee = getattr(user, "employee_get", None)
    return bool(
        employee
        and employee_objective.objective_id.managers.filter(pk=employee.pk).exists()
    )


def can_archive_objective(user, objective):
    """A holder of the change permission or a manager of the objective."""
    if (
        user.is_superuser
        or user.has_perm("pms.change_objective")
        or user.has_perm("pms.change_employeeobjective")
    ):
        return True
    employee = getattr(user, "employee_get", None)
    return bool(employee and objective.managers.filter(pk=employee.pk).exists())


_write_user = contextvars.ContextVar("pms_write_user", default=None)


@contextlib.contextmanager
def scope_writes(request):
    """While open, the PMS API serializers refuse related Employee/Company
    records outside the caller's companies (a superuser may use any)."""
    token = _write_user.set(request.user)
    try:
        yield
    finally:
        _write_user.reset(token)


def _allowed_company_ids(user):
    from base.auth_backends import company_scoped_active, get_allowed_company_ids

    if company_scoped_active():
        return set(get_allowed_company_ids(user))
    own = getattr(getattr(user, "employee_get", None), "get_company", lambda: None)()
    return {own.pk} if own else set()


def _companies_of(value):
    """The companies a resolved related record belongs to, or ``None`` when it
    has no company of its own (a global record, or a type with no company).

    An Employee or Company is its own scope. A record owned by an employee
    (objective, comment, feedback, bonus point) takes that employee's company.
    Other records use their ``company_id``, a single company or a set of them.
    """
    from base.models import Company
    from employee.models import Employee

    if isinstance(value, Employee):
        company = value.get_company()
        return [company] if company is not None else None
    if isinstance(value, Company):
        return [value]
    owner = getattr(value, "employee_id", None)
    if isinstance(owner, Employee):
        company = owner.get_company()
        return [company] if company is not None else None
    company = getattr(value, "company_id", None)
    if isinstance(company, Company):
        return [company]
    if hasattr(company, "all"):  # many-to-many company set
        companies = list(company.all())
        return companies or None
    return None


def refuse_out_of_scope(attrs):
    """Raise PermissionDenied when validated data names a related record that
    belongs to a company outside the caller's companies.

    This runs on the records the serializer actually resolved, whatever the
    field is called and however the id was written, so no list of payload keys
    and no separate parsing of the raw body is involved. A caller with no
    company of their own may only name records that belong to no company.
    A record that sits in several companies passes when any one is the caller's.
    """
    from django.db.models import Model
    from rest_framework.exceptions import PermissionDenied

    user = _write_user.get()
    if user is None or user.is_superuser:
        return
    allowed = _allowed_company_ids(user)

    def flatten(value):
        if isinstance(value, (list, tuple, set)):
            for item in value:
                yield from flatten(item)
        else:
            yield value

    from employee.models import Employee

    for value in flatten(list(attrs.values())):
        if not isinstance(value, Model):
            continue
        companies = _companies_of(value)
        if companies and not any(company.pk in allowed for company in companies):
            raise PermissionDenied(
                _("You do not have permission to perform this action.")
            )
        # An employee with no company shows in every company's lists, so a
        # caller who has a company may not re-point a record at one.
        if isinstance(value, Employee) and not companies and allowed:
            raise PermissionDenied(
                _("You do not have permission to perform this action.")
            )
