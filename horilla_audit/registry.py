"""
registry.py

Manages dynamic registration of models with the django-auditlog registry
based on ``AuditModelConfig`` rows. When the config table is empty the
default set of Employee-related models is tracked.
"""

import logging

from auditlog.registry import auditlog
from django.apps import apps
from django.db import models
from django.db.utils import OperationalError, ProgrammingError

from horilla.encrypted_fields import secret_field_names

logger = logging.getLogger(__name__)


# What is tracked when an administrator has not configured anything -- which is
# every install until someone opens the audit settings page.
#
# This was the three Employee models only, so "who changed this salary", "who
# approved this leave" and "who edited this attendance record" -- the first
# questions asked in any HR audit -- had no answer out of the box.
#
# Chosen for auditability per row written, not coverage for its own sake:
# auditlog writes a LogEntry on every save of a tracked model, so a high-churn
# table has a real cost. Deliberately excluded:
#
# * attendance.WorkRecords -- written by a scheduled job every 30 minutes via
#   bulk_create. auditlog does not fire on bulk_create at all, so tracking it
#   would buy an incomplete trail at the highest write volume in the system.
# * The *Comment and *File side-tables: append-only, and they already carry
#   their own author and timestamp.
# * The *GeneralSetting singletons: worth revisiting, but they change rarely
#   enough that the config UI covers them.
#
# Anything an administrator enables via AuditModelConfig replaces this list
# wholesale (see _load_targets), so this is a floor, not a ceiling.
DEFAULT_TRACKED_MODELS = [
    # Identity and pay-affecting employee data.
    ("employee", "Employee"),
    ("employee", "EmployeeWorkInformation"),
    ("employee", "EmployeeBankDetails"),
    ("additional_info", "AdditionalInfoValue"),
    # Money. A payslip or contract edit is the highest-consequence change in
    # the product, and salary structure drives every future payslip.
    ("payroll", "Contract"),
    ("payroll", "Payslip"),
    ("payroll", "SalaryStructure"),
    ("payroll", "Allowance"),
    ("payroll", "Deduction"),
    ("payroll", "LoanAccount"),
    ("payroll", "Reimbursement"),
    # Leave. Balance changes and approvals are the common dispute.
    ("leave", "LeaveRequest"),
    ("leave", "AvailableLeave"),
    ("leave", "LeaveAllocationRequest"),
    ("leave", "LeaveType"),
    # Attendance. Edits here feed payroll, so they need the same trail.
    ("attendance", "Attendance"),
    ("attendance", "AttendanceOverTime"),
    ("attendance", "AttendanceActivity"),
    # The day popover's history: every status set or cleared and every hours edit.
    ("attendance", "AttendanceConflictResolution"),
    ("attendance", "AttendanceDailyHours"),
]

# Never tracked, whatever is configured: an entry of the log names the account and the
# minute of a change, and the answers of an anonymous survey must not lead to a person.
NEVER_TRACKED_MODELS = frozenset(
    {("surveys", "surveyresponse"), ("surveys", "surveyanswer")}
)

# Models registered by this module so we can safely unregister them later
# without touching registrations made elsewhere.
_managed_registrations: set = set()


def _resolve_model(app_label, model_name):
    try:
        return apps.get_model(app_label, model_name)
    except LookupError:
        logger.debug("Audit registry: model %s.%s not found", app_label, model_name)
        return None


def _copied_fields(model, secrets):
    """
    The fields for the copy of the whole record in an entry. The library masks only
    text in that copy, so a secret of another kind, such as JSON, stays out of it.
    """
    return [
        field.name
        for field in (*model._meta.concrete_fields, *model._meta.many_to_many)
        if field.name not in secrets
        or isinstance(field, (models.CharField, models.TextField, models.FileField))
    ]


def _register(model, fields):
    """Register ``model`` with auditlog using optional include_fields."""
    kwargs = {"serialize_data": True}
    if fields:
        kwargs["include_fields"] = list(fields)
    secrets = secret_field_names(model)
    kwargs["serialize_kwargs"] = {"fields": _copied_fields(model, secrets)}
    kwargs["mask_fields"] = secrets
    kwargs["mask_callable"] = "horilla.encrypted_fields.masked"
    try:
        # auditlog.register no-ops silently if already registered, but we
        # unregister first to allow field-set updates to take effect.
        if auditlog.contains(model):
            auditlog.unregister(model)
        auditlog.register(model, **kwargs)
        _managed_registrations.add(model)
    except Exception:  # pragma: no cover - defensive
        logger.exception("Audit registry: failed to register %s", model)


def _unregister(model):
    try:
        if auditlog.contains(model):
            auditlog.unregister(model)
    except Exception:  # pragma: no cover - defensive
        logger.exception("Audit registry: failed to unregister %s", model)
    _managed_registrations.discard(model)


def _load_targets():
    """
    Return a list of ``(model_class, fields)`` tuples to register.
    Falls back to ``DEFAULT_TRACKED_MODELS`` when the config table is
    empty or unavailable (e.g. before migrations run).
    """
    targets = []
    try:
        from horilla_audit.models import AuditModelConfig

        configs = list(AuditModelConfig.objects.filter(is_enabled=True))
    except (OperationalError, ProgrammingError, Exception):
        configs = []

    if configs:
        for cfg in configs:
            if (cfg.app_label.lower(), cfg.model_name.lower()) in NEVER_TRACKED_MODELS:
                continue
            model = _resolve_model(cfg.app_label, cfg.model_name)
            if model:
                targets.append((model, cfg.tracked_fields or []))
        return targets

    for app_label, model_name in DEFAULT_TRACKED_MODELS:
        model = _resolve_model(app_label, model_name)
        if model:
            targets.append((model, []))
    return targets


def apply_audit_configuration():
    """
    Synchronise the auditlog registry with the desired configuration.
    Safe to call multiple times.
    """
    desired = _load_targets()
    desired_models = {m for m, _ in desired}

    # Unregister anything we previously managed but no longer want.
    for model in list(_managed_registrations):
        if model not in desired_models:
            _unregister(model)

    for model, fields in desired:
        _register(model, fields)


def on_config_change(sender, instance=None, **kwargs):
    """Signal handler that reapplies configuration after a row changes."""
    apply_audit_configuration()
