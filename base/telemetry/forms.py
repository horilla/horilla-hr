from django import forms
from django.utils.translation import gettext_lazy as _

from base.forms import ModelForm
from base.telemetry.models import HorillaTelemetrySettings


class TelemetrySettingsForm(ModelForm):
    """The three switches of the privacy page. Validated rather than read off POST."""

    class Meta:
        model = HorillaTelemetrySettings
        fields = ["anonymous_stats_enabled", "ping_enabled", "version_check_enabled"]
        labels = {
            "anonymous_stats_enabled": _("Share Anonymous Usage Statistics"),
            "ping_enabled": _("Let Horilla Follow This Installation Over Time"),
            "version_check_enabled": _("Check For New Versions And Security Notices"),
        }
        widgets = {
            "anonymous_stats_enabled": forms.CheckboxInput(
                attrs={"class": "oh-switch__checkbox"}
            ),
            "ping_enabled": forms.CheckboxInput(attrs={"class": "oh-switch__checkbox"}),
            "version_check_enabled": forms.CheckboxInput(
                attrs={"class": "oh-switch__checkbox"}
            ),
        }
