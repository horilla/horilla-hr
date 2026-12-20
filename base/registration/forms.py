from django import forms
from django.utils.translation import gettext_lazy as _

from base.registration.models import InstallRegistration
from base.registration.schema import (
    CHAT_MAX_BODY,
    SIZE_CHOICES,
    SUPPORT_MESSAGE_MAX,
    SUPPORT_MESSAGE_MIN,
    SUPPORT_SUBJECT_MAX,
    SUPPORT_SUBJECT_MIN,
    SUPPORT_TOPICS,
    USAGE_CHOICES,
)

# Browser hints per field: what to suggest, what keyboard to show, and an example.
_ATTRS = {
    "full_name": {"autocomplete": "name", "placeholder": "Jane Doe"},
    "email": {
        "autocomplete": "email",
        "placeholder": "jane@company.com",
        "inputmode": "email",
    },
    "phone": {
        "autocomplete": "tel",
        "placeholder": "+1 555 010 0100",
        "inputmode": "tel",
    },
    "company_name": {"autocomplete": "organization", "placeholder": "Company name"},
    "country": {"autocomplete": "country-name", "placeholder": "Country"},
}


class RegistrationForm(forms.ModelForm):
    """The registration details. The notice acknowledgement is required; contact consent is not."""

    accept_notice = forms.BooleanField(
        required=True,
        label=_(
            "I have read the privacy notice and agree that Horilla may store these details"
        ),
        error_messages={
            "required": _("Please confirm that you have read the privacy notice.")
        },
    )
    company_size = forms.ChoiceField(
        choices=(("", _("Select a size")),) + SIZE_CHOICES, label=_("Company size")
    )
    usage = forms.ChoiceField(
        choices=(("", _("Select an option")),) + USAGE_CHOICES,
        label=_("How will you use Horilla?"),
    )

    class Meta:
        model = InstallRegistration
        fields = [
            "full_name",
            "email",
            "phone",
            "company_name",
            "country",
            "company_size",
            "usage",
            "contact_ok",
        ]
        labels = {
            "full_name": _("Full name"),
            "email": _("Work email"),
            "phone": _("Phone"),
            "company_name": _("Company"),
            "country": _("Country"),
            "contact_ok": _("Contact me about support, Horilla Cloud and services"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in (
            "full_name",
            "email",
            "company_name",
            "country",
            "company_size",
            "usage",
        ):
            self.fields[name].required = True
        self.fields["phone"].required = False
        self.fields["contact_ok"].required = False
        for name, field in self.fields.items():
            if name in ("contact_ok", "accept_notice"):
                continue
            field.widget.attrs.setdefault(
                "class",
                "rg-select" if isinstance(field.widget, forms.Select) else "rg-input",
            )
            field.widget.attrs.update(_ATTRS.get(name, {}))

    def full_clean(self):
        super().full_clean()
        # Tell assistive technology which fields are wrong, not just that the form is.
        for name in self.errors:
            if name in self.fields:
                self.fields[name].widget.attrs["aria-invalid"] = "true"


class SupportForm(forms.Form):
    """A message to the Horilla team. The reply goes to the confirmed email of the registration."""

    topic = forms.ChoiceField(
        choices=(("", _("Select a topic")),)
        + tuple((k, _(v)) for k, v in SUPPORT_TOPICS),
        label=_("Topic"),
        error_messages={"required": _("Please choose a topic.")},
    )
    subject = forms.CharField(
        min_length=SUPPORT_SUBJECT_MIN,
        max_length=SUPPORT_SUBJECT_MAX,
        label=_("Subject"),
        widget=forms.TextInput(
            attrs={
                "class": "rg-input",
                "placeholder": "What is this about?",
                "autocomplete": "off",
            }
        ),
        error_messages={"required": _("Please add a short subject.")},
    )
    message = forms.CharField(
        min_length=SUPPORT_MESSAGE_MIN,
        max_length=SUPPORT_MESSAGE_MAX,
        label=_("Message"),
        widget=forms.Textarea(
            attrs={
                "class": "rg-input rg-textarea",
                "rows": 7,
                "placeholder": "Tell us what happened, what you expected, and the steps to repeat it.",
            }
        ),
        error_messages={"required": _("Please write your message.")},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["topic"].widget.attrs["class"] = "rg-select"

    def full_clean(self):
        super().full_clean()
        for name in self.errors:
            if name in self.fields:
                self.fields[name].widget.attrs["aria-invalid"] = "true"


class ChatForm(forms.Form):
    """One line in the chat window."""

    body = forms.CharField(max_length=CHAT_MAX_BODY, strip=True)
