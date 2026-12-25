from axes.handlers.proxy import AxesProxyHandler
from django.contrib.auth import authenticate, get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.utils.translation import gettext_lazy as _
from drf_yasg import openapi
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import (
    AuthenticationFailed,
    InvalidToken,
    TokenError,
)
from rest_framework_simplejwt.serializers import (
    TokenBlacklistSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.utils import get_md5_hash_password
from rest_framework_simplejwt.views import TokenBlacklistView, TokenRefreshView

from base.middleware import two_factor_is_enforced
from horilla_api.docs import document_api

from horilla_api.sessions import (
    SignedRefreshToken,
    end_session,
    session_ended,
    start_session,
)

from ...api_methods.base.capabilities import build_capabilities
from ...api_serializers.auth.serializers import (
    GetEmployeeSerializer,
    LoginRequestSerializer,
    PasswordResetSerializer,
)


class LoginAPIView(APIView):
    permission_classes = [AllowAny]
    # The only unauthenticated write path in the API. django-axes locks an
    # account after repeated *failed* passwords, but counts nothing when the
    # credentials are valid -- so a leaked password can be replayed to mint
    # tokens as fast as the server answers. ScopedRateThrottle bounds that
    # by IP, on top of the axes lockout.
    throttle_scope = "login"

    @document_api(
        operation_description="Authenticate user and return JWT access token with employee info",
        request_body=LoginRequestSerializer,
        responses={
            200: openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    "employee": openapi.Schema(
                        type=openapi.TYPE_OBJECT,
                        properties={
                            "id": openapi.Schema(type=openapi.TYPE_INTEGER),
                            "full_name": openapi.Schema(type=openapi.TYPE_STRING),
                            "employee_profile": openapi.Schema(
                                type=openapi.TYPE_STRING,
                                description="Profile image URL",
                            ),
                        },
                    ),
                    "access": openapi.Schema(
                        type=openapi.TYPE_STRING, description="JWT access token"
                    ),
                    "refresh": openapi.Schema(
                        type=openapi.TYPE_STRING,
                        description="JWT refresh token; exchange at /auth/refresh/",
                    ),
                    "capabilities": openapi.Schema(
                        type=openapi.TYPE_OBJECT,
                        description="Resolved role, permission booleans and installed-feature manifest; also at /base/capabilities/",
                    ),
                    "face_detection": openapi.Schema(type=openapi.TYPE_BOOLEAN),
                    "face_detection_image": openapi.Schema(
                        type=openapi.TYPE_STRING,
                        description="Face detection image URL",
                        nullable=True,
                    ),
                    "geo_fencing": openapi.Schema(type=openapi.TYPE_BOOLEAN),
                    "company_id": openapi.Schema(
                        type=openapi.TYPE_INTEGER, nullable=True
                    ),
                },
            ),
        },
        tags=["auth"],
    )
    def post(self, request):
        if "username" in request.data and "password" in request.data:
            username = request.data.get("username")
            password = request.data.get("password")
            if two_factor_is_enforced():
                # The second factor is a web-session step; the API cannot ask
                # for it. Handing out tokens on the password alone would
                # bypass it, so password login is refused while it is on:
                # before the password is looked at, so that the answer does
                # not say whether it was right.
                return Response(
                    {
                        "error": _(
                            "Two-factor authentication is enabled; "
                            "password sign-in is not available through the API."
                        )
                    },
                    status=403,
                )
            # Pass `request`: django-axes needs it to attribute the attempt to
            # a client and enforce the lockout. Without it the API login is
            # exempt from the brute-force protection the HTML login has --
            # and axes raises rather than silently allowing it.
            user = authenticate(request, username=username, password=password)
            if user:
                employee = user.employee_get
                if employee is None or not employee.is_active:
                    # An archived employee has left; the web login refuses them and
                    # the API must too, or an offboarded manager keeps mobile access.
                    return Response({"error": _("Invalid credentials")}, status=401)
                refresh = RefreshToken.for_user(user)
                start_session(refresh)
                face_detection = False
                face_detection_image = None
                geo_fencing = False
                company_id = None
                # Each of these is optional configuration: get_company() can
                # return None, the face_detection and geo_fencing reverse
                # one-to-ones need not exist, and an ImageField with no file
                # raises on .url. Narrowed from bare excepts so a genuine
                # failure in this block is logged instead of silently
                # degrading the login response.
                company = employee.get_company()
                if company is not None:
                    company_id = company.id
                    try:
                        face_detection = company.face_detection.start
                    except (ObjectDoesNotExist, AttributeError):
                        pass
                    # the company's own fence, else the global one
                    from attendance.methods.punch_restrictions import (
                        location_required_on_mobile,
                        location_sites,
                    )
                    from geofencing.models import GeoFencing

                    fence = GeoFencing.for_company(company)
                    # also true for an employee that one of the company's locations restricts, not only the
                    # default fence, so a client that reads this flag still sends the position
                    geo_fencing = bool(fence and fence.start) or bool(
                        location_sites(employee, company)
                        and location_required_on_mobile(employee, company)
                    )
                try:
                    face_detection_image = employee.face_detection.image.url
                except (ObjectDoesNotExist, AttributeError, ValueError):
                    pass
                result = {
                    "employee": GetEmployeeSerializer(employee).data,
                    "access": str(refresh.access_token),
                    # Previously minted and thrown away, which left clients
                    # with a 60-minute session and no way to extend it.
                    "refresh": str(refresh),
                    # Role, permission set and feature manifest in the login
                    # response so the client can paint its navigation on the
                    # first frame rather than after a dozen permission probes.
                    "capabilities": build_capabilities(user),
                    "face_detection": face_detection,
                    "face_detection_image": face_detection_image,
                    "geo_fencing": geo_fencing,
                    "company_id": company_id,
                }
                if getattr(user, "is_new_employee", False):
                    # The web forces a password change before anything else;
                    # tell the client so it can do the same.
                    result["password_change_required"] = True
                return Response(result, status=200)
            else:
                # A locked-out caller must be told so, not handed another 401.
                # AxesStandaloneBackend returns None rather than raising, so
                # without this check axes counts the failures but never blocks
                # -- the API would keep accepting guesses past the limit while
                # the HTML login stops at five.
                if AxesProxyHandler.is_locked(
                    request, credentials={"username": username}
                ):
                    return Response(
                        {
                            "error": _(
                                "Too many failed login attempts. Try again later."
                            )
                        },
                        status=429,
                    )
                return Response({"error": _("Invalid credentials")}, status=401)
        else:
            return Response(
                {"error": _("Please provide Username and Password")}, status=400
            )


