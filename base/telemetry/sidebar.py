"""Settings menu: Privacy & Product Insights (self-registered)."""

from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from horilla.menu import settings_menu


def telemetry_settings_accessibility(request, submenu, user_perms, *args, **kwargs):
    return request.user.is_superuser


def registration_settings_accessibility(request, submenu, user_perms, *args, **kwargs):
    """Registration and Contact support only exist where registration applies.

    Where it is switched off (HORILLA_REGISTRATION=False, Horilla Cloud, tests) the pages can do
    nothing, so the entries are not offered rather than opening a page that says it is inactive.
    """
    if not request.user.is_superuser:
        return False
    from base.registration import client

    return client.applies()


@settings_menu.register
class SupportSettings:
    title = _("Support")
    # A negative order puts a section after every other one (see horilla/menu/registry.py).
    order = -1
    items = [
        {
            "label": _("Contact support"),
            "url": reverse_lazy("support-page"),
            "accessibility": registration_settings_accessibility,
            "search_entries": [
                {
                    "text": _("Contact support"),
                    "description": _(
                        "Send a question or a problem to the Horilla team"
                    ),
                },
            ],
        },
    ]


@settings_menu.register
class TelemetrySettings:
    title = _("Privacy")
    order = -2
    items = [
        {
            "label": _("Privacy & Product Insights"),
            "url": reverse_lazy("telemetry-settings"),
            "accessibility": telemetry_settings_accessibility,
            "search_entries": [
                {
                    "text": _("Privacy & Product Insights"),
                    "description": _("Choose what installation statistics are shared"),
                },
            ],
        },
        {
            "label": _("Register This Installation"),
            "url": reverse_lazy("registration-page"),
            "accessibility": registration_settings_accessibility,
            "search_entries": [
                {
                    "text": _("Register This Installation"),
                    "description": _(
                        "Tell the Horilla team who runs this installation"
                    ),
                },
            ],
        },
    ]
