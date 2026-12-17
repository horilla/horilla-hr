"""Record-level rules for the onboarding views.

The ``all_manager_can_enter`` decorators only ask "does this person manage
anything in onboarding?". These helpers answer the per-record question: may
this caller act on this recruitment, stage, task or candidate? A holder of the
named permission may; so may the people who manage the record.
"""


def _employee(user):
    return getattr(user, "employee_get", None)


def manages_recruitment(user, recruitment, perm=None):
    """A permission holder or one of the recruitment's managers."""
    if recruitment is None:
        return False
    if perm and user.has_perm(perm):
        return True
    employee = _employee(user)
    return bool(
        employee
        and recruitment.recruitment_managers.filter(pk=employee.pk).exists()
    )


def manages_stage(user, stage, perm=None):
    """A permission holder, a manager of the stage or of its recruitment."""
    if stage is None:
        return False
    if perm and user.has_perm(perm):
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
    if perm and user.has_perm(perm):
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
    if perm and user.has_perm(perm):
        return True
    if manages_recruitment(user, candidate.recruitment_id):
        return True
    row = getattr(candidate, "onboarding_stage", None)
    return bool(row and manages_stage(user, row.onboarding_stage_id))
