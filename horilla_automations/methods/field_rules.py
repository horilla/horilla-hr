"""
Which fields of a record a mail automation may send, compare and write to.

The author of an automation picks a field whose text becomes the mail, the fields
its condition looks at, and the people who get it. Fields that hold a secret (a
password, a token, a key) are never offered, and neither are the records that
store credentials: whether a mail goes out already tells something about the
value that was compared.

A condition on a pay or bank field depends on the author. It is checked when the
automation is saved (``author_may_compare``). The rules without a user are asked
again when an automation runs, because one that was saved earlier, or loaded from
a file, can still name such a field.
"""

from django.core.exceptions import FieldDoesNotExist

from horilla.field_paths import (
    ANONYMOUS_PARTS,
    DENIED_MODELS,
    PAY_PERMISSIONS,
    SECRET_PART,
    is_valid_field_path,
)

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
    )


def permission_to_compare(model, path):
    """The permission that opens the pay or bank field at ``path``, if it is one."""
    for owner, name in _steps(model, path) or []:
        if name in PAY_PERMISSIONS:
            return PAY_PERMISSIONS[name]
        if owner._meta.label_lower == BANK_DETAILS:
            return "employee.view_employeebankdetails"
    return None
