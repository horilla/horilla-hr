import logging
from datetime import date, datetime, timedelta, timezone

from django import template
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.db.models import Case, CharField, F, Value, When
from django.http import QueryDict
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from attendance.methods.location import extract_location_from_data, gps_denial_message
from attendance.methods.utils import clock_in_day
from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceOverTime,
    EmployeeShiftDay,
    PunchLog,
)
from attendance.templatetags.attendancefilters import is_clocked_in
from attendance.views.clock_in_out import *
from attendance.views.clock_in_out import (
    clock_out,
    log_punch,
    pair_after,
    pairing_enabled,
)
from attendance.views.dashboard import (
    find_expected_attendances,
    find_late_come,
    find_on_time,
)
from attendance.views.views import *
from base.backends import ConfiguredEmailBackend
from base.methods import generate_pdf, sanitize_mail_template_body
from base.models import HorillaMailTemplate
from base.views import is_reportingmanger
from employee.filters import EmployeeFilter
from horilla.decorators import can_act_on_employee
from horilla_api.api_methods.base.pagination import HorillaPageNumberPagination

from ...api_decorators.base.decorators import (
    approver_permission_required,
    manager_or_owner_permission_required,
    manager_permission_required,
    permission_required,
)
from ...api_methods.base.methods import groupby_queryset, permission_based_queryset
from ...api_serializers.attendance.serializers import (
    AttendanceActivitySerializer,
    AttendanceLateComeEarlyOutSerializer,
    AttendanceOverTimeSerializer,
    AttendanceRequestSerializer,
    AttendanceSerializer,
    MailTemplateSerializer,
    UserAttendanceDetailedSerializer,
    UserAttendanceListSerializer,
)

# Create your views here.


logger = logging.getLogger(__name__)


def api_place(request, employee):
    """Where a mobile punch was made: the geotag the app sent, and the geofence it is inside, if any."""
    from attendance.methods.punch_restrictions import punch_place

    try:
        return punch_place(
            employee, request.data.get("latitude"), request.data.get("longitude")
        )
    except Exception:
        logger.exception(
            "Could not read the place of a mobile punch for employee %s",
            getattr(employee, "pk", None),
        )
        return None


