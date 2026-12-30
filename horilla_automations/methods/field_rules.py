"""
Which fields of a record a mail automation may send and compare.

The author of an automation picks a field whose text becomes the mail, and the
fields its condition looks at. Fields that hold a secret (a password, a token, a
key) are never offered. The same rule is asked again when an automation runs,
because one that was saved earlier, or loaded from a file, can still name such a
field.
"""

from django.core.exceptions import FieldDoesNotExist

from horilla.field_paths import ANONYMOUS_PARTS, DENIED_MODELS, SECRET_PART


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


def may_send_field(model, path):
    """
    Whether the value at ``path`` may become the text of a mail.

    ``pk`` stands for the record that fills the mail template. Any other value
    is refused when its name says that it is a secret, and when it belongs to, or
    is reached through, a model that stores credentials or bank details.
    """
    steps = _steps(model, path)
    if not steps or any(is_secret_name(name) for _model, name in steps):
        return False
    if steps[-1][1] in ("pk", "id"):
        return True
    owners = [owner for owner, _name in steps[1:]] or [model]
    return not any(owner._meta.label_lower in DENIED_MODELS for owner in owners)


def may_compare_field(model, path):
    """Whether a condition may look at ``path``: a field, and not a secret."""
    steps = _steps(model, path)
    return bool(steps) and not any(is_secret_name(name) for _model, name in steps)
