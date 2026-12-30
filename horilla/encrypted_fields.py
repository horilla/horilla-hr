"""
A model field for secrets: encrypted in the database, plain in Python.

``EncryptedTextField`` holds a password, a token or a key of another system. The
column holds a marker and the encrypted text (``horilla_sso/crypto.py``, a key
made from SECRET_KEY); reading the attribute gives the secret, as before.

* A row written before the field was encrypted has no marker and is read as it
  is, so nothing stops working while a database is being upgraded.
* A value that cannot be decrypted, because SECRET_KEY changed, reads as an empty
  text of the type ``UnreadableSecret``. Saving the record keeps the stored
  value: with the former key back in place it can be read again.
* The value cannot be searched or filtered by, except for empty and null.

``encrypt_stored_values`` and ``decrypt_stored_values`` are the two directions of
the data migration of an existing column.
"""

import hmac

from django import forms
from django.core.exceptions import FieldError
from django.core.validators import MaxLengthValidator
from django.db import models
from django.db.models.functions import Cast
from django.utils.translation import gettext_lazy as _

from horilla_sso.crypto import decrypt, encrypt

MARKER = "enc1:"

UNREADABLE_MESSAGE = _(
    "The saved value can no longer be read, because the SECRET_KEY of this "
    "installation changed. Enter it again."
)


class UnreadableSecret(str):
    """An empty text that remembers the stored value it could not decrypt."""

    stored = ""

    def __new__(cls, stored=""):
        value = super().__new__(cls, "")
        value.stored = stored
        return value

    def __getnewargs__(self):
        return (self.stored,)


def is_unreadable(value):
    return isinstance(value, UnreadableSecret)


def unreadable_secrets(instance):
    """The labels of the secrets of ``instance`` that cannot be decrypted."""
    return [
        str(field.verbose_name)
        for field in instance._meta.concrete_fields
        if isinstance(field, EncryptedTextField)
        and is_unreadable(getattr(instance, field.attname))
    ]


def matches_secret(stored, given):
    """
    Whether ``given``, a text from a request, is the stored secret. Nothing
    matches a secret that is empty or cannot be decrypted.
    """
    if not stored or not given:
        return False
    return hmac.compare_digest(
        str(stored).encode("utf-8", "surrogatepass"),
        str(given).encode("utf-8", "surrogatepass"),
    )


def _saved_row(record):
    return type(record)._base_manager.filter(pk=record.pk).first()


def end_sign_in_on_change(record, watched, sign_in, update_fields=None):
    """
    For ``save()`` of a record that keeps the token of a sign-in: the token
    belongs to the address and the keys it was made with. When one of the
    ``watched`` fields differs from the saved row, the values of the sign-in are
    emptied, unless a new sign-in has just replaced them.

    ``sign_in`` maps each field of the sign-in to its empty value, the token
    first. Returns the ``update_fields`` to save.
    """
    if record._state.adding or (
        update_fields is not None and not set(watched) & set(update_fields)
    ):
        return update_fields
    saved = _saved_row(record)
    token = next(iter(sign_in))
    if (
        saved is None
        or getattr(saved, token) != getattr(record, token)
        or all(getattr(saved, name) == getattr(record, name) for name in watched)
    ):
        return update_fields
    for name, empty in sign_in.items():
        setattr(record, name, empty)
    return None if update_fields is None else {*update_fields, *sign_in}


def masked(value):
    """
    What the audit log records for a secret: always the same text, so neither a
    part of the value nor its length. "None" and empty stay, to show that a
    secret was set or removed.
    """
    return value if value in ("", "None") else "********"


# Fields that say something about a secret, or link to another record, but hold none.
_NO_SECRET_IN = (
    models.BooleanField,
    models.DateField,
    models.TimeField,
    models.DurationField,
)


def secret_field_names(model):
    """
    The fields of a model that the change log masks: every encrypted field, and any
    other field whose name says that it holds a password, a token or a key.
    """
    from horilla.field_paths import SECRET_PART

    return [
        field.name
        for field in model._meta.concrete_fields
        if isinstance(field, EncryptedTextField)
        or (
            SECRET_PART.search(field.name.replace("bypass", ""))
            and not field.is_relation
            and not isinstance(field, _NO_SECRET_IN)
        )
    ]


def _open(stored):
    if not stored or not stored.startswith(MARKER):
        return stored
    return decrypt(stored[len(MARKER) :]) or UnreadableSecret(stored)


def _close(value):
    if is_unreadable(value):
        return value.stored
    return MARKER + encrypt(str(value)) if value else value


class EncryptedTextField(models.TextField):
    """A secret; ``max_length`` counts the characters of the secret itself."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.max_length is not None:
            self.validators.append(MaxLengthValidator(self.max_length))

    def from_db_value(self, value, expression, connection):
        return _open(value)

    def get_prep_value(self, value):
        return _close(value)

    def to_python(self, value):
        # Text of a serialized record (loaddata), written by value_to_string.
        return value if value is None or is_unreadable(value) else _open(str(value))

    def value_to_string(self, obj):
        """A serialized record (dumpdata) holds the encrypted text."""
        return _close(self.value_from_object(obj))

    def clean(self, value, model_instance):
        """What a person typed is the secret, also when it looks encrypted."""
        self.validate(value, model_instance)
        self.run_validators(value)
        return value

    def get_lookup(self, lookup_name):
        if lookup_name not in ("exact", "isnull"):
            raise FieldError("An encrypted field cannot be searched.")
        return super().get_lookup(lookup_name)

    def formfield(self, **kwargs):
        defaults = {"widget": forms.PasswordInput, "max_length": self.max_length}
        defaults.update(kwargs)
        return models.Field.formfield(
            self, **{"form_class": forms.CharField, **defaults}
        )


def _stored_values(apps, schema_editor, app_label, model_name, field_name):
    """``(pk, text in the column)`` of every row that holds something."""
    model = apps.get_model(app_label, model_name)
    rows = model._base_manager.using(schema_editor.connection.alias)
    values = rows.annotate(
        stored_text=Cast(field_name, output_field=models.TextField())
    ).values_list("pk", "stored_text")
    return rows, [(pk, text) for pk, text in values if text]


def encrypt_stored_values(apps, schema_editor, app_label, model_name, *field_names):
    """Encrypt what is still plain; a second run changes nothing."""
    for name in field_names:
        rows, values = _stored_values(apps, schema_editor, app_label, model_name, name)
        for pk, text in values:
            if not text.startswith(MARKER):
                rows.filter(pk=pk).update(**{name: text})


def decrypt_stored_values(apps, schema_editor, app_label, model_name, *field_names):
    """Put the plain text back; what cannot be decrypted becomes empty."""
    for name in field_names:
        rows, values = _stored_values(apps, schema_editor, app_label, model_name, name)
        for pk, text in values:
            if text.startswith(MARKER):
                plain = models.Value(str(_open(text)), output_field=models.TextField())
                rows.filter(pk=pk).update(**{name: plain})
    if schema_editor.connection.vendor == "postgresql":
        # The columns get their former type next, in the same transaction. PostgreSQL
        # refuses that while a check of a changed row is still waiting.
        schema_editor.connection.check_constraints()
