"""
methods.py

This page is used to write reusable methods.

"""


def is_stagemanager(request):
    """
    This method is used to check stage manager, if the employee is also
    recruitment manager it returns true
    """
    try:
        employee = request.user.employee_get
        return employee.recruitment_set.exists() or employee.stage_set.exists()
    except Exception:
        return False


def is_recruitmentmanager(request):
    """
    This method is used to check the employee is recruitment manager or not
    """
    try:
        employee = request.user.employee_get
        return employee.recruitment_set.exists()
    except Exception:
        return False


def stage_manages(request, stage):
    """
    This method is used to check the employee manager to this stage."""
    try:
        employee = request.user.employee_get

        return (
            stage.stage_manager.filter(id=employee.id).exists()
            or stage.recruitment_id.recruitment_managers.filter(id=employee.id).exists()
        )
    except Exception:
        return False


def recruitment_manages(request, recruitment):
    """
    This method is used to check the employee is manager to the current recruitment
    """
    try:
        employee = request.user.employee_get
        return recruitment.recruitment_managers.filter(id=employee.id).exists()
    except Exception:
        return False


def in_all_managers(request):
    """
    Check the user in any recruitment/onboarding related managers
    """
    return (
        request.user.employee_get.stage_set.exists()
        or request.user.employee_get.recruitment_set.exists()
        or request.user.employee_get.onboardingstage_set.exists()
        or request.user.employee_get.onboarding_task.exists()
    )


def visible_candidates(user, queryset=None):
    """The candidates ``user`` may read: all of them with the view permission,
    otherwise those of the recruitments they manage (as recruitment manager or as
    a stage manager of that recruitment)."""
    from django.db.models import Q

    from recruitment.models import Candidate

    queryset = Candidate.objects.all() if queryset is None else queryset
    if user.has_perm("recruitment.view_candidate"):
        return queryset
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return queryset.none()
    return queryset.filter(
        Q(recruitment_id__recruitment_managers=employee)
        | Q(recruitment_id__stage_set__stage_managers=employee)
    ).distinct()


def can_view_candidate(user, candidate):
    """The single-record form of ``visible_candidates``."""
    if candidate is None:
        return False
    return visible_candidates(user, type(candidate).objects.filter(pk=candidate.pk)).exists()


def can_manage_candidate_notes(request, candidate, perm="recruitment.change_stagenote"):
    """
    May the user change the notes (and their files) of this candidate? The
    permission holder, a manager of the candidate's recruitment, or a stage
    manager in that recruitment.
    """
    if candidate is None:
        return False
    if request.user.has_perm(perm):
        return True
    employee = getattr(request.user, "employee_get", None)
    recruitment = candidate.recruitment_id
    if employee is None or recruitment is None:
        return False
    return (
        recruitment.recruitment_managers.filter(pk=employee.pk).exists()
        or recruitment.stage_set.filter(stage_managers=employee).exists()
    )


def can_manage_note_file(request, stage_file, perm="recruitment.change_stagenote"):
    """The same rule for a note file, through the notes it is attached to."""
    from recruitment.models import StageNote

    notes = StageNote.objects.filter(stage_files=stage_file).select_related(
        "candidate_id"
    )
    if not notes:
        # A file on no note has no candidate: permission holders only.
        return request.user.has_perm(perm)
    return any(
        can_manage_candidate_notes(request, note.candidate_id, perm) for note in notes
    )
