"""
Settings forms that hold a saved secret (a client secret, a mail or bind
password, an API key) without sending it back to the browser, and the Django
admin pages of the same models.

The field renders empty with a placeholder, and a save that leaves it blank
keeps the stored value. Typing a new value replaces it.
"""

from django import forms
from django.contrib import admin
from django.utils.translation import gettext_lazy as _

SECRET_PLACEHOLDER = "********"


class KeepSavedSecretsMixin:
    """List the form's secret fields in ``secret_fields``; put this mixin first."""

    secret_fields: tuple = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.secret_fields:
            field = self.fields.get(name)
            if field is None:
                continue
            attrs = dict(getattr(field.widget, "attrs", {}))
            attrs.pop("value", None)
            attrs["autocomplete"] = "new-password"
            attrs.pop("type", None)
            if self._has_saved_secret(name):
                attrs["placeholder"] = SECRET_PLACEHOLDER
                field.required = False
                field.help_text = _("Leave blank to keep the saved value.")
            field.widget = forms.PasswordInput(attrs=attrs, render_value=False)
            self.initial.pop(name, None)

    def _has_saved_secret(self, name):
        instance = getattr(self, "instance", None)
        return bool(
            instance is not None and instance.pk and getattr(instance, name, "")
        )

    def clean(self):
        cleaned = super().clean()
        if cleaned is None:
            cleaned = self.cleaned_data
        for name in self.secret_fields:
            if name in self.fields and not cleaned.get(name):
                if self._has_saved_secret(name) and name not in self.errors:
                    cleaned[name] = getattr(self.instance, name)
        return cleaned


class _AdminForm(KeepSavedSecretsMixin, forms.ModelForm):
    """The admin form of a model with secrets; SecretFieldsAdmin names them."""


class SecretFieldsAdmin(admin.ModelAdmin):
    """
    An admin page that never shows a stored secret. The person who may change
    the record can type a new value; for a person who may only view it the
    fields are left out, because the admin prints them as plain text there.
    """

    secret_fields: tuple = ()

    def get_form(self, request, obj=None, change=False, **kwargs):
        kwargs["form"] = type(
            "SecretFieldsForm", (_AdminForm,), {"secret_fields": self.secret_fields}
        )
        return super().get_form(request, obj, change=change, **kwargs)

    def get_exclude(self, request, obj=None):
        exclude = list(super().get_exclude(request, obj) or [])
        if obj is not None and not self.has_change_permission(request, obj):
            exclude += self.secret_fields
        return exclude or None

    def get_fields(self, request, obj=None):
        hidden = self.get_exclude(request, obj) or []
        return [name for name in super().get_fields(request, obj) if name not in hidden]


def admin_with_secrets(*names):
    """The admin class of a model whose fields ``names`` hold secrets."""
    return type("SecretFieldsAdmin", (SecretFieldsAdmin,), {"secret_fields": names})
