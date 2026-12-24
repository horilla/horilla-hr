"""Who may change whose login account.

Several admin routes reset a password, change a login e-mail, archive or delete an
employee. Each is gated by a model permission (``employee.change_employee``), and
stock groups such as Recruiter or Payroll Manager hold it, so without this rule
anybody holding it could reset the superuser's password (it is shown on screen),
or delete the account and lock the owner out. ``can_modify_account`` is the one
place that answers the question.
"""

# Every employee is given these two when their account is created
# (employee/models.py), so they say nothing about privilege. Counting them would
# refuse a narrowly-permissioned administrator (say, one who only holds
# delete_employee) for every ordinary employee, because the administrator's own
# role does not happen to include the self-service pair.
BASELINE_PERMISSIONS = frozenset(
    {"employee.view_ownprofile", "employee.change_ownprofile"}
)


def _names(permissions):
    """``app_label.codename`` of each permission in a queryset."""
    return {
        f"{app_label}.{codename}"
        for app_label, codename in permissions.values_list(
            "content_type__app_label", "codename"
        )
    }


def permissions_by_company(user):
    """The permissions ``user`` holds, per company: ``{company_id: {names}}``.

    Read from the stored roles, not from ``get_all_permissions()``: that answers
    for the company selected in the current request only, and gives nothing at all
    for a blocked account. A direct permission counts in every company the user can
    work in. The key ``None`` stands for a user without a company, and for an
    installation whose roles are not kept per company.
    """
    from django.contrib.auth.models import Permission

    from base.auth_backends import company_scoped_active, get_allowed_company_ids
    from base.models import CompanyGroupAssignment

    direct = _names(user.user_permissions.all())
    if not company_scoped_active():
        return {None: direct | _names(Permission.objects.filter(group__user=user))}

    roles = {}
    for company_id, group_id in CompanyGroupAssignment._base_manager.filter(
        user=user
    ).values_list("company_id", "group_id"):
        roles.setdefault(company_id, set()).add(group_id)
    if not roles and direct <= BASELINE_PERMISSIONS:
        return {None: direct}
    return {
        company_id: direct
        | _names(Permission.objects.filter(group__in=roles.get(company_id, ())))
        for company_id in get_allowed_company_ids(user) or {None}
    }


def holds_permission_over(actor, permission, employee):
    """True if ``actor`` holds ``permission`` in the company ``employee`` works in.

    ``has_perm`` answers for the selected company, and with "All my companies"
    selected for all of them together. A role in company A must not count for
    somebody of company B, so the permission is looked up in that person's company.
    Somebody without a company is shown in every company and managed from each.
    """
    from base.auth_backends import company_scoped_active
    from employee.models import EmployeeWorkInformation

    if not actor.has_perm(permission):
        return False
    if actor.is_superuser or not company_scoped_active():
        return True
    if employee is None:
        return False
    company_id = (
        EmployeeWorkInformation._base_manager.filter(employee_id=employee)
        .values_list("company_id", flat=True)
        .first()
    )
    if company_id is None:
        return True
    held = permissions_by_company(actor)
    return permission in held.get(company_id, held.get(None, set()))


def can_modify_account(actor, target_user):
    """True if ``actor`` may change the credentials, status or existence of the
    login account ``target_user``.

    * A superuser may change any account.
    * Nobody else may touch a superuser or staff account.
    * Nobody else may touch an account holding permissions they do not hold
      themselves (a Recruiter cannot reset an HR Manager). Every company counts,
      whichever one is selected: a role held in company B protects the account
      from an administrator of company A.
    * An account may always be changed by the person it belongs to.
    * No account to change (``None``) is not a privilege question: True.
    """
    if target_user is None:
        return True
    if actor is None or not getattr(actor, "is_authenticated", False):
        return False
    if actor.is_superuser:
        return True
    if target_user.pk == actor.pk:
        return True
    if target_user.is_superuser or target_user.is_staff:
        return False
    needed = {
        company_id: names - BASELINE_PERMISSIONS
        for company_id, names in permissions_by_company(target_user).items()
        if names - BASELINE_PERMISSIONS
    }
    if not needed:
        return True
    held = permissions_by_company(actor)
    return all(
        names <= held.get(company_id, set()) for company_id, names in needed.items()
    )


def can_modify_employee_account(actor, employee, permission=None):
    """Same rule, starting from an Employee (whose login account may be missing).

    ``permission`` is the one the action itself takes. Unless it is about the
    actor's own account, it must be held in the company the employee works in.
    """
    account = getattr(employee, "employee_user_id", None)
    if not can_modify_account(actor, account):
        return False
    if permission is None or (account is not None and account.pk == actor.pk):
        return True
    return holds_permission_over(actor, permission, employee)
