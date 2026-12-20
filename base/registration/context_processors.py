import logging

from base.registration import client

logger = logging.getLogger(__name__)


def registration_banner(request):
    """What every page needs to know about registration and the chat window, for administrators only."""
    empty = {"show_registration_reminder": False, "show_support_chat": False}
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated or not user.is_superuser:
        return empty
    cached = getattr(request, "_registration_banner_cache", None)
    if cached is not None:
        return cached
    try:
        if not client.applies():
            return empty
        from base.registration.models import InstallRegistration

        row = InstallRegistration.load(create=False)
        # The reminder links to the registration page, so it has no place on that page. The chat window and
        # the profile-menu entries stay everywhere: they are how an administrator reaches Horilla.
        remind = (row is None or not row.is_complete) and not request.path.startswith(
            "/registration/"
        )
        context = {"show_registration_reminder": remind, "show_support_chat": True}
        request._registration_banner_cache = context
        return context
    except Exception as exc:  # a banner must never break a page
        logger.debug("registration banner skipped: %s", exc)
        return empty
