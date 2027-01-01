from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth.decorators import permission_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from rest_framework import serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from base.models import Company
from facedetection.forms import FaceDetectionSetupForm
from horilla.decorators import company_setting, hx_request_required, login_required
from horilla.decorators import permission_required as page_permission_required
from horilla.http.response import HorillaRedirect

from . import services
from .engine import FaceEngineBusy, FaceEngineUnavailable, get_engine
from .models import FaceChallenge, FaceDetection, FaceRegistrationRequest
from .serializers import *


class FaceDetectionConfigAPIView(APIView):
    """The company's face policy: anyone signed in may read it, only those with the permission may change it."""

    permission_classes = [IsAuthenticated]

    def get_company(self, request):
        try:
            return request.user.employee_get.get_company()
        except Exception as e:
            raise serializers.ValidationError(e)

    def get_facedetection(self, request):
        company = self.get_company(request)
        try:
            return FaceDetection.objects.get_or_create(company_id=company)
        except Exception as e:
            raise serializers.ValidationError(e)

    def get(self, request):
        serializer = FaceDetectionSerializer(self.get_facedetection(request)[0])
        return Response(serializer.data, status=status.HTTP_200_OK)

    @method_decorator(
        permission_required("facedetection.add_facedetection", raise_exception=True),
        name="dispatch",
    )
    def post(self, request):
        serializer = FaceDetectionSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save(company_id=self.get_company(request))
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(
        permission_required("facedetection.change_facedetection", raise_exception=True),
        name="dispatch",
    )
    def put(self, request):
        serializer = FaceDetectionSerializer(
            self.get_facedetection(request)[0], data=request.data, partial=True
        )
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(
        permission_required("facedetection.delete_facedetection", raise_exception=True),
        name="dispatch",
    )
    def delete(self, request):
        self.get_facedetection(request)[0].delete()
        return Response(
            {"message": "Facedetection deleted successfully"}, status=status.HTTP_200_OK
        )


def refusal(error):
    """A ``FaceError`` as the response every face endpoint gives."""
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if error.code == "engine_unavailable"
        else status.HTTP_400_BAD_REQUEST
    )
    return Response({"error": error.message, "code": error.code}, status=code)


class FaceAPIView(APIView):
    """Base for the face endpoints: a signed-in employee, and the face policy on for their company."""

    permission_classes = [IsAuthenticated]

    @method_decorator(csrf_exempt)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def employee(self, request):
        employee = getattr(request.user, "employee_get", None)
        if employee is None:
            raise serializers.ValidationError(_("No Employee Record For This Account."))
        return employee


class FaceStatusAPIView(FaceAPIView):
    """Where the signed-in employee stands: policy, registration status, what they may do next."""

    def get(self, request):
        return Response(services.mobile_block(self.employee(request)))


class FaceChallengeAPIView(FaceAPIView):
    """A one-time prompt for the live check; ``?purpose=register`` or ``punch`` (default)."""

    def get(self, request):
        employee = self.employee(request)
        purpose = request.query_params.get("purpose", FaceChallenge.PUNCH)
        if purpose not in (FaceChallenge.PUNCH, FaceChallenge.REGISTER):
            return Response(
                {"error": _("Unknown Purpose.")}, status=status.HTTP_400_BAD_REQUEST
            )
        challenge = services.issue_challenge(employee, purpose)
        return Response(
            {
                "challenge": challenge.token,
                "action": challenge.action,
                "expires_in": services.CHALLENGE_MINUTES * 60,
                "side_face": (
                    services.side_face_required(employee)
                    if purpose == FaceChallenge.PUNCH
                    else True
                ),
            }
        )


