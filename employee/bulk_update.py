"""
Changing one set of fields on many employees at once.

The bulk update page, the bulk update of the employee list and the API all save
through ``bulk_update_employees``, so they share its rules: only the fields the
form offers, each cleaned by its form field, with the permission of the record it
is stored on, never on an account with more privileges than the caller's, and one
save per record so that history and signals see the change.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.forms.models import fields_for_model
from django.utils.translation import gettext as _

from employee.forms import BULK_UPDATE_FIELDS
from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.privilege import can_modify_account

# Prefix of the field name -> the record the field is stored on
RELATED_MODELS = {
    "employee_work_info": EmployeeWorkInformation,
    "employee_bank_details": EmployeeBankDetails,
}


def _target(name):
    """The model and the field name behind ``employee_work_info__shift_id``."""
    prefix, separator, field = name.partition("__")
    if separator:
        return RELATED_MODELS[prefix], field
    return Employee, name


def offered_fields(user):
    """The fields ``user`` may change in bulk, by the permissions they hold."""
    allowed = {
        model
        for model in (Employee, *RELATED_MODELS.values())
        if user.has_perm(f"employee.change_{model._meta.model_name}")
    }
    return [name for name in BULK_UPDATE_FIELDS if _target(name)[0] in allowed]


def clean_values(user, values):
    """
    ``values`` ({field name: posted value}) as cleaned values, per model.

    Raises PermissionDenied when a field is stored on a record the user may not
    change, ValidationError when a field is not offered or a value is not valid.
    """
    unknown = [name for name in values if name not in BULK_UPDATE_FIELDS]
    if unknown:
        raise ValidationError(
            _("These fields can't be updated in bulk: %(fields)s")
            % {"fields": ", ".join(unknown)}
        )
    offered = offered_fields(user)
    if any(name not in offered for name in values):
        raise PermissionDenied(_("You don't have permission to update these fields."))

    cleaned, errors = {}, []
    for name, value in values.items():
        model, field = _target(name)
        form_field = fields_for_model(model, fields=[field])[field]
        try:
            cleaned.setdefault(model, {})[field] = form_field.clean(value)
        except ValidationError as error:
            errors += [f"{form_field.label}: {text}" for text in error.messages]
    if errors:
        raise ValidationError(errors)
    return cleaned


def bulk_update_employees(user, employee_ids, values):
    """
    Save ``values`` on each of the employees the user can see.

    Returns three lists of employee ids: updated, skipped (an account with more
    privileges than the user's) and failed (a record that is not valid). Raises
    like ``clean_values`` before anything is saved.
    """
    cleaned = clean_values(user, values)
    permissions = [f"employee.change_{model._meta.model_name}" for model in cleaned]
    updated, skipped, failed = [], [], []
    for employee in Employee.objects.filter(id__in=employee_ids).select_related(
        "employee_user_id"
    ):
        account = employee.employee_user_id
        if not all(can_modify_account(user, account, name) for name in permissions):
            skipped.append(employee.pk)
            continue
        try:
            with transaction.atomic():
                for model, fields in cleaned.items():
                    _save(employee, model, fields)
        except ValidationError:
            failed.append(employee.pk)
        else:
            updated.append(employee.pk)
    return updated, skipped, failed


def _save(employee, model, fields):
    record = employee
    if model is not Employee:
        record = model._base_manager.filter(employee_id=employee).first() or model(
            employee_id=employee
        )
    for field, value in fields.items():
        setattr(record, field, value)
    record.save()


def report_bulk_exceptions(request, skipped, failed):
    """Tell the user about the employees a bulk update left as they were."""
    if skipped:
        messages.warning(
            request,
            _("%(count)s account(s) with more privileges than yours were skipped.")
            % {"count": len(skipped)},
        )
    if failed:
        messages.error(
            request,
            _("%(count)s employee(s) could not be updated: %(names)s")
            % {
                "count": len(failed),
                "names": ", ".join(
                    str(employee) for employee in Employee.objects.filter(id__in=failed)
                ),
            },
        )
