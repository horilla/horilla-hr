from horilla.company_scope import holds_permission_on

"""Who may open a stored payroll record."""


def can_edit_reimbursement(user, instance):
    """Reimbursement and encashment requests are edited while still requested, by
    their owner or by someone holding the change permission.

    Without this, opening a colleague's claim by id and saving it re-owned the
    claim (``Reimbursement.save`` reassigns it to the caller) with the victim's
    receipts and amount, so the payout went to the caller.
    """
    if instance is None:  # creating a new one
        return True
    if instance.status != "requested":
        return False
    if holds_permission_on(user, "payroll.change_reimbursement", instance):
        return True
    employee = getattr(user, "employee_get", None)
    return bool(employee is not None and instance.employee_id_id == employee.pk)


def can_remove_receipts(user, instance):
    """The receipts of a decided claim are what was reviewed: they are removed by
    holders of the delete permission only, not by the owner or the manager."""
    return instance.status == "requested" or holds_permission_on(
        user, "payroll.delete_reimbursement", instance
    )


def can_view_reimbursement(user, instance):
    """A claim and its comments are seen by its owner, the owner's reporting
    manager and holders of the view permission."""
    from horilla.decorators import can_act_on_employee

    if instance is None:
        return False
    return can_act_on_employee(
        user, instance.employee_id, "payroll.view_reimbursement", allow_self=True
    )


def can_view_component(user, component):
    """The details of an allowance or deduction are seen by holders of its view
    permission, and by the employee it was given to by name or whose own payslip
    carries it."""
    from payroll.models.models import Payslip

    kind = component._meta.model_name  # "allowance" or "deduction"
    if holds_permission_on(user, f"payroll.view_{kind}", component):
        return True
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return False
    if component.specific_employees.filter(pk=employee.pk).exists():
        return True
    return any(
        isinstance(line, dict) and line.get(f"{kind}_id") == component.pk
        for pay_head in Payslip.objects.filter(employee_id=employee).values_list(
            "pay_head_data", flat=True
        )
        if isinstance(pay_head, dict)
        for lines in pay_head.values()
        if isinstance(lines, list)
        for line in lines
    )
