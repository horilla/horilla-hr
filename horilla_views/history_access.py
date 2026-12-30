from horilla.company_scope import holds_everywhere, holds_permission_on

"""
horilla_views/history_access.py

Who may see the change history of a record that belongs to an employee.

* A superuser, or a user holding the model's view permission (or the view
  permission of its historical model), sees all of it.
* The employee the record belongs to sees all of it, except HR-only records.
* The employee's reporting manager sees it, except bank, payroll and other
  confidential records, and without salary changes in work information.
* Anyone else sees none of it.
"""

FULL = "all"
NO_SALARY = "no_salary"

# Every model of these apps holds pay data.
CONFIDENTIAL_APPS = {"payroll"}
# Records a reporting manager does not get through the history views.
CONFIDENTIAL_MODELS = {
    "employee.employeebankdetails",
    "employee.employeenote",
    "helpdesk.claimrequest",
    "horilla_meet.googlecredential",
    "pms.anonymousfeedback",
    "offboarding.offboardingnote",
}
# Records that are about the employee but kept from the employee. Anonymous
# feedback history names the author, so the recipient must not get it.
HIDDEN_FROM_OWNER_MODELS = {
    "employee.employeenote",
    "offboarding.offboardingnote",
    "pms.anonymousfeedback",
}
# Work-information fields a reporting manager does not see the history of.
SALARY_MODELS = {"employee.employeeworkinformation"}
SALARY_FIELDS = {"basic_salary", "salary_hour"}


def is_confidential(model):
    """Bank, payroll and the other records a manager does not see history of."""
    opts = model._meta
    return (
        opts.app_label in CONFIDENTIAL_APPS or opts.label_lower in CONFIDENTIAL_MODELS
    )


def model_view_permissions(model):
    """The permissions that grant the history of every record of ``model``."""
    opts = model._meta
    return (
        f"{opts.app_label}.view_{opts.model_name}",
        f"{opts.app_label}.view_historical{opts.model_name}",
    )


def history_scope(user, owner, model, extra_perms=()):
    """
    FULL, NO_SALARY or None: how much history of a ``model`` record that
    belongs to ``owner`` (an Employee, or None) the ``user`` may see.
    """
    from base.methods import check_manager

    if not getattr(user, "is_authenticated", False):
        return None
    if user.is_superuser:
        return FULL
    perms = tuple(model_view_permissions(model)) + tuple(extra_perms)
    if owner is None:
        allowed = holds_everywhere(user, *perms)
    else:
        allowed = any(holds_permission_on(user, perm, owner) for perm in perms)
    if allowed:
        return FULL
    employee = getattr(user, "employee_get", None)
    if employee is None or owner is None:
        return None
    label = model._meta.label_lower
    if owner.pk == employee.pk:
        return None if label in HIDDEN_FROM_OWNER_MODELS else FULL
    try:
        manages = check_manager(employee, owner)
    except Exception:
        manages = False
    if not manages or is_confidential(model):
        return None
    return NO_SALARY if label in SALARY_MODELS else FULL


def without_salary(tracking):
    """
    A history feed (get_diff() output or normalised feed entries) with the
    salary changes left out. Entries left with no change at all are dropped,
    except create/delete snapshots that never listed changes.
    """
    feed = []
    for entry in tracking or []:
        changes = entry.get("changes")
        if not changes:
            feed.append(entry)
            continue
        kept = [
            change
            for change in changes
            if (change.get("field_name") or change.get("field")) not in SALARY_FIELDS
        ]
        if kept:
            trimmed = {**entry, "changes": kept}
            if "change_count" in entry:
                from horilla_audit.activity_feed import history_action_phrase

                trimmed["change_count"] = len(kept)
                trimmed["action_phrase"] = history_action_phrase(kept)
            feed.append(trimmed)
    return feed
