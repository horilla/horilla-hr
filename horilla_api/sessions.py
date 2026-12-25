"""
One API sign-in and all the tokens that come from it.

A sign-in gives a refresh token and an access token; each exchange of the
refresh token gives a new pair. They all carry the same session claim, set at
sign-in and copied at every exchange. Signing out records that session as
ended, in the token blacklist tables that already exist, and from then on
neither an access token nor a refresh token of that session is accepted.

Tokens from before this claim existed carry none: for them signing out ends
the refresh token only, as before, and the access token runs out on its own.
"""

import uuid

from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import (
    BlacklistedToken,
    OutstandingToken,
)
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import Token
from rest_framework_simplejwt.utils import datetime_from_epoch

SESSION_CLAIM = "sid"


def _record_name(session_id):
    return f"session:{session_id}"


def start_session(refresh):
    """Mark a new refresh token as the start of a session."""
    refresh[SESSION_CLAIM] = uuid.uuid4().hex


class SignedRefreshToken(Token):
    """A refresh token read for sign-out: the signature, the expiry and the
    type are checked, not whether it was exchanged already. The holder of an
    older refresh token of a session may still end that session."""

    token_type = "refresh"
    lifetime = api_settings.REFRESH_TOKEN_LIFETIME


def _blacklist(name, token, user):
    record, _created = OutstandingToken.objects.get_or_create(
        jti=name,
        defaults={
            "user": user,
            "token": "",
            "created_at": timezone.now(),
            "expires_at": datetime_from_epoch(token["exp"]),
        },
    )
    BlacklistedToken.objects.get_or_create(token=record)


def end_session(refresh, user=None):
    """End the session `refresh` belongs to, and `refresh` itself. Kept until
    that token would have run out, which is later than any access token of
    the session. Ending a session twice changes nothing."""
    _blacklist(refresh[api_settings.JTI_CLAIM], refresh, user)
    session_id = refresh.payload.get(SESSION_CLAIM)
    if session_id:
        _blacklist(_record_name(session_id), refresh, user)


def session_ended(token):
    """Whether the session of an access or refresh token was signed out."""
    session_id = token.payload.get(SESSION_CLAIM)
    if not session_id:
        return False
    return BlacklistedToken.objects.filter(token__jti=_record_name(session_id)).exists()