class PasswordResetAPIView(APIView):
    """
    Allows an authenticated employee to change their own password.

    GET  — returns the fields required for the reset form.
    POST — verifies the old password and saves the new one.
    """

    permission_classes = [IsAuthenticated]
    throttle_scope = "login"

    def get(self, _request):
        return Response(
            {"fields": ["old_password", "new_password", "confirm_password"]},
            status=200,
        )

    def post(self, request):
        serializer = PasswordResetSerializer(
            data=request.data, context={"request": request}
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=400)

        user = request.user
        user.set_password(serializer.validated_data["new_password"])
        user.is_new_employee = False
        user.save()
        return Response({"message": _("Password updated successfully.")}, status=200)


class RevocationAwareTokenRefreshSerializer(TokenRefreshSerializer):
    """
    Refuse a refresh token that was issued before the password changed.

    ``CHECK_REVOKE_TOKEN`` is enforced in exactly one place upstream:
    ``JWTAuthentication.get_user()``, which runs only when an *access* token
    authenticates a request. ``TokenRefreshSerializer.validate()`` checks the
    signature, the expiry and ``USER_AUTHENTICATION_RULE`` -- and never looks
    at the revoke claim. So a refresh token survived the password change that
    was supposed to end the session, and because rotation mints a replacement
    on every call it could be renewed indefinitely for the full refresh
    lifetime.

    Verified before this fix: refresh after a password change returned 200 and
    a fresh token pair; the access token it issued was then rejected with 401,
    because ``access_token`` copies the stale hash across. So the practical
    effect was a session that could not be used but also could not be killed
    -- and the safety of the whole 30-day window rested on one setting staying
    on, and on nothing ever using ``JWTStatelessUserAuthentication``, which
    skips the check by design.

    Checked here rather than left to the access token so that a password reset
    means what it says: the credential stops working at the point it is
    presented.
    """

    def validate(self, attrs):
        refresh = self.token_class(attrs["refresh"])
        user_id = refresh.payload.get(jwt_settings.USER_ID_CLAIM)
        user = (
            get_user_model()
            .objects.filter(**{jwt_settings.USER_ID_FIELD: user_id})
            .first()
        )
        if jwt_settings.CHECK_REVOKE_TOKEN:
            if user is None or refresh.payload.get(
                jwt_settings.REVOKE_TOKEN_CLAIM
            ) != get_md5_hash_password(user.password):
                raise AuthenticationFailed(
                    _("The user's password has been changed."),
                    code="password_changed",
                )
        # The same two refusals an access token meets (see
        # horilla_api/authentication.py): no new tokens for a session that
        # was signed out, nor for an employee who was archived.
        if session_ended(refresh):
            raise InvalidToken(_("This session was signed out."))
        employee = getattr(user, "employee_get", None)
        if employee is not None and not employee.is_active:
            raise AuthenticationFailed(
                _("Account is not active."), code="no_active_account"
            )
        return super().validate(attrs)


class TokenRefreshAPIView(TokenRefreshView):
    """
    Exchange a refresh token for a new access token.

    ROTATE_REFRESH_TOKENS is on, so the response also carries a replacement
    refresh token and the one just spent is blacklisted -- clients must store
    the new one.

    Throttled under the "login" scope because this endpoint mints access
    tokens: unthrottled, a leaked refresh token is an unmetered token factory.
    """

    serializer_class = RevocationAwareTokenRefreshSerializer
    throttle_scope = "login"


class SessionEndingBlacklistSerializer(TokenBlacklistSerializer):
    def validate(self, attrs):
        # Any correctly signed refresh token that has not expired ends its
        # session, also one that was exchanged already: when a copy of the
        # token was exchanged by somebody else, the owner still holds the
        # older one, and signing out with it must end what the copy started.
        # A forged or expired token raises here and ends nothing.
        try:
            refresh = SignedRefreshToken(attrs["refresh"])
        except TokenError as error:
            raise InvalidToken(error.args[0]) from error
        user = (
            get_user_model()
            .objects.filter(
                **{
                    jwt_settings.USER_ID_FIELD: refresh.payload.get(
                        jwt_settings.USER_ID_CLAIM
                    )
                }
            )
            .first()
        )
        end_session(refresh, user)
        return {}


class LogoutAPIView(TokenBlacklistView):
    """
    Sign out: the refresh token can no longer be exchanged, and the access
    tokens of the same sign-in stop working at once (horilla_api/sessions.py).

    Other sign-ins of the same person, on other devices, go on. To end them
    all, change the password (CHECK_REVOKE_TOKEN). An access token issued
    before sessions were marked carries no session and still runs until it
    expires, at most ACCESS_TOKEN_LIFETIME.
    """

    serializer_class = SessionEndingBlacklistSerializer
    throttle_scope = "login"
