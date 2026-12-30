"""
Which fields of a record a mail automation may send, compare and write to.

The author of an automation picks a field whose text becomes the mail, the fields
its condition looks at, and the people who get it. Fields that hold a secret (a
password, a token, a key) are never offered, and neither are the records that
store credentials: whether a mail goes out already tells something about the
value that was compared.

Pay, bank and payroll fields depend on the author. They are checked when the
automation is saved (``author_may_compare``, ``author_may_send``). The rules without a user are asked
again when an automation runs, because one that was saved earlier, or loaded from
a file, can still name such a field.
"""

from django.core.exceptions import FieldDoesNotExist

from horilla.field_paths import (
    ANONYMOUS_PARTS,
    DENIED_MODELS,
    PAY_PERMISSIONS,
    PROTECTED_APPS,
    SECRET_PART,
    is_valid_field_path,
)
from horilla_views.history_access import CONFIDENTIAL_MODELS, HIDDEN_FROM_OWNER_MODELS

BANK_DETAILS = "employee.employeebankdetails"
CREDENTIAL_MODELS = DENIED_MODELS - {BANK_DETAILS}
ADDRESS_NAMES = ("get_email", "get_mail", "email")


def is_secret_name(name):
    """Whether a field with this name holds a secret."""
    return bool(SECRET_PART.search(name)) or name in ANONYMOUS_PARTS


def _steps(model, path):
    """
    ``(model, name)`` for every part of ``path``; None when a part is no field.
    """
    steps = []
    for name in str(path or "").split("__"):
        if model is None or isinstance(model, str) or name.startswith("_"):
            return None
        steps.append((model, name))
        if name in ("pk", "id"):
            model = None
            continue
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            return None
        model = field.related_model if field.is_relation else None
    return steps


def _open_steps(model, path):
    """The steps of ``path``, or None when a part is no field or a secret."""
    steps = _steps(model, path)
    if not steps or any(is_secret_name(name) for _model, name in steps):
        return None
    return steps


def _belongs_to(steps, labels):
    """Whether the value is a field of, or is reached through, one of these models."""
    owners = [owner for owner, _name in steps[1:]] or [steps[0][0]]
    return any(owner._meta.label_lower in labels for owner in owners)


def may_send_field(model, path):
    """
    Whether the value at ``path`` may become the text of a mail.

    ``pk`` stands for the record that fills the mail template. Any other value
    is refused when its name says that it is a secret or a pay field, and when it
    belongs to a model that stores credentials or bank details.
    """
    steps = _open_steps(model, path)
    if not steps:
        return False
    if steps[-1][1] in ("pk", "id"):
        return True
    return steps[-1][1] not in PAY_PERMISSIONS and not _belongs_to(steps, DENIED_MODELS)


def may_send_to(model, path):
    """Whether ``path`` leads to the mail address of a person."""
    person, _separator, name = str(path or "").rpartition("__")
    return name in ADDRESS_NAMES and (not person or bool(_open_steps(model, person)))


def may_compare_field(model, path):
    """Whether a condition may look at ``path`` when an automation runs."""
    steps = _open_steps(model, path)
    return bool(steps) and not _belongs_to(steps, CREDENTIAL_MODELS)


def author_may_compare(model, path, user):
    """Whether ``user`` may save a condition on ``path``."""
    steps = _open_steps(model, path)
    return (
        bool(steps)
        and not _belongs_to(steps, DENIED_MODELS)
        and is_valid_field_path(model, path, user=user)
        and user.has_perms(permissions_to_read(model, path))
    )


def author_may_send(model, path, user):
    """Whether ``user`` may save an automation that mails the value at ``path``."""
    if not may_send_field(model, path):
        return False
    return is_record(path) or user.has_perms(permissions_to_read(model, path))


def author_may_use(model, user):
    """
    Whether ``user`` may save an automation for this model at all. A mail template
    prints fields of the record, the amount of a claim for one, so payroll records and
    notes that HR keeps from an employee take the right to view them.
    """
    meta = model._meta
    confidential = (
        meta.app_label in PROTECTED_APPS or meta.label_lower in HIDDEN_FROM_OWNER_MODELS
    )
    return not confidential or user.has_perm(f"{meta.app_label}.view_{meta.model_name}")


def is_record(path):
    """Whether ``path`` stands for a record that fills a template, not for a value."""
    return str(path).rpartition("__")[2] in ("pk", "id")


def permissions_to_read(model, path):
    """
    The permissions that open the value at ``path``; empty for an ordinary field.

    Every field of a payroll model, or of a record that is confidential in the
    history as well, takes the right to view that model, whatever its name, so a
    new field needs no entry anywhere.
    """
    permissions = set()
    for owner, name in _steps(model, path) or []:
        meta = owner._meta
        if name in PAY_PERMISSIONS:
            permissions.add(PAY_PERMISSIONS[name])
        if meta.label_lower == BANK_DETAILS:
            permissions.add("employee.view_employeebankdetails")
        if (
            meta.app_label in PROTECTED_APPS
            or meta.label_lower in CONFIDENTIAL_MODELS | HIDDEN_FROM_OWNER_MODELS
        ):
            permissions.add(f"{meta.app_label}.view_{meta.model_name}")
    return sorted(permissions)
