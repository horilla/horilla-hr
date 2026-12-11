"""Who may open a stored payroll claim for editing."""


def can_edit_reimbursement(user, instance):
    """Reimbursement and encashment requests are edited by their owner, and only
    while still requested, or by someone holding the change permission.

    Without this, opening a colleague's claim by id and saving it re-owned the
    claim (``Reimbursement.save`` reassigns it to the caller) with the victim's
    receipts and amount, so the payout went to the caller.
    """
    if instance is None:  # creating a new one
        return True
    if user.has_perm("payroll.change_reimbursement"):
        return True
    employee = getattr(user, "employee_get", None)
    return bool(
        employee is not None
        and instance.employee_id_id == employee.pk
        and instance.status == "requested"
    )