def geofence_denial(request, clock_out=False):
    """
    Return a denial ``Response`` when the caller's company restricts where punches may come from and the
    caller does not meet it, or ``None`` when the punch may proceed.

    What is checked, and how the checks combine, is decided in ``attendance.methods.punch_restrictions``,
    the same place the web views ask. For a company with only the original fence the answers are the
    ones this endpoint always gave: ``None`` inside it, a 400 outside it, a 400 with the serializer's errors
    for a missing or malformed coordinate. The network list is checked here only for a treatment that
    switches that on.

    Fails **closed**. This block previously sat inside a bare ``except: pass``, so a missing company, an
    absent relation or a geopy timeout silently allowed the punch -- precisely the case the restriction
    exists to stop. A restriction that is on but cannot be evaluated denies instead.

    A caller with no employee record, or an employee with no company, has nothing to be restricted by and
    the punch proceeds: nothing downstream could attribute it anyway.
    """
    from attendance.methods.punch_restrictions import (
        MOBILE,
        NEITHER,
        NETWORK,
        OUTSIDE,
        UNVERIFIED,
        evaluate_punch,
    )
    from geofencing.serializers import EmployeeLocationSerializer
    from horilla.client_ip import client_ip

    employee = getattr(request.user, "employee_get", None)
    if employee is None:
        return None
    company = employee.get_company()
    if company is None:
        return None

    try:
        decision = evaluate_punch(
            employee,
            fence_company=company,
            ip_company=company,
            latitude=request.data.get("latitude"),
            longitude=request.data.get("longitude"),
            ip=lambda: client_ip(request),
            channel=MOBILE,
            clock_out=clock_out,
        )
    except Exception:
        logger.exception(
            "Punch restriction check failed for employee %s; denying the punch",
            getattr(request.user, "id", None),
        )
        return Response(
            {"error": _("Could not verify your location. Please try again.")},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    if decision.allowed:
        return None
    if decision.reason == OUTSIDE:
        return Response(
            {"message": "Outside the geofence"}, status=status.HTTP_400_BAD_REQUEST
        )
    if decision.reason == UNVERIFIED:
        serializer = EmployeeLocationSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        # well-formed but not a place on the globe: unverifiable, as it was when the distance maths raised
        return Response(
            {"error": _("Could not verify your location. Please try again.")},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if decision.reason == NETWORK:
        return Response(
            {"message": _("Your current network is not authorized.")},
            status=status.HTTP_400_BAD_REQUEST,
        )
    # NEITHER, or any reason a later change adds: refuse rather than guess
    return Response(
        {
            "message": _(
                "You are not at a permitted work location or on an authorized network."
            )
        },
        status=status.HTTP_400_BAD_REQUEST,
    )


def _payload_employee(data):
    """The Employee named by ``employee_id`` in a request payload, or None."""
    from employee.models import Employee

    employee_id = data.get("employee_id") if hasattr(data, "get") else None
    try:
        return Employee.objects.filter(pk=int(employee_id)).first()
    except (TypeError, ValueError, OverflowError):
        return None


def face_denial(request):
    """
    Return a denial ``Response`` when the caller has to verify their face and has not, or ``None`` when the
    punch may proceed. Decided by ``facedetection.services``; fails closed like the location check.
    """
    from django.apps import apps

    if not apps.is_installed("facedetection"):
        return None
    from facedetection import services

    employee = getattr(request.user, "employee_get", None)
    if employee is None:
        return None
    try:
        if not services.face_required_for(employee, services.MOBILE):
            return None
        files = request.FILES
        services.verify_punch(
            employee,
            files.get("face_image"),
            files.get("face_image_turn"),
            request.data.get("face_challenge"),
        )
    except services.FaceError as error:
        code = (
            status.HTTP_503_SERVICE_UNAVAILABLE
            if error.code == "engine_unavailable"
            else status.HTTP_400_BAD_REQUEST
        )
        return Response(
            {"message": error.message, "error": error.message, "code": error.code},
            status=code,
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception(
            "Face check failed for user %s; denying the punch",
            getattr(request.user, "id", None),
        )
        return Response(
            {
                "error": _("Could not verify your face. Please try again."),
                "code": "face_error",
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return None


def query_dict(data):
    query_dict = QueryDict("", mutable=True)
    for key, value in data.items():
        if isinstance(value, list):
            for item in value:
                query_dict.appendlist(key, item)
        else:
            query_dict.update({key: value})
    return query_dict


class ClockInAPIView(APIView):
    """
    Allows authenticated employees to clock in, determining the correct shift and attendance date, including handling night shifts.

    Methods:
        post(request): Processes and records the clock-in time.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not is_clocked_in(request.user):
            denial = geofence_denial(request)
            if denial is None:
                denial = face_denial(request)
            if denial is not None:
                return denial
            employee, work_info = employee_exists(request)
            company = employee.get_company() if employee else None
            gps_denial = gps_denial_message(request, company, "Check-In")
            if gps_denial:
                return Response(
                    {"error": gps_denial}, status=status.HTTP_400_BAD_REQUEST
                )
            try:
                location_data = extract_location_from_data(
                    request.data, company=company, resolve_address=False
                )
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            datetime_now = datetime.now()
            if request.__dict__.get("datetime"):
                datetime_now = request.datetime
            if employee and work_info is not None and not pairing_enabled():
                # the punch is kept and paired live, as on the web button
                if not PunchLog.repeated(employee, PunchLog.IN):
                    punch = log_punch(
                        employee,
                        datetime_now,
                        PunchLog.IN,
                        "api",
                        api_place(request, employee),
                        location_data=location_data,
                    )
                    pair_after(request, employee, punch)
                return Response({"message": "Clocked-In"}, status=200)
            if employee and work_info is not None:
                date_today = date.today()
                if request.__dict__.get("date"):
                    date_today = request.date
                now = datetime.now().strftime("%H:%M")
                if request.__dict__.get("time"):
                    now = request.time.strftime("%H:%M")
                punch_day = clock_in_day(employee, work_info, date_today, now)
                try:
                    clock_in_attendance_and_activity(
                        employee=employee,
                        date_today=date_today,
                        attendance_date=punch_day["attendance_date"],
                        day=punch_day["day"],
                        now=now,
                        shift=punch_day["shift"],
                        minimum_hour=punch_day["minimum_hour"],
                        start_time=punch_day["start_time_sec"],
                        end_time=punch_day["end_time_sec"],
                        in_datetime=datetime_now,
                        source="api",
                        place=api_place(request, employee),
                        location_data=location_data,
                    )
                except ValidationError as exc:
                    detail = (
                        exc.message_dict
                        if hasattr(exc, "message_dict")
                        else exc.messages
                    )
                    return Response(
                        {"error": detail}, status=status.HTTP_400_BAD_REQUEST
                    )
                return Response({"message": "Clocked-In"}, status=200)
            return Response(
                {
                    "error": _(
                        "You Don't have work information filled or your employee detail neither entered "
                    )
                }
            )
        return Response({"message": "Already clocked-in"}, status=400)


class ClockOutAPIView(APIView):
    """
    Allows authenticated employees to clock out, updating the latest attendance record and handling early outs.

    Methods:
        post(request): Records the clock-out time.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        denial = geofence_denial(request, clock_out=True)
        if denial is None and is_clocked_in(request.user):
            denial = face_denial(request)
        if denial is not None:
            return denial
        if is_clocked_in(request.user):
            employee = getattr(request.user, "employee_get", None)
            company = employee.get_company() if employee else None
            gps_denial = gps_denial_message(request, company, "Check-Out")
            if gps_denial:
                return Response(
                    {"error": gps_denial}, status=status.HTTP_400_BAD_REQUEST
                )
            try:
                location_data = extract_location_from_data(
                    request.data, company=company, resolve_address=False
                )
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            current_date = date.today()
            current_time = datetime.now().time()
            current_datetime = datetime.now()

            try:
                req = Request(
                    user=request.user,
                    date=current_date,
                    time=current_time,
                    datetime=current_datetime,
                    source="api",
                    place=api_place(request, request.user.employee_get),
                )
                req.location_data = location_data
                clock_out(req)
                return Response({"message": "Clocked-Out"}, status=200)

            except ValidationError as exc:
                detail = (
                    exc.message_dict if hasattr(exc, "message_dict") else exc.messages
                )
                return Response({"error": detail}, status=status.HTTP_400_BAD_REQUEST)
            except Exception as error:
                logger.error("Got an error in clock_out: %s", error)
            # return Response({"message": "Clocked-Out"}, status=200)
        return Response({"message": "Already clocked-out"}, status=400)


class AttendanceView(APIView):
    """
    Handles CRUD operations for attendance records.

    Methods:
        get_queryset(request, type): Returns filtered attendance records.
        get(request, pk=None, type=None): Retrieves a specific record or a list of records.
        post(request): Creates a new attendance record.
        put(request, pk): Updates an existing attendance record.
        delete(request, pk): Deletes an attendance record and adjusts related overtime if needed.
    """

    permission_classes = [IsAuthenticated]
    filterset_class = AttendanceFilters
    queryset = Attendance.objects.none()  # For drf-yasg schema generation

    def get_queryset(self, request=None, type=None):
        # Handle schema generation for DRF-YASG
        if getattr(self, "swagger_fake_view", False) or request is None:
            return Attendance.objects.none()
        if type == "ot":
            condition = AttendanceValidationCondition.objects.first()
            minot = strtime_seconds("00:30")
            if condition is not None:
                minot = strtime_seconds(condition.minimum_overtime_to_approve)
                queryset = Attendance.objects.filter(
                    overtime_second__gte=minot,
                    attendance_validated=True,
                )

        elif type == "validated":
            queryset = Attendance.objects.filter(attendance_validated=True)
        elif type == "non-validated":
            queryset = Attendance.objects.filter(attendance_validated=False)
        else:
            queryset = Attendance.objects.all()
        user = request.user
        # checking user level permissions
        perm = "attendance.view_attendance"
        queryset = permission_based_queryset(user, perm, queryset, user_obj=True)
        return queryset

    def get(self, request, pk=None, type=None):
        # individual object workflow
        if pk:
            attendance = get_object_or_404(Attendance, pk=pk)
            scoped = permission_based_queryset(
                request.user,
                "attendance.view_attendance",
                Attendance.objects.filter(pk=pk),
                user_obj=True,
            )
            if not scoped.exists():
                return Response(
                    {
                        "error": _(
                            "You do not have permission to view this attendance record."
                        )
                    },
                    status=403,
                )
            serializer = AttendanceSerializer(instance=attendance)
            return Response(serializer.data, status=200)
        # permission based querysete
        attendances = self.get_queryset(request, type)
        # filtering queryset
        attendances_filter_queryset = self.filterset_class(
            request.GET, queryset=attendances
        ).qs
        field_name = request.GET.get("groupby_field", None)
        if field_name:
            url = request.build_absolute_uri()
            return groupby_queryset(
                request, url, field_name, attendances_filter_queryset
            )
        # pagination workflow
        paginater = HorillaPageNumberPagination()
        page = paginater.paginate_queryset(attendances_filter_queryset, request)
        serializer = AttendanceSerializer(page, many=True)
        return paginater.get_paginated_response(serializer.data)

    @manager_permission_required("attendance.add_attendance")
    def post(self, request):
        # manager_permission_required only asks whether the caller manages
        # anybody; the employee named in the payload must be one the caller
        # may act on (holds the permission, or is that employee's reporting
        # manager; never themselves through the manager route).
        target = _payload_employee(request.data)
        if not can_act_on_employee(request.user, target, "attendance.add_attendance"):
            return Response(
                {"error": _("You do not have permission to perform this action.")},
                status=status.HTTP_403_FORBIDDEN,
            )
        data = request.data.copy()
        # Validation and overtime approval are separate, audited actions. A
        # caller without the change permission creates the record unvalidated
        # and uses the validate / approve routes for those steps.
        if not request.user.has_perm("attendance.change_attendance"):
            data["attendance_validated"] = False
            data["attendance_overtime_approve"] = False
        serializer = AttendanceSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=200)
        employee_id = request.data.get("employee_id")
        attendance_date = request.data.get("attendance_date", date.today())
        if Attendance.objects.filter(
            employee_id=employee_id, attendance_date=attendance_date
        ).exists():
            return Response(
                {
                    "error": [
                        _(
                            "Attendance for this employee on the current date already exists."
                        )
                    ]
                },
                status=400,
            )
        return Response(serializer.errors, status=400)

    @method_decorator(permission_required("attendance.change_attendance"))
    def put(self, request, pk):
        try:
            attendance = Attendance.objects.get(id=pk)
        except Attendance.DoesNotExist:
            return Response({"detail": _("Attendance record not found.")}, status=404)

        serializer = AttendanceSerializer(instance=attendance, data=request.data)

        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=200)

        # Customize error message for unique constraint
        serializer_errors = serializer.errors
        if "non_field_errors" in serializer.errors:
            unique_error_msg = (
                "The fields employee_id, attendance_date must make a unique set."
            )
            if unique_error_msg in serializer.errors["non_field_errors"]:
                serializer_errors = {
                    "non_field_errors": [
                        "The employee already has attendance on this date."
                    ]
                }
        return Response(serializer_errors, status=400)

    @method_decorator(permission_required("attendance.delete_attendance"))
    def delete(self, request, pk):
        attendance = Attendance.objects.get(id=pk)
        month = attendance.attendance_date
        month = month.strftime("%B").lower()
        overtime = attendance.employee_id.employee_overtime.filter(month=month).last()
        if overtime is not None:
            if attendance.attendance_overtime_approve:
                # Subtract overtime of this attendance
                total_overtime = strtime_seconds(overtime.overtime)
                attendance_overtime_seconds = strtime_seconds(
                    attendance.attendance_overtime
                )
                if total_overtime > attendance_overtime_seconds:
                    total_overtime = total_overtime - attendance_overtime_seconds
                else:
                    total_overtime = attendance_overtime_seconds - total_overtime
                overtime.overtime = format_time(total_overtime)
                overtime.save()
            try:
                attendance.delete()
                return Response({"status", "deleted"}, status=200)
            except Exception as error:
                return Response({"error:", f"{error}"}, status=400)
        else:
            try:
                attendance.delete()
                return Response({"status", "deleted"}, status=200)
            except Exception as error:
                return Response({"error:", f"{error}"}, status=400)


class ValidateAttendanceView(APIView):
    """
    Validates an attendance record and sends a notification to the employee.

    Method:
        put(request, pk): Marks the attendance as validated and notifies the employee.
    """

    permission_classes = [IsAuthenticated]

    @approver_permission_required(Attendance, "attendance.change_attendance")
    def put(self, request, pk):
        attendance = Attendance.objects.filter(id=pk).update(attendance_validated=True)
        attendance = Attendance.objects.filter(id=pk).first()
        try:
            notify.send(
                request.user.employee_get,
                recipient=attendance.employee_id.employee_user_id,
                verb=gettext_noop(
                    "Your attendance for the date %(attendance_date)s is validated"
                ),
                verb_params={"attendance_date": str(attendance.attendance_date)},
                redirect="/attendance/view-my-attendance",
                icon="checkmark",
                api_redirect=f"/api/attendance/attendance?employee_id{attendance.employee_id}",
            )
        except:
            pass
        return Response(status=200)


class OvertimeApproveView(APIView):
    """
    Approves overtime for an attendance record and sends a notification to the employee.

    Method:
        put(request, pk): Marks the overtime as approved and notifies the employee.
    """

    permission_classes = [IsAuthenticated]

    @approver_permission_required(Attendance, "attendance.change_attendance")
    def put(self, request, pk):
        try:
            attendance = Attendance.objects.filter(id=pk).update(
                attendance_overtime_approve=True
            )
        except Exception as E:
            return Response({"error": str(E)}, status=400)

        attendance = Attendance.objects.filter(id=pk).first()
        try:
            notify.send(
                request.user.employee_get,
                recipient=attendance.employee_id.employee_user_id,
                verb=gettext_noop(
                    "Your %(attendance_date)s's attendance overtime approved."
                ),
                verb_params={"attendance_date": str(attendance.attendance_date)},
                redirect="/attendance/attendance-overtime-view",
                icon="checkmark",
                api_redirect="/api/attendance/attendance-hour-account/",
            )
        except:
            pass
        return Response(status=200)


class AttendanceRequestView(APIView):
    """
    Handles requests for creating, updating, and viewing attendance records.

    Methods:
        get(request, pk=None): Retrieves a specific attendance request by `pk` or a filtered list of requests.
        post(request): Creates a new attendance request.
        put(request, pk): Updates an existing attendance request.
    """

    serializer_class = AttendanceRequestSerializer
    permission_classes = [IsAuthenticated]

    def get(self, request, pk=None):
        if pk:
            attendance = get_object_or_404(Attendance, id=pk)
            scoped = filtersubordinates(
                request, Attendance.objects.filter(id=pk), "attendance.view_attendance"
            )
            if not scoped.exists():
                return Response(
                    {
                        "error": _(
                            "You do not have permission to view this attendance request."
                        )
                    },
                    status=403,
                )
            serializer = AttendanceRequestSerializer(instance=attendance)
            return Response(serializer.data, status=200)

        requests = Attendance.objects.filter(
            is_validate_request=True,
        )
        requests = filtersubordinates(
            request=request,
            perm="attendance.view_attendance",
            queryset=requests,
        )
        requests = requests | Attendance.objects.filter(
            employee_id__employee_user_id=request.user,
            is_validate_request=True,
        )
        request_filtered_queryset = AttendanceFilters(request.GET, requests).qs
        field_name = request.GET.get("groupby_field", None)
        if field_name:
            # groupby workflow
            url = request.build_absolute_uri()
            return groupby_queryset(request, url, field_name, request_filtered_queryset)

        pagenation = HorillaPageNumberPagination()
        page = pagenation.paginate_queryset(request_filtered_queryset, request)
        serializer = self.serializer_class(page, many=True)
        return pagenation.get_paginated_response(serializer.data)

    def post(self, request):
        from attendance.forms import NewRequestForm

        # The web view offers only yourself and your reports (everyone with the
        # permission); the API must not accept a colleague's id either.
        target = _payload_employee(request.data)
        if target is not None and target != request.user.employee_get:
            if not can_act_on_employee(
                request.user, target, "attendance.change_attendance"
            ):
                return Response(
                    {"error": _("You do not have permission to perform this action.")},
                    status=status.HTTP_403_FORBIDDEN,
                )
        form = NewRequestForm(data=request.data)
        if form.is_valid():
            work_type = form.cleaned_data.get("work_type_id")

            if not WorkType.objects.filter(pk=getattr(work_type, "pk", None)).exists():
                form.cleaned_data["work_type_id"] = None

            if form.new_instance is not None:
                form.new_instance.save()

            return Response(form.data, status=200)
        employee_id = request.data.get("employee_id")
        attendance_date = request.data.get("attendance_date", date.today())
        if Attendance.objects.filter(
            employee_id=employee_id, attendance_date=attendance_date
        ).exists():
            return Response(
                {error: list(message) for error, message in form.errors.items()},
                status=400,
            )
        return Response(form.errors, status=404)

    def put(self, request, pk):
        from attendance.forms import AttendanceRequestForm

        attendance = Attendance.objects.get(id=pk)
        # This view carried no permission check at all beyond being signed
        # in -- any authenticated user could file a correction request
        # against any other employee's attendance record by guessing its id.
        if not (
            attendance.employee_id.employee_user_id == request.user
            or is_reportingmanger(request, attendance)
            or request.user.has_perm("attendance.change_attendance")
        ):
            return Response({"error": _("You don't have permission")}, status=403)
        form = AttendanceRequestForm(data=request.data, instance=attendance)
        if form.is_valid():
            attendance = Attendance.objects.get(id=form.instance.pk)
            instance = form.save()
            instance.employee_id = attendance.employee_id
            instance.id = attendance.id
            work_type = form.cleaned_data.get("work_type_id")

            if not WorkType.objects.filter(pk=getattr(work_type, "pk", None)).exists():
                form.cleaned_data["work_type_id"] = None
            if attendance.request_type != "create_request":
                attendance.requested_data = json.dumps(instance.serialize())
                attendance.request_description = instance.request_description
                # set the user level validation here
                attendance.is_validate_request = True
                attendance.save()
            else:
                instance.is_validate_request_approved = False
                instance.is_validate_request = True
                instance.save()
            return Response(form.data, status=200)
        return Response(form.errors, status=404)


class AttendanceRequestApproveView(APIView):
    """
    Approves and updates an attendance request.

    Method:
        put(request, pk): Approves the attendance request, updates attendance records, and handles related activities.
    """

    permission_classes = [IsAuthenticated]

    @approver_permission_required(Attendance, "attendance.change_attendance")
    def put(self, request, pk):
        try:
            attendance = Attendance.objects.get(id=pk)
            prev_attendance_date = attendance.attendance_date
            prev_attendance_clock_in_date = attendance.attendance_clock_in_date
            prev_attendance_clock_in = attendance.attendance_clock_in
            attendance.attendance_validated = True
            attendance.is_validate_request_approved = True
            attendance.is_validate_request = False
            attendance.request_description = None
            attendance.save()
            if attendance.requested_data is not None:
                requested_data = json.loads(attendance.requested_data)
                requested_data["attendance_clock_out"] = (
                    None
                    if requested_data["attendance_clock_out"] == "None"
                    else requested_data["attendance_clock_out"]
                )
                requested_data["attendance_clock_out_date"] = (
                    None
                    if requested_data["attendance_clock_out_date"] == "None"
                    else requested_data["attendance_clock_out_date"]
                )
                Attendance.objects.filter(id=pk).update(**requested_data)
                # DUE TO AFFECT THE OVERTIME CALCULATION ON SAVE METHOD, SAVE THE INSTANCE ONCE MORE
                attendance = Attendance.objects.get(id=pk)
                attendance.save()
            if (
                attendance.attendance_clock_out is None
                or attendance.attendance_clock_out_date is None
            ):
                attendance.attendance_validated = True
                activity = AttendanceActivity.objects.filter(
                    employee_id=attendance.employee_id,
                    attendance_date=prev_attendance_date,
                    clock_in_date=prev_attendance_clock_in_date,
                    clock_in=prev_attendance_clock_in,
                )
                if activity:
                    activity.update(
                        employee_id=attendance.employee_id,
                        attendance_date=attendance.attendance_date,
                        clock_in_date=attendance.attendance_clock_in_date,
                        clock_in=attendance.attendance_clock_in,
                    )

                else:
                    AttendanceActivity.objects.create(
                        employee_id=attendance.employee_id,
                        attendance_date=attendance.attendance_date,
                        clock_in_date=attendance.attendance_clock_in_date,
                        clock_in=attendance.attendance_clock_in,
                    )
        except Exception as E:
            return Response({"error": str(E)}, status=400)
        return Response({"status": "approved"}, status=200)


class AttendanceRequestCancelView(APIView):
    """
    Cancels an attendance request.

    Method:
        put(request, pk): Cancels the attendance request, resetting its status and data, and deletes the request if it was a create request.
    """

    permission_classes = [IsAuthenticated]

    def put(self, request, pk):
        try:
            attendance = Attendance.objects.get(id=pk)
            if (
                attendance.employee_id.employee_user_id == request.user
                # is_reportingmanager(request) checked "is this caller a
                # reporting manager of anyone", not "of this attendance's
                # employee" -- any manager anywhere in the company could
                # cancel any other employee's attendance validation request.
                or is_reportingmanger(request, attendance)
                or request.user.has_perm("attendance.change_attendance")
            ):
                attendance.is_validate_request_approved = False
                attendance.is_validate_request = False
                attendance.request_description = None
                attendance.requested_data = None
                attendance.request_type = None

                attendance.save()
                if attendance.request_type == "create_request":
                    attendance.delete()
        except Exception as E:
            return Response({"error": str(E)}, status=400)
        return Response({"status": "success"}, status=200)


class AttendanceOverTimeView(APIView):
    """
    Manages CRUD operations for attendance overtime records.

    Methods:
        get(request, pk=None): Retrieves a specific overtime record by `pk` or a list of records with filtering and pagination.
        post(request): Creates a new overtime record.
        put(request, pk): Updates an existing overtime record.
        delete(request, pk): Deletes an overtime record.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk=None):
        if pk:
            attendance_ot = get_object_or_404(AttendanceOverTime, pk=pk)
            scoped = filtersubordinates(
                request,
                AttendanceOverTime.objects.filter(pk=pk),
                "attendance.view_attendanceovertime",
            )
            if not scoped.exists():
                return Response(
                    {
                        "error": _(
                            "You do not have permission to view this overtime record."
                        )
                    },
                    status=403,
                )
            serializer = AttendanceOverTimeSerializer(attendance_ot)
            return Response(serializer.data, status=200)

        filterset_class = AttendanceOverTimeFilter(request.GET)
        queryset = filterset_class.qs
        self_account = queryset.filter(employee_id__employee_user_id=request.user)
        permission_based_queryset = filtersubordinates(
            request, queryset, "attendance.view_attendanceovertime"
        )
        queryset = permission_based_queryset | self_account
        field_name = request.GET.get("groupby_field", None)
        if field_name:
            # groupby workflow
            url = request.build_absolute_uri()
            return groupby_queryset(request, url, field_name, queryset)

        pagenation = HorillaPageNumberPagination()
        page = pagenation.paginate_queryset(queryset, request)
        serializer = AttendanceOverTimeSerializer(page, many=True)
        return pagenation.get_paginated_response(serializer.data)

    @manager_permission_required("attendance.add_attendanceovertime")
    def post(self, request):
        target = _payload_employee(request.data)
        if not can_act_on_employee(
            request.user, target, "attendance.add_attendanceovertime"
        ):
            return Response(
                {"error": _("You do not have permission to perform this action.")},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = AttendanceOverTimeSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=200)
        return Response(serializer.errors, status=400)

    @manager_or_owner_permission_required(
        AttendanceOverTime, "attendance.change_attendanceovertime"
    )
    def put(self, request, pk):
        attendance_ot = get_object_or_404(AttendanceOverTime, pk=pk)
        # The decorator admits the record's owner, which suits reading but not
        # rewriting one's own hours balance: that needs the permission or the
        # owner's reporting manager.
        if not can_act_on_employee(
            request.user,
            attendance_ot.employee_id,
            "attendance.change_attendanceovertime",
        ):
            return Response(
                {"error": _("You do not have permission to perform this action.")},
                status=status.HTTP_403_FORBIDDEN,
            )
        # A payload that names a different employee would re-point the record:
        # the new owner needs the same check.
        if "employee_id" in request.data and not can_act_on_employee(
            request.user,
            _payload_employee(request.data),
            "attendance.change_attendanceovertime",
        ):
            return Response(
                {"error": _("You do not have permission to perform this action.")},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = AttendanceOverTimeSerializer(
            instance=attendance_ot, data=request.data
        )
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=200)
        return Response(serializer.errors, status=400)

    @method_decorator(permission_required("attendance.delete_attendanceovertime"))
    def delete(self, request, pk):
        attendance = get_object_or_404(AttendanceOverTime, pk=pk)
        attendance.delete()

        return Response({"message": _("Overtime deleted successfully")}, status=204)


class LateComeEarlyOutView(APIView):
    """
    Handles retrieval and deletion of late come and early out records.

    Methods:
        get(request, pk=None): Retrieves a list of late come and early out records with filtering.
        delete(request, pk=None): Deletes a specific late come or early out record by `pk`.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk=None):
        data = LateComeEarlyOutFilter(request.GET)
        # Same scope as the web page: own rows, reports' rows, or the permission.
        records = filtersubordinates(
            request, data.qs, "attendance.view_attendancelatecomeearlyout"
        ) | data.qs.filter(employee_id__employee_user_id=request.user)
        serializer = AttendanceLateComeEarlyOutSerializer(records.distinct(), many=True)
        return Response(serializer.data, status=200)

    @method_decorator(
        permission_required("attendance.delete_attendancelatecomeearlyout")
    )
    def delete(self, request, pk=None):
        attendance = get_object_or_404(AttendanceLateComeEarlyOut, pk=pk)
        attendance.delete()
        return Response({"message": _("Attendance deleted successfully")}, status=204)


class AttendanceActivityView(APIView):
    """
    Retrieves attendance activity records.

    Method:
        get(request, pk=None): Retrieves a list of all attendance activity records.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk=None):
        activities = AttendanceActivity.objects.all()
        # Same scope as the web page: own rows, reports' rows, or the permission.
        data = (
            (
                filtersubordinates(
                    request, activities, "attendance.view_attendanceactivity"
                )
                | activities.filter(employee_id__employee_user_id=request.user)
            )
            .distinct()
            .order_by("-pk")
        )
        paginator = HorillaPageNumberPagination()
        page = paginator.paginate_queryset(data, request)
        serializer = AttendanceActivitySerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class TodayAttendance(APIView):
    """
    Provides the ratio of marked attendances to expected attendances for the current day.

    Method:
        get(request): Calculates and returns the attendance ratio for today.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        today = datetime.today()
        week_day = today.strftime("%A").lower()

        on_time = find_on_time(request, today=today, week_day=week_day)
        late_come = find_late_come(start_date=today)
        late_come_obj = len(late_come)

        marked_attendances = late_come_obj + on_time

        expected_attendances = find_expected_attendances(week_day=week_day)
        marked_attendances_ratio = 0
        if expected_attendances != 0:
            marked_attendances_ratio = (
                f"{(marked_attendances / expected_attendances) * 100:.2f}"
            )

        return Response(
            {"marked_attendances_ratio": marked_attendances_ratio}, status=200
        )


class OfflineEmployeesCountView(APIView):
    """
    Retrieves the count of active employees who have not clocked in today.

    Method:
        get(request): Returns the number of active employees who are not yet clocked in.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        is_manager = (
            EmployeeWorkInformation.objects.filter(
                reporting_manager_id=request.user.employee_get
            )
            .only("id")
            .exists()
        )

        if request.user.has_perm("employee.view_employee") or is_manager:
            count = (
                EmployeeFilter({"not_in_yet": date.today()})
                .qs.exclude(employee_work_info__isnull=True)
                .filter(is_active=True)
                .count()
            )
            return Response({"count": count}, status=200)
        return Response(
            {"error": _("Permission denied")}, status=status.HTTP_403_FORBIDDEN
        )


class OfflineEmployeesListView(APIView):
    """
    Lists active employees who have not clocked in today, including their leave status.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        employee = getattr(user, "employee_get", None)
        today = date.today()

        # Manager access: get employees reporting to current user
        managed_employee_ids = EmployeeWorkInformation.objects.filter(
            reporting_manager_id=employee
        ).values_list("employee_id", flat=True)

        # Superusers or users with view permission see all employees
        if user.has_perm("employee.view_employee"):
            base_queryset = Employee.objects.all()
        elif managed_employee_ids.exists():
            base_queryset = Employee.objects.filter(id__in=managed_employee_ids)
        else:
            return Response(
                {"error": _("Permission denied")}, status=status.HTTP_403_FORBIDDEN
            )

        # Apply filtering for offline employees
        filtered_qs = (
            EmployeeFilter({"not_in_yet": today}, queryset=base_queryset)
            .qs.exclude(employee_work_info__isnull=True)
            .filter(is_active=True)
            .select_related("employee_work_info")  # optimize joins
        )

        # Get leave status for the filtered employees
        leave_status = self.get_leave_status(filtered_qs)

        pagenation = HorillaPageNumberPagination()
        page = pagenation.paginate_queryset(leave_status, request)
        return pagenation.get_paginated_response(page)

    def get_leave_status(self, queryset):
        today = date.today()
        queryset = queryset.distinct()
        # Annotate each employee with their leave status
        employees_with_leave_status = queryset.annotate(
            leave_status=Case(
                # Define different cases based on leave requests and attendance
                When(
                    leaverequest__start_date__lte=today,
                    leaverequest__end_date__gte=today,
                    leaverequest__status__in=["approved", "cancel_requested"],
                    then=Value("On Leave"),
                ),
                When(
                    leaverequest__start_date__lte=today,
                    leaverequest__end_date__gte=today,
                    leaverequest__status="requested",
                    then=Value("Waiting Approval"),
                ),
                When(
                    leaverequest__start_date__lte=today,
                    leaverequest__end_date__gte=today,
                    then=Value("Canceled / Rejected"),
                ),
                When(
                    employee_attendances__attendance_date=today, then=Value("Working")
                ),
                default=Value("Expected working"),  # Default status
                output_field=CharField(),
            ),
            job_position_id=F("employee_work_info__job_position_id"),
        ).values(
            "employee_first_name",
            "employee_last_name",
            "leave_status",
            "employee_profile",
            "id",
            "job_position_id",
        )

        for employee in employees_with_leave_status:
            if employee["employee_profile"]:
                employee["employee_profile"] = (
                    settings.MEDIA_URL + employee["employee_profile"]
                )
        return employees_with_leave_status


class CheckingStatus(APIView):
    """
    Checks and provides the current attendance status for the authenticated user.

    Method:
        get(request): Returns the attendance status, duration at work, and clock-in time if available.
    """

    permission_classes = [IsAuthenticated]

    @classmethod
    def _format_seconds(cls, seconds):
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        seconds = seconds % 60
        return f"{hours:02}:{minutes:02}:{seconds:02}"

    def get(self, request):
        attendance_activity = (
            AttendanceActivity.objects.filter(employee_id=request.user.employee_get)
            .order_by("-id")
            .first()
        )
        duration = None
        work_seconds = request.user.employee_get.get_forecasted_at_work()[
            "forecasted_at_work_seconds"
        ]
        duration = CheckingStatus._format_seconds(int(work_seconds))
        status = False
        clock_in_time = None

        today = datetime.now()
        attendance_activity_first = (
            AttendanceActivity.objects.filter(
                employee_id=request.user.employee_get, clock_in_date=today
            )
            .order_by("in_datetime")
            .first()
        )
        if attendance_activity:
            try:
                clock_in_time = attendance_activity_first.clock_in.strftime("%I:%M %p")
                if attendance_activity.clock_out_date:
                    status = False
                else:
                    status = True
                    return Response(
                        {
                            "status": status,
                            "duration": duration,
                            "clock_in": clock_in_time,
                        },
                        status=200,
                    )
            except:
                return Response(
                    {"status": status, "duration": duration, "clock_in": clock_in_time},
                    status=200,
                )
        return Response(
            {"status": status, "duration": duration, "clock_in_time": clock_in_time},
            status=200,
        )


class MailTemplateView(APIView):
    """
    Retrieves a list of recruitment mail templates.

    Method:
        get(request): Returns all recruitment mail templates.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Was @manager_permission_required("employee.change_employee") --
        # "manages anyone" let any reporting manager enumerate every company
        # mail template. Gate on the model's own view permission, matching the
        # web list view (base.views.view_mail_templates), which is what
        # actually governs seeing these. Checked inline rather than via
        # api_decorators.permission_required so a permitted-but-forbidden
        # caller gets 403 (authenticated, lacks the right), not that
        # decorator's 401 -- 403 is the correct code and the behaviour the
        # pre-existing test_write_permissions coverage already expects.
        if not request.user.has_perm("base.view_horillamailtemplate"):
            return Response({"error": _("No permission")}, status=403)
        # HorillaMailTemplate.objects is a HorillaCompanyManager, so the
        # queryset stays company-scoped exactly as the web list is.
        instances = HorillaMailTemplate.objects.all()
        serializer = MailTemplateSerializer(instances, many=True)
        return Response(serializer.data, status=200)


class ConvertedMailTemplateConvert(APIView):
    """
    Renders a recruitment mail template with data from a specified employee.

    Method:
        put(request): Renders the mail template body with employee and user data and returns the result.
    """

    permission_classes = [IsAuthenticated]

    # manager_permission_required only asked whether the caller manages
    # *anyone*, never whether they manage the employee_id in the body -- any
    # manager of one person could render this template with any employee's
    # data (name, personal email, phone, address, ...) and read the result.
    @manager_or_owner_permission_required(Employee, "employee.change_employee")
    def put(self, request):
        template_id = request.data.get("template_id", None)
        employee_id = request.data.get("employee_id", None)
        employee = Employee.objects.filter(id=employee_id).first()
        bdy = HorillaMailTemplate.objects.filter(id=template_id).first()
        if bdy is None:
            return Response(
                {"error": _("Mail template not found.")},
                status=status.HTTP_404_NOT_FOUND,
            )
        template_bdy = template.Template(sanitize_mail_template_body(bdy.body))
        context = template.Context(
            {"instance": employee, "self": request.user.employee_get}
        )
        render_bdy = template_bdy.render(context)
        return Response(render_bdy)


class OfflineEmployeeMailsend(APIView):
    """
    Sends an email with attachments and rendered templates to a specified employee.

    Method:
        post(request): Renders email templates with employee and user data, attaches files, and sends the email.
    """

    permission_classes = [IsAuthenticated]

    # Same BOLA as ConvertedMailTemplateConvert above: any manager of one
    # person could email arbitrary attacker-controlled HTML, from the
    # company's own SMTP identity, to any employee in the company.
    @manager_or_owner_permission_required(Employee, "employee.change_employee")
    def post(self, request):
        employee_id = request.POST.get("employee_id")
        subject = request.POST.get("subject", "")
        bdy = request.POST.get("body", "")
        other_attachments = request.FILES.getlist("other_attachments")
        attachments = [
            (file.name, file.read(), file.content_type) for file in other_attachments
        ]
        email_backend = ConfiguredEmailBackend()
        host = email_backend.dynamic_username
        employee = Employee.objects.filter(id=employee_id).first()
        if employee is None:
            return Response(
                {"error": _("Employee not found.")},
                status=status.HTTP_404_NOT_FOUND,
            )
        template_attachment_ids = request.POST.getlist("template_attachments")
        bodys = list(
            HorillaMailTemplate.objects.filter(
                id__in=template_attachment_ids
            ).values_list("body", flat=True)
        )
        for html in bodys:
            # due to not having solid template we first need to pass the context
            template_bdy = template.Template(sanitize_mail_template_body(html))
            context = template.Context(
                {"instance": employee, "self": request.user.employee_get}
            )
            render_bdy = template_bdy.render(context)
            attachments.append(
                (
                    "Document",
                    generate_pdf(render_bdy, {}, path=False, title="Document").content,
                    "application/pdf",
                )
            )

        template_bdy = template.Template(sanitize_mail_template_body(bdy))
        context = template.Context(
            {"instance": employee, "self": request.user.employee_get}
        )
        render_bdy = template_bdy.render(context)

        email = EmailMessage(
            subject,
            render_bdy,
            host,
            [employee.employee_work_info.email],
        )
        email.content_subtype = "html"

        email.attachments = attachments
        try:
            email.send()
            if employee.employee_work_info.email:
                return Response(f"Mail sent to {employee.get_full_name()}")
            else:
                return Response(f"Email not set for {employee.get_full_name()}")
        except Exception as e:
            return Response("Something went wrong")


class UserAttendanceView(APIView):
    permission_classes = [IsAuthenticated]
    serializer_class = UserAttendanceDetailedSerializer

    def get(self, request):
        employee_id = request.user.employee_get.id

        attendance_queryset = Attendance.objects.filter(
            employee_id=employee_id
        ).order_by("-attendance_date")

        paginator = HorillaPageNumberPagination()
        paginator.page_size = 20
        page = paginator.paginate_queryset(attendance_queryset, request)

        serializer = self.serializer_class(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class AttendanceTypeAccessCheck(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        employee_id = user.employee_get.id

        if user.has_perm("attendance.view_attendance"):
            return Response(status=200)

        is_manager = (
            EmployeeWorkInformation.objects.filter(reporting_manager_id=employee_id)
            .only("id")
            .exists()
        )

        if is_manager:
            return Response(status=200)

        return Response(
            {"error": _("Permission denied")}, status=status.HTTP_403_FORBIDDEN
        )


class UserAttendanceDetailedView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, id):
        attendance = get_object_or_404(Attendance, pk=id)
        if attendance.employee_id == request.user.employee_get:
            serializer = UserAttendanceDetailedSerializer(attendance)
            return Response(serializer.data, status=200)
        return Response(
            {"error": _("Permission denied")}, status=status.HTTP_403_FORBIDDEN
        )
