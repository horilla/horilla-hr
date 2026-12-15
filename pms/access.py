"""Record-level read rules for PMS records (API detail routes and web views).

The list routes narrow their queryset, but the ``<pk>`` routes loaded any
record by id. ``visible_object`` applies the rule below: a holder of the
model's view permission (or a superuser) sees every record the company scope
allows; anyone else sees only the records they take part in.
"""

from django.db.models import Q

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


EMPLOYEE_PAYLOAD_KEYS = ("employee_id_write", "employee_id", "employee_id_ids")


def payload_employees_in_scope(request):
    """False when the body names an employee outside the caller's companies.

    A holder of a PMS permission may point a record at an employee, but only at
    one of the companies the caller works in (a superuser at any).
    """
    from base.auth_backends import company_scoped_active, get_allowed_company_ids
    from employee.models import Employee

    user = request.user
    if user.is_superuser:
        return True
    data = getattr(request, "data", None)
    if not hasattr(data, "get"):
        return True
    ids = []
    for key in EMPLOYEE_PAYLOAD_KEYS:
        values = data.getlist(key) if hasattr(data, "getlist") else [data.get(key)]
        for value in values:
            ids += value if isinstance(value, (list, tuple)) else [value]
    ids = [str(i) for i in ids if i not in (None, "")]
    if not ids:
        return True
    if company_scoped_active():
        allowed = set(get_allowed_company_ids(user))
    else:
        own = getattr(getattr(user, "employee_get", None), "get_company", lambda: None)()
        allowed = {own.pk} if own else set()
    if not allowed:
        return True
    for pk in ids:
        if not pk.isdigit():
            continue  # the serializer rejects it
        target = Employee._base_manager.filter(pk=pk).first()
        if target is not None:
            company = target.get_company()
            if company is not None and company.pk not in allowed:
                return False
    return True
