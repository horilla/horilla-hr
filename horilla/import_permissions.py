"""Which records a user may write through an import.

One sheet can fill several kinds of record: a person, their work information,
their bank account, their contract. The permission that opens the import page is
about one of them only, so each group of columns is held to the add or change
permission of the model it is written to, the same as on the normal screens.
"""

from django.apps import apps
from django.core.exceptions import PermissionDenied
from django.utils.translation import gettext as _

# What an import may do to the records of a model, by the import's mode.
MODE_ACTIONS = {
    "create": ("add",),
    "update": ("change",),
    "both": ("add", "change"),
}


def may_import(user, model, mode="create"):
    """May ``user`` write ``model`` ("app.model" or a class) in this import mode?"""
    if isinstance(model, str):
        model = apps.get_model(model)
    opts = model._meta
    return user is not None and all(
        user.has_perm(f"{opts.app_label}.{action}_{opts.model_name}")
        for action in MODE_ACTIONS[mode]
    )


def require_import(user, model, mode="create"):
    """Asked again where an import writes, for rows that were not checked before."""
    if not may_import(user, model, mode):
        raise PermissionDenied(
            _("You don't have permission to import %(records)s.")
            % {"records": model._meta.verbose_name_plural}
        )


def refused_columns_message(columns):
    """What the person importing is told, with the columns by name."""
    return _("You don't have permission to import these columns: %(columns)s.") % {
        "columns": ", ".join(str(column) for column in columns)
    }


def refused_record_message(model, name):
    """A cell names a record that does not exist, and the user may not add it."""
    return _(
        "%(kind)s '%(name)s' does not exist, and you don't have permission to add it."
    ) % {"kind": str(model._meta.verbose_name).capitalize(), "name": name}
