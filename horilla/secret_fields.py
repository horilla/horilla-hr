"""
Settings forms that hold a saved secret (a client secret, a mail or bind
password, an API key) without sending it back to the browser, and the Django
admin pages of the same models.

The field renders empty with a placeholder, and a save that leaves it blank
keeps the stored value. Typing a new value replaces it. A value that can no
longer be decrypted (see ``encrypted_fields``) is asked for again.
"""

from django import forms
from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from horilla.encrypted_fields import UNREADABLE_MESSAGE, is_unreadable

SECRET_PLACEHOLDER = "********"


class KeepSavedSecretsMixin:
    """
    List the form's secret fields in ``secret_fields``; put this mixin first.

    ``secret_destinations`` names the fields that say where the secret is sent
    (a server address, a token URL). A new address asks for the secret again:
    otherwise a person who may edit the record could have the saved secret sent
    to a server of their own.
    """

    secret_fields: tuple = ()
    secret_destinations: tuple = ()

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
            elif self._is_unreadable(name):
                field.help_text = UNREADABLE_MESSAGE
            field.widget = forms.PasswordInput(attrs=attrs, render_value=False)
            self.initial.pop(name, None)

    def _is_unreadable(self, name):
        return is_unreadable(getattr(self.instance, name, None))

    def _has_saved_secret(self, name):
        instance = getattr(self, "instance", None)
        return bool(
            instance is not None and instance.pk and getattr(instance, name, "")
        )

    def secret_in_use(self, name):
        """Whether the record as posted uses this secret."""
        return True

    def _is_default(self, name):
        """A value the model fills in by itself is not a secret."""
        saved = getattr(self.instance, name)
        return (
            not is_unreadable(saved)
            and saved == self.instance._meta.get_field(name).get_default()
        )

    def clean(self):
        cleaned = super().clean()
        if cleaned is None:
            cleaned = self.cleaned_data
        moved = set(self.secret_destinations) & set(self.changed_data)
        for name in self.secret_fields:
            if name in self.fields and not cleaned.get(name):
                saved = self._has_saved_secret(name) or self._is_unreadable(name)
                if saved and name not in self.errors:
                    if not moved or self._is_default(name):
                        cleaned[name] = getattr(self.instance, name)
                    elif self.secret_in_use(name):
                        self.add_error(
                            name,
                            _("The address changed. Enter this value again."),
                        )
                    else:
                        # Django keeps the saved value of a field that has a
                        # default and was not posted; this one is given up.
                        setattr(self.instance, name, cleaned.get(name))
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
    secret_destinations: tuple = ()

    def secret_in_use(self, values, name):
        """Whether a record with these posted values uses this secret."""
        return True

    def get_form(self, request, obj=None, change=False, **kwargs):
        kwargs["form"] = type(
            "SecretFieldsForm",
            (_AdminForm,),
            {
                "secret_fields": self.secret_fields,
                "secret_destinations": self.secret_destinations,
                "secret_in_use": lambda form, name: self.secret_in_use(
                    form.cleaned_data, name
                ),
            },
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


def admin_with_secrets(*names, destinations=(), in_use=None):
    """
    The admin class of a model whose fields ``names`` hold secrets. ``in_use``
    takes the posted values and a name; without it every secret is in use.
    """
    options = {"secret_fields": names, "secret_destinations": tuple(destinations)}
    if in_use is not None:
        options["secret_in_use"] = staticmethod(in_use)
    return type("SecretFieldsAdmin", (SecretFieldsAdmin,), options)
