"""Record-level rules for the onboarding views.

The ``all_manager_can_enter`` decorators only ask "does this person manage
anything in onboarding?". These helpers answer the per-record question: may
this caller act on this recruitment, stage, task or candidate? A holder of the
named permission may; so may the people who manage the record.
"""

from django.db.models import Q

from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own
from recruitment.models import Candidate, Recruitment


def _employee(user):
    return getattr(user, "employee_get", None)


def manages_recruitment(user, recruitment, perm=None):
    """A permission holder or one of the recruitment's managers."""
    if recruitment is None:
        return False
    if perm and holds_permission_on(user, perm, recruitment):
        return True
    employee = _employee(user)
    return bool(
        employee and recruitment.recruitment_managers.filter(pk=employee.pk).exists()
    )


def manages_stage(user, stage, perm=None):
    """A permission holder, a manager of the stage or of its recruitment."""
    if stage is None:
        return False
    if perm and holds_permission_on(user, perm, stage):
        return True
    employee = _employee(user)
    if employee is None:
        return False
    return stage.employee_id.filter(pk=employee.pk).exists() or manages_recruitment(
        user, stage.recruitment_id
    )


def manages_task(user, task, perm=None):
    """A permission holder, a manager of the task or of its stage."""
    if task is None:
        return False
    if perm and holds_permission_on(user, perm, task):
        return True
    employee = _employee(user)
    if employee is None:
        return False
    return task.employee_id.filter(pk=employee.pk).exists() or manages_stage(
        user, task.stage_id
    )


def manages_candidate(user, candidate, perm=None):
    """A permission holder, a manager of the candidate's recruitment or of a
    stage the candidate is in."""
    if candidate is None:
        return False
    if perm and holds_permission_on(user, perm, candidate):
        return True
    if manages_recruitment(user, candidate.recruitment_id):
        return True
    row = getattr(candidate, "onboarding_stage", None)
    return bool(row and manages_stage(user, row.onboarding_stage_id))


# --- Read scope for onboarding candidates ---

VIEW_PERMS = ("onboarding.view_onboardingstage", "recruitment.view_recruitment")


def visible_onboarding_candidates(user, queryset=None, prefix=""):
    """``queryset`` of candidates (or of rows pointing at one through
    ``prefix``, e.g. ``"candidate_id__"``) narrowed to the ones ``user`` may read."""
    queryset = Candidate.objects.all() if queryset is None else queryset
    if holds_everywhere(user, *VIEW_PERMS):
        return queryset
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return queryset.none()
    rec = f"{prefix}recruitment_id__"
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            Q(**{f"{rec}recruitment_managers": employee})
            | Q(**{f"{rec}onboarding_stage__employee_id": employee})
            | Q(**{f"{rec}onboarding_stage__onboarding_task__employee_id": employee})
        ).distinct(),
        *VIEW_PERMS,
    )


def can_view_onboarding_candidate(user, candidate):
    """The single-record form of ``visible_onboarding_candidates``."""
    if candidate is None:
        return False
    return visible_onboarding_candidates(
        user, Candidate.objects.filter(pk=candidate.pk)
    ).exists()


def can_view_onboarding_tasks(user, candidate):
    """
    May the user read the onboarding tasks of this candidate? Whoever may read
    the candidate, in recruitment or in onboarding.
    """
    from recruitment.methods import can_view_candidate

    return can_view_candidate(user, candidate) or can_view_onboarding_candidate(
        user, candidate
    )


def visible_onboarding_recruitments(user, queryset=None):
    """The recruitments whose onboarding ``user`` may read: all of them with a
    view permission, otherwise those they manage or have a stage or task in."""
    queryset = Recruitment.objects.all() if queryset is None else queryset
    if holds_everywhere(user, *VIEW_PERMS):
        return queryset
    employee = _employee(user)
    if employee is None:
        return queryset.none()
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            Q(recruitment_managers=employee)
            | Q(onboarding_stage__employee_id=employee)
            | Q(onboarding_stage__onboarding_task__employee_id=employee)
        ).distinct(),
        *VIEW_PERMS,
    )


def can_view_onboarding_recruitment(user, recruitment):
    """The single-record form of ``visible_onboarding_recruitments``."""
    if recruitment is None:
        return False
    return visible_onboarding_recruitments(
        user, Recruitment.objects.filter(pk=recruitment.pk)
    ).exists()
