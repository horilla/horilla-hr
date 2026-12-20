import logging

from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse

from base.registration import client

logger = logging.getLogger(__name__)

# Paths a superuser may use while registration is outstanding: the form itself, signing out,
# static files and the API (a gate for people must not break integrations).
_EXEMPT_PREFIXES = (
    "/static/",
    "/media/",
    "/api/",
    "/logout",
    "/registration/",
    "/initialize-database",
    "/i18n/",
    "/set-language",
    # Other middlewares send people to these first (two-factor, forced password change); the gate must
    # not send them back, or the two redirect to each other for ever and the administrator is locked out.
    "/login",
    "/two-factor",
    "/send-otp",
    "/change-password",
    "/forgot-password",
)


class RegistrationRequiredMiddleware:
    """On installations created through the setup wizard, send the administrator to the
    registration page until the form has been submitted. Submitting never depends on the
    network, so an offline installation passes the gate too."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if self._blocked(request):
            target = reverse("registration-page")
            if request.headers.get("HX-Request"):
                response = HttpResponse(status=204)
                response["HX-Redirect"] = target
                return response
            return redirect(target)
        return self.get_response(request)

    @staticmethod
    def _blocked(request) -> bool:
        user = getattr(request, "user", None)
        if not user or not user.is_authenticated or not user.is_superuser:
            return False
        if request.path.startswith(_EXEMPT_PREFIXES):
            return False
        try:
            if not client.applies():
                return False
            from base.registration.models import InstallRegistration

            row = InstallRegistration.load(create=False)
            return bool(row is not None and row.required and not row.is_complete)
        except Exception:
            # Fail open: a broken gate must never lock an administrator out of their system.
            logger.warning("registration gate skipped", exc_info=True)
            return False