class EmployeeFaceDetectionGetPostAPIView(FaceAPIView):
    """
    Register the signed-in employee's face. ``POST`` multipart: ``image`` (facing the camera), ``image_turn``
    (head turned), optionally ``image_turn_other`` (head turned the other way), ``challenge`` from ``challenge/``
    and, when a manager authorized it on this device, ``grant``. Under manager-assisted authorization the scan comes
    first: it answers 202 with ``pending_verification`` and a manager then verifies it (``registration/authorize/``).
    """

    def get(self, request):
        return Response(services.mobile_block(self.employee(request)))

    def post(self, request):
        employee = self.employee(request)
        try:
            result = services.register(
                employee,
                request.FILES.get("image"),
                request.FILES.get("image_turn"),
                request.data.get("challenge"),
                grant_token=request.data.get("grant"),
                turned_other=request.FILES.get("image_turn_other"),
                hold=True,
            )
        except services.FaceError as error:
            return refusal(error)
        if isinstance(result, FaceRegistrationRequest):
            # manager-assisted: the scan is good and waits for a manager to verify it
            return Response(
                services.mobile_block(employee), status=status.HTTP_202_ACCEPTED
            )
        return Response(services.mobile_block(employee), status=status.HTTP_201_CREATED)

    def delete(self, request):
        """Remove your own face; only when no authorization is needed to register again."""
        employee = self.employee(request)
        if services.authorization_required(employee) and not services.is_admin(
            employee
        ):
            return Response(
                {
                    "error": _("A Manager Or Admin Must Remove Your Face."),
                    "code": "authorization_required",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        services.revoke(employee, employee)
        return Response(services.mobile_block(employee))


class FaceProbeAPIView(FaceAPIView):
    """
    On-screen guidance for the live check when the phone cannot find faces itself. ``POST`` a raw grey frame as the
    body with ``w``, ``h`` (its size) and ``rot`` (clockwise turn that makes it upright) in the query. Answers
    where the face is and how far the head is turned; nothing is stored and nothing here is a security check.
    """

    MAX_SIDE = 1280

    def post(self, request):
        employee = self.employee(request)
        row = services.company_policy(employee)
        if row is None or not row.start:
            return Response(
                {"error": _("Face Detection Is Not Turned On."), "code": "disabled"},
                status=400,
            )
        if not services.may_guide(employee):
            return Response(
                {
                    "error": _("Too Many Frames. Wait A Minute And Try Again."),
                    "code": "face_too_many",
                },
                status=429,
            )
        try:
            width = int(request.query_params.get("w", ""))
            height = int(request.query_params.get("h", ""))
            rotation = int(request.query_params.get("rot", "0"))
        except ValueError:
            return Response(
                {"error": _("Invalid Frame."), "code": "face_invalid"}, status=400
            )
        body = request.body
        if (
            not (16 <= width <= self.MAX_SIDE and 16 <= height <= self.MAX_SIDE)
            or len(body) != width * height
        ):
            return Response(
                {"error": _("Invalid Frame."), "code": "face_invalid"}, status=400
            )
        try:
            found = get_engine().probe(body, width, height, rotation % 360 // 90 * 90)
        except FaceEngineUnavailable:
            return Response(
                {
                    "error": _("Face Matching Is Not Available On The Server."),
                    "code": "engine_unavailable",
                },
                status=503,
            )
        except FaceEngineBusy:
            return Response(
                {"error": _("The Server Is Busy. Try The Next Frame."), "code": "busy"},
                status=503,
            )
        return Response(
            {
                "faces": found.faces,
                "size": round(found.size, 3),
                "x": round(found.x, 3),
                "y": round(found.y, 3),
                "yaw": found.yaw,
                "rotation": found.rotation,
            }
        )


class RegistrationRequestAPIView(FaceAPIView):
    """Ask a manager to let you register your face (approval-request method)."""

    def post(self, request):
        employee = self.employee(request)
        try:
            services.request_registration(employee)
        except services.FaceError as error:
            return refusal(error)
        return Response(services.mobile_block(employee), status=status.HTTP_201_CREATED)


def _assisted_policy(employee):
    """The company policy when manager-assisted authorization is in use for ``employee``, else None."""
    row = services.company_policy(employee)
    if row is None or not (
        row.start
        and row.require_authorization
        and row.authorization_method == FaceDetection.ASSISTED
    ):
        return None
    return row


def _manager_by_username(username):
    """The employee behind a manager's username, or None."""
    from django.contrib.auth import get_user_model

    user = (
        get_user_model()
        .objects.filter(username__iexact=(username or "").strip(), is_active=True)
        .first()
    )
    return getattr(user, "employee_get", None) if user else None


def _held_scan(employee, request):
    """The scan the manager is verifying (``request_id``), None when none was named; raises when it is gone."""
    request_id = request.data.get("request_id")
    if not request_id:
        return None
    held = services.scanned_request(employee, request_id)
    if held is None:
        raise services.FaceError(
            "pending_expired", str(_("This Face Scan Has Expired. Please Scan Again."))
        )
    return held


def _authorized(manager, employee, held, token_or_face):
    """The answer after a manager's proof was accepted: the registration is done, or a grant is handed over."""
    if held is not None:
        body = services.mobile_block(employee)
        body.update({"registered": True, "manager": str(manager)})
        return Response(body, status=status.HTTP_201_CREATED)
    return Response(
        {
            "grant": token_or_face,
            "expires_in": services.GRANT_MINUTES * 60,
            "manager": str(manager),
        }
    )


class RegistrationAuthorizeChallengeAPIView(FaceAPIView):
    """
    Manager-assisted, by face, step one: ``POST {username}`` gives a one-time prompt for that manager's live check.
    Only handed out when that manager may authorize this employee and has a face registered.
    """

    def post(self, request):
        employee = self.employee(request)
        row = _assisted_policy(employee)
        if row is None or not row.authorize_with_face:
            return Response(
                {
                    "error": _("Face Authorization Is Not Used Here."),
                    "code": "not_needed",
                },
                status=400,
            )
        manager = _manager_by_username(request.data.get("username"))
        if manager is None or not services.can_authorize(manager, employee):
            return Response(
                {
                    "error": _("That Manager Cannot Authorize You."),
                    "code": "not_allowed",
                },
                status=403,
            )
        if not services.template_valid(getattr(manager, "face_detection", None)):
            return Response(
                {
                    "error": _(
                        "This Manager Has Not Registered A Face. Use The Password Instead."
                    ),
                    "code": "face_not_registered",
                },
                status=400,
            )
        challenge = services.issue_challenge(manager, FaceChallenge.AUTHORIZE)
        return Response(
            {
                "challenge": challenge.token,
                "expires_in": services.CHALLENGE_MINUTES * 60,
            }
        )


class RegistrationAuthorizeAPIView(FaceAPIView):
    """
    Manager-assisted: a manager proves who they are on the employee's device, by password
    (``POST {username, password}``) or by their own face (multipart ``username``, ``face_image``,
    ``face_image_turn``, ``challenge``). Neither is kept. With ``request_id`` (the scan waiting for verification)
    the registration is finished and the new status comes back; without it, a one-time grant for the employee.
    """

    # a password can be tried here, so it has the limit of the sign-in
    throttle_scope = "login"

    def post(self, request):
        employee = self.employee(request)
        row = _assisted_policy(employee)
        if row is None:
            return Response(
                {
                    "error": _("Manager Authorization Is Not Used Here."),
                    "code": "not_needed",
                },
                status=400,
            )
        username = request.data.get("username")
        if request.FILES.get("face_image") is not None:
            return self._by_face(request, employee, username)
        if not row.authorize_with_password:
            return Response(
                {
                    "error": _("Use The Manager's Face To Authorize."),
                    "code": "password_not_allowed",
                },
                status=400,
            )
        password = request.data.get("password")
        if not username or not password:
            return Response(
                {
                    "error": _("Enter The Manager's Username And Password."),
                    "code": "credentials_required",
                },
                status=400,
            )
        manager_user = authenticate(
            request=request._request, username=username, password=password
        )
        manager = getattr(manager_user, "employee_get", None) if manager_user else None
        # one answer for both: whether a password is right is told to nobody but a manager of this employee
        if manager is None or not services.can_authorize(manager, employee):
            return Response(
                {
                    "error": _(
                        "The Sign-In Details Are Not Correct, Or This Person Cannot Authorize You."
                    ),
                    "code": "invalid_credentials",
                },
                status=403,
            )
        try:
            held = _held_scan(employee, request)
            result = services.complete_authorization(
                manager, employee, "password", held
            )
        except services.FaceError as error:
            return Response(
                {"error": error.message, "code": error.code},
                status=status.HTTP_403_FORBIDDEN,
            )
        return _authorized(manager, employee, held, result)

    def _by_face(self, request, employee, username):
        manager = _manager_by_username(username)
        if manager is None:
            return Response(
                {
                    "error": _("That Manager Cannot Authorize You."),
                    "code": "not_allowed",
                },
                status=403,
            )
        try:
            held = _held_scan(employee, request)
            result = services.authorize_with_face(
                manager,
                employee,
                request.FILES.get("face_image"),
                request.FILES.get("face_image_turn"),
                request.data.get("challenge"),
                held=held,
            )
        except services.FaceError as error:
            return refusal(error)
        return _authorized(manager, employee, held, result)


class RegistrationPendingAPIView(FaceAPIView):
    """Requests waiting for the signed-in manager or admin."""

    def get(self, request):
        employee = self.employee(request)
        if not services.approval_allowed(employee, services.MOBILE):
            return Response({"results": [], "approve_on_mobile": False})
        rows = [
            {
                "id": item.id,
                "employee_id": item.employee_id_id,
                "employee": str(item.employee_id),
                "requested_at": item.requested_at,
                "has_photo": bool(item.image),
            }
            for item in services.pending_requests_for(employee)
        ]
        return Response({"results": rows})


class RegistrationPhotoAPIView(FaceAPIView):
    """The face photo a request carries, for the manager or admin who decides it; never anyone else."""

    def get(self, request, pk):
        from django.http import FileResponse, Http404

        item = get_object_or_404(FaceRegistrationRequest, pk=pk)
        image = services.submitted_photo(self.employee(request), item)
        if image is None:
            raise Http404
        response = FileResponse(image.open("rb"), content_type="image/jpeg")
        response["Cache-Control"] = "private, no-store"
        return response


class RegistrationDecideAPIView(FaceAPIView):
    """Approve or reject a request: ``POST {approve: true|false, note}``."""

    def post(self, request, pk):
        employee = self.employee(request)
        item = get_object_or_404(FaceRegistrationRequest, pk=pk)
        approve = str(request.data.get("approve", "")).lower() in ("1", "true", "yes")
        try:
            services.decide_request(
                employee,
                item,
                approve,
                note=str(request.data.get("note", "")),
                channel=services.MOBILE,
            )
        except services.FaceError as error:
            return Response(
                {"error": error.message, "code": error.code},
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response({"id": item.id, "status": item.status})


def get_company(request):
    try:
        selected_company = request.session.get("selected_company")
        if selected_company == "all":
            return None
        company = Company.objects.get(id=selected_company)
        return company
    except Exception as e:
        raise serializers.ValidationError(e)


def get_facedetection(request):
    company = get_company(request)
    try:
        location = FaceDetection.objects.get(company_id=company)
        return location
    except Exception as e:
        raise serializers.ValidationError(e)


@login_required
@page_permission_required("facedetection.change_facedetection")
@hx_request_required
@company_setting
def face_detection_config(request):
    try:
        form = FaceDetectionSetupForm(instance=get_facedetection(request))
    except:
        form = FaceDetectionSetupForm()

    if request.method == "POST":
        try:
            form = FaceDetectionSetupForm(
                request.POST, instance=get_facedetection(request)
            )
        except:
            form = FaceDetectionSetupForm(request.POST)
        if form.is_valid():
            facedetection = form.save(
                commit=False,
            )
            facedetection.company_id = get_company(request)
            facedetection.save()
            messages.success(request, _("facedetection config created successfully."))
        else:
            messages.info(request, _("Not valid"))
    return render(request, "face_config.html", {"form": form})


@login_required
@page_permission_required("facedetection.add_facedetection")
@company_setting
def enable_disable_face_detection(request):
    """
    Enables or disables the face detection feature for the active company,
    mirroring the Track Late Come & Early Out enable/disable workflow.
    """
    if request.method == "POST":
        selected_company = request.session.get("selected_company")
        company = None
        if selected_company and selected_company != "all":
            company = Company.objects.filter(id=selected_company).first()
        instance, _created = FaceDetection.objects.get_or_create(company_id=company)
        instance.start = bool(request.POST.get("start"))
        instance.save()
        message = _("enabled") if instance.start else _("disabled")
        messages.success(request, _("Face detection {} successfully").format(message))
    return HorillaRedirect(request)
