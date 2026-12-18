"""
Settings forms that hold a saved secret (a client secret, a mail or bind
password, an API key) without sending it back to the browser.

The field renders empty with a placeholder, and a save that leaves it blank
keeps the stored value. Typing a new value replaces it.
"""

from django import forms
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
