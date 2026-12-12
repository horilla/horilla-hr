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


def can_modify_account(actor, target_user):
    """True if ``actor`` may change the credentials, status or existence of the
    login account ``target_user``.

    * A superuser may change any account.
    * Nobody else may touch a superuser or staff account.
    * Nobody else may touch an account holding permissions they do not hold
      themselves (a Recruiter cannot reset an HR Manager).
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
    return (
        target_user.get_all_permissions() - BASELINE_PERMISSIONS
    ) <= actor.get_all_permissions()


def can_modify_employee_account(actor, employee):
    """Same rule, starting from an Employee (whose login account may be missing)."""
    return can_modify_account(actor, getattr(employee, "employee_user_id", None))
