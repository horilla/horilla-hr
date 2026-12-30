"""
Mask the secrets in entries of the change log that were written before the log masked
them (see ``registry.py``). Used by a migration; it cannot be undone.
"""

import json

from django.apps import apps as installed

from horilla.encrypted_fields import masked, secret_field_names
from horilla.field_paths import SECRET_PART

# Entries read at a time.
ROUND = 2000


class _Names:
    """Which fields of one model hold a secret."""

    def __init__(self, app_label, model_name):
        self.fields = self.secrets = frozenset()
        try:
            model = installed.get_model(app_label, model_name)
        except LookupError:
            return
        self.fields = frozenset(field.name for field in model._meta.get_fields())
        self.secrets = frozenset(secret_field_names(model))

    def __contains__(self, name):
        """A field or a model that no longer exists is judged by the name of the field."""
        if name in self.fields:
            return name in self.secrets
        return bool(SECRET_PART.search(name.replace("bypass", "")))


def _cover(value):
    if isinstance(value, list):
        return [_cover(part) for part in value]
    return value if value is None else masked(value)


def _cover_fields(values, secrets):
    if not isinstance(values, dict):
        return values
    return {
        name: _cover(value) if name in secrets else value
        for name, value in values.items()
    }


def _cover_text(text, secrets):
    """The changes as an older version of the library stored them: JSON as text."""
    try:
        values = json.loads(text or "")
    except ValueError:
        return text
    covered = _cover_fields(values, secrets)
    return text if covered == values else json.dumps(covered)


def _cover_copy(copy, secrets):
    if not isinstance(copy, dict) or "fields" not in copy:
        return copy
    return {**copy, "fields": _cover_fields(copy["fields"], secrets)}


def mask_old_entries(entries):
    """``entries``: every row of the log, as a queryset."""
    names, last = {}, 0
    while True:
        rows = list(
            entries.filter(pk__gt=last)
            .order_by("pk")
            .values(
                "pk",
                "content_type__app_label",
                "content_type__model",
                "changes",
                "changes_text",
                "serialized_data",
            )[:ROUND]
        )
        if not rows:
            return
        last = rows[-1]["pk"]
        for row in rows:
            model = (row["content_type__app_label"], row["content_type__model"])
            if model not in names:
                names[model] = _Names(*model)
            secrets = names[model]
            covered = {
                "changes": _cover_fields(row["changes"], secrets),
                "changes_text": _cover_text(row["changes_text"], secrets),
                "serialized_data": _cover_copy(row["serialized_data"], secrets),
            }
            changed = {k: v for k, v in covered.items() if v != row[k]}
            if changed:
                entries.filter(pk=row["pk"]).update(**changed)
