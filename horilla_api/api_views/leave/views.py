import contextlib

from django.contrib.auth.decorators import permission_required
from django.contrib.auth.models import AnonymousUser
from django.db.models import Count
from django.http import Http404, QueryDict
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from base.methods import employees_in_scope, filtersubordinates
from base.models import Company
from horilla.company_scope import may_write_company, may_write_record
from horilla.decorators import check_manager
from horilla.horilla_middlewares import get_selected_company
from horilla_api.api_methods.base.methods import reject_reason_from
from horilla_api.api_methods.base.pagination import HorillaPageNumberPagination
from horilla_api.api_serializers.leave.serializers import *
from leave import forecast
from leave.filters import *
from leave.methods import (
    decide_leave_cancellation,
    effective_requested_days,
    filter_conditional_leave_request,
    may_see_leave_balance,
    request_leave_cancellation,
)
from leave.models import AvailableLeave, LeaveAllocationRequest, LeaveRequest, LeaveType
from leave.services import charge_leave_request, refund_leave_days
from notifications.signals import notify

from ...api_decorators.base.decorators import (
    approver_permission_required,
    manager_or_owner_permission_required,
    manager_permission_required,
)
from ...api_methods.base.methods import groupby_queryset


class EmployeeAvailableLeaveGetAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        employee = request.user.employee_get
        available_leave = employee.available_leave.all()
        paginator = HorillaPageNumberPagination()
        page = paginator.paginate_queryset(available_leave, request)
        serializer = GetAvailableLeaveTypeSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class EmployeeLeaveForecastAPIView(APIView):
    """How a leave of the caller would be judged, by the rule the request itself is (``leave.forecast``)."""

    permission_classes = [IsAuthenticated]
    BREAKDOWNS = ("full_day", "first_half", "second_half")

    def get(self, request):
        params = request.query_params
        errors = {}
        try:
            leave_type_id = int(params.get("leave_type_id"))
        except (TypeError, ValueError):
            leave_type_id = None
            errors["leave_type_id"] = [_("A leave type is required.")]
        start = forecast.as_date(params.get("start_date"))
        end = forecast.as_date(params.get("end_date")) or start
        if start is None:
            errors["start_date"] = [_("A start date (YYYY-MM-DD) is required.")]
        elif end < start:
            errors["end_date"] = [_("End date should not be less than start date.")]
        start_breakdown = params.get("start_date_breakdown", "full_day")
        end_breakdown = params.get("end_date_breakdown", "full_day")
        for field, value in (
            ("start_date_breakdown", start_breakdown),
            ("end_date_breakdown", end_breakdown),
        ):
            if value not in self.BREAKDOWNS:
                errors[field] = [_("Choose full_day, first_half or second_half.")]
        if errors:
            return Response(errors, status=400)

        employee = request.user.employee_get
        available_leave = (
            AvailableLeave.objects.select_related("leave_type_id")
            .filter(employee_id=employee, leave_type_id=leave_type_id)
            .first()
        )
        if available_leave is None:
            raise Http404(_("This leave type is not assigned to you."))

        leave_type = available_leave.leave_type_id
        days = effective_requested_days(
            employee, start, end, leave_type, start_breakdown, end_breakdown
        )
        result = forecast.check(available_leave, end, days, include_pending=True)
        balance = result.balance
        limited = bool(leave_type.limit_leave)
        # A leave today's balance covers comes off it, and the resets before the end date then refill what is left.
        refills = (
            forecast.reference_steps(available_leave, end, days, include_pending=True)
            if limited and result.kind == forecast.OK_NOW
            else []
        )
        refilled_on = next(
            (step["date"] for step in reversed(refills) if step["kind"] == "reset"),
            None,
        )
        from leave.views import (
            _can_see_forecast,  # the web's rule: HR and managers see the working, others the result
        )

        report = (
            self.working(available_leave, result, end, days, refills)
            if limited and days > 0 and _can_see_forecast(request.user)
            else None
        )
        return Response(
            {
                "leave_type_id": leave_type.pk,
                "limit_leave": limited,
                "requested_days": days,
                # ok_now, ok_forecast (taken from the balance after a reset before the end date) or short.
                "kind": result.kind,
                "balance_now": round(
                    float(available_leave.available_days or 0)
                    + float(available_leave.carryforward_days or 0),
                    3,
                ),
                # The balance on those dates, before the other waiting requests and this one come off.
                "available": round(balance.total + balance.pending, 3),
                "pending": balance.pending,
                "left": (
                    forecast.left_after(
                        available_leave, balance, result.needed, refills
                    )
                    if limited
                    else None
                ),
                # What is left until ``refilled_on``, when that reset is what makes ``left`` more than this.
                "left_now": (
                    round(balance.total - result.needed, 3) if limited else None
                ),
                "short_by": result.shortfall,
                "reset_on": (
                    balance.cycle_start.isoformat()
                    if result.ahead and balance.cycle_start
                    else None
                ),
                # The last reset counted in ``left`` when the leave comes off today's balance; else null.
                "refilled_on": refilled_on.isoformat() if refilled_on else None,
                "report": report,
            }
        )

    @staticmethod
    def working(available_leave, result, end, days, refills):
        """
        The computation behind the verdict, as the web's forecast table shows it: the balance now, each reset or
        expiry on the way with the balance right after it, and the leave already booked. A leave the balance held
        now covers is still taken from it; the resets listed then refill what is left (``left`` counts them).
        """
        shown = refills if result.kind == forecast.OK_NOW else result.balance.steps
        today = timezone.localdate()
        now_allowance = float(available_leave.available_days or 0)
        now_carryforward = float(available_leave.carryforward_days or 0)
        steps = [
            {
                "date": today.isoformat(),
                "event": "now",
                "due_now": False,
                "scheduled": today.isoformat(),
                "allowance": now_allowance,
                "carryforward": now_carryforward,
                "balance": round(now_allowance + now_carryforward, 3),
            }
        ]
        for step in shown:
            steps.append(
                {
                    "date": step["date"].isoformat(),
                    "event": step["kind"],  # reset or expiry
                    "due_now": bool(step.get("due_now")),
                    "scheduled": step[
                        "scheduled"
                    ].isoformat(),  # the day a late reset was meant for
                    "allowance": step["allowance"],
                    "carryforward": step["carryforward"],
                    "balance": round(step["allowance"] + step["carryforward"], 3),
                }
            )
        upcoming = (
            forecast._employee_requests(
                available_leave, ("requested", "approved"), None
            )
            .filter(end_date__gte=today)
            .order_by("start_date")[:10]
        )
        booked = [
            {
                "start_date": other.start_date.isoformat(),
                "end_date": other.end_date.isoformat(),
                "days": other.requested_days or 0,
                "status": other.status,
                "forecasted": bool(other.provided_cycle),
            }
            for other in upcoming
        ]
        return {"steps": steps, "booked": booked}


class EmployeeLeaveRequestGetCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_class = UserLeaveRequestFilter
    queryset = LeaveRequest.objects.none()  # For drf-yasg schema generation

    def get_queryset(self):
        # Handle schema generation for DRF-YASG
        if getattr(self, "swagger_fake_view", False):
            return LeaveRequest.objects.none()
        if not self.request.user.is_authenticated:
            return LeaveRequest.objects.none()
        employee = self.request.user.employee_get
        return employee.leaverequest_set.all().order_by("-id")

    def get(self, request):
        employee = request.user.employee_get
        leave_request = employee.leaverequest_set.all().order_by("-id")
        filterset = self.filterset_class(request.GET, queryset=leave_request)
        paginator = HorillaPageNumberPagination()
        field_name = request.GET.get("groupby_field", None)
        if field_name:
            url = request.build_absolute_uri()
            return groupby_queryset(request, url, field_name, filterset.qs)
        page = paginator.paginate_queryset(filterset.qs, request)
        serializer = userLeaveRequestGetAllSerilaizer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def post(self, request):
        employee_id = request.user.employee_get.id
        data = request.data
        if isinstance(data, QueryDict):
            data = data.dict()
        data["employee_id"] = employee_id
        data["end_date"] = (
            data.get("start_date") if not data.get("end_date") else data.get("end_date")
        )
        serializer = LeaveRequestCreateUpdateSerializer(data=data)
        if serializer.is_valid():
            leave_request = serializer.save()
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=leave_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                    verb=gettext_noop("You have a new leave request to validate."),
                    icon="people-circle",
                    redirect=f"/leave/request-view?id={leave_request.id}",
                    api_redirect=f"/api/leave/request/{leave_request.id}/",
                )
            return Response(
                userLeaveRequestGetAllSerilaizer(leave_request).data, status=201
            )
        return Response(serializer.errors, status=400)


class EmployeeLeaveRequestUpdateDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_request(self, request, pk):
        try:
            return LeaveRequest.objects.get(
                pk=pk, employee_id=request.user.employee_get
            )
        except LeaveRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def get(self, request, pk):
        leave_request = self.get_leave_request(request, pk)
        serializer = UserLeaveRequestGetSerilaizer(leave_request)
        return Response(serializer.data, status=200)

    def put(self, request, pk):
        leave_request = self.get_leave_request(request, pk)
        employee_id = request.user.employee_get
        if (
            leave_request.status == "requested"
            and leave_request.employee_id == employee_id
        ):
            data = request.data
            if isinstance(data, QueryDict):
                data = data.dict()
            data["employee_id"] = employee_id.id
            data["end_date"] = (
                data.get("start_date")
                if not data.get("end_date")
                else data.get("end_date")
            )
            serializer = LeaveRequestCreateUpdateSerializer(leave_request, data=data)
            if serializer.is_valid():
                leave_request = serializer.save()
                return Response(
                    UserLeaveRequestGetSerilaizer(leave_request).data, status=201
                )
            return Response(serializer.errors, status=400)
        raise serializers.ValidationError({"error": _("Access Denied..")})

    def delete(self, request, pk):
        leave_request = self.get_leave_request(request, pk)
        employee_id = request.user.employee_get
        if (
            leave_request.status == "requested"
            and leave_request.employee_id == employee_id
        ):
            leave_request.delete()
            return Response(
                {"message": "Leave request deleted successfully.."}, status=200
            )
        raise serializers.ValidationError({"error": _("Access Denied..")})


class LeaveTypeGetCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_class = LeaveTypeFilter
    queryset = LeaveType.objects.none()  # For drf-yasg schema generation

    def get_queryset(self):
        # Handle schema generation for DRF-YASG
        if getattr(self, "swagger_fake_view", False):
            return LeaveType.objects.none()
        return LeaveType.objects.all()

    # @method_decorator(permission_required('leave.view_leavetype', raise_exception=True), name='dispatch')
    def get(self, request):
        leave_type = LeaveType.objects.all()
        filterset = self.filterset_class(request.GET, queryset=leave_type)
        paginator = HorillaPageNumberPagination()
        page = paginator.paginate_queryset(filterset.qs, request)
        serializer = LeaveTypeAllGetSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(
        permission_required("leave.add_leavetype", raise_exception=True),
        name="dispatch",
    )
    def post(self, request):
        serializer = LeaveTypeGetCreateSerilaizer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=201)
        return Response(serializer.errors, status=400)


class LeaveTypeGetUpdateDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_type(self, pk):
        try:
            return LeaveType.objects.get(pk=pk)
        except LeaveType.DoesNotExist as e:
            raise serializers.ValidationError(e)

    @method_decorator(
        permission_required("leave.view_leavetype", raise_exception=True),
        name="dispatch",
    )
    def get(self, request, pk):
        leave_type = self.get_leave_type(pk)
        serializer = LeaveTypeGetCreateSerilaizer(leave_type)
        return Response(serializer.data, status=200)

    @method_decorator(
        permission_required("leave.change_leavetype", raise_exception=True),
        name="dispatch",
    )
    def put(self, request, pk):
        leave_type = self.get_leave_type(pk)
        serializer = LeaveTypeGetCreateSerilaizer(leave_type, data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=201)
        return Response(serializer.errors, status=400)

    @method_decorator(
        permission_required("leave.delete_leavetype", raise_exception=True),
        name="dispatch",
    )
    def delete(self, request, pk):
        leave_type = self.get_leave_type(pk)
        leave_type.delete()
        return Response(status=201)


class LeaveAllocationRequestGetCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_class = LeaveAllocationRequestFilter
    queryset = LeaveAllocationRequest.objects.none()  # For drf-yasg schema generation

    def get_queryset(self):
        # Handle schema generation for DRF-YASG
        if getattr(self, "swagger_fake_view", False):
            return LeaveAllocationRequest.objects.none()
        if not self.request.user.is_authenticated:
            return LeaveAllocationRequest.objects.none()
        allocation_requests = LeaveAllocationRequest.objects.all().order_by("-id")
        return filtersubordinates(
            self.request, allocation_requests, "leave.view_leaveallocationrequest"
        )

    def get_user(self, request):
        user = request.user
        if isinstance(user, AnonymousUser):
            raise Http404("AnonymousUser")
        return user

    @manager_permission_required("leave.view_leaveallocationrequest")
    def get(self, request):
        allocation_requests = LeaveAllocationRequest.objects.all().order_by("-id")
        queryset = filtersubordinates(
            request, allocation_requests, "leave.view_leaveallocationrequest"
        )
        filterset = self.filterset_class(request.GET, queryset=queryset)
        paginator = HorillaPageNumberPagination()
        field_name = request.GET.get("groupby_field", None)
        if field_name:
            url = request.build_absolute_uri()
            return groupby_queryset(request, url, field_name, filterset.qs)
        page = paginator.paginate_queryset(filterset.qs, request)
        serializer = LeaveAllocationRequestGetSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def post(self, request):
        data = request.data
        employee_id = self.get_user(request).employee_get.id
        if isinstance(data, QueryDict):
            data = data.dict()
        # For oneself or one's reports; for everybody with the permission. A
        # missing employee is left to the serializer.
        if data.get("employee_id") and not employees_in_scope(
            request,
            [data["employee_id"]],
            "leave.add_leaveallocationrequest",
            include_self=True,
        ):
            return Response({"error": _("You don't have permission")}, status=403)
        data["created_by"] = employee_id
        serializer = LeaveAllocationRequestCreateSerializer(data=data)
        if serializer.is_valid():
            allocation_request = serializer.save()
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=allocation_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                    verb=gettext_noop(
                        "New leave allocation request created for %(employee)s."
                    ),
                    verb_params={"employee": str(allocation_request.employee_id)},
                    icon="people-cicle",
                    redirect=f"/leave/leave-allocation-request-view?id={allocation_request.id}",
                    api_redirect=f"/api/leave/allocation-request/{allocation_request.id}/",
                )
            return Response(
                LeaveAllocationRequestGetSerializer(allocation_request).data, status=201
            )
        return Response(serializer.errors, status=400)


class LeaveAllocationRequestGetUpdateDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_allocation_request(self, pk):
        try:
            return LeaveAllocationRequest.objects.get(pk=pk)
        except LeaveAllocationRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    # Reading and editing your own pending request is legitimate, so these keep
    # an owner path -- but the manager branch has to name the requester rather
    # than accept anyone who manages somebody (GHSA-gc35-jfv9-r3cm). Without
    # this, any manager could read and rewrite another employee's allocation,
    # requested_days included.
    @manager_or_owner_permission_required(
        LeaveAllocationRequest, "leave.view_leaveallocationrequest"
    )
    def get(self, request, pk):
        allocation_request = self.get_leave_allocation_request(pk)
        serializer = LeaveAllocationRequestGetSerializer(allocation_request)
        return Response(serializer.data, status=200)

    @manager_or_owner_permission_required(
        LeaveAllocationRequest, "leave.change_leaveallocationrequest"
    )
    def put(self, request, pk):
        allocation_request = self.get_leave_allocation_request(pk)
        if allocation_request.status == "requested":
            serializer = LeaveAllocationRequestSerilaizer(
                allocation_request, data=request.data
            )
            if serializer.is_valid():
                allocation_request = serializer.save()
                return Response(
                    LeaveAllocationRequestGetSerializer(allocation_request).data,
                    status=201,
                )
            return Response(serializer.errors, status=400)
        raise serializers.ValidationError({"error": _("Access Denied..")})

    # Withdrawing your own request is legitimate; deleting someone else's needs
    # the permission or actually managing them.
    @manager_or_owner_permission_required(
        LeaveAllocationRequest, "leave.delete_leaveallocationrequest"
    )
    def delete(self, request, pk):
        allocation_request = self.get_leave_allocation_request(pk)
        if allocation_request.status == "requested":
            allocation_request.delete()
            return Response(status=200)
        raise serializers.ValidationError({"error": _("Access Denied..")})


class AssignLeaveGetCreateAPIView(APIView):

    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_class = AssignedLeaveFilter
    queryset = AvailableLeave.objects.none()  # For drf-yasg schema generation

    def get_queryset(self):
        # Handle schema generation for DRF-YASG
        if getattr(self, "swagger_fake_view", False):
            return AvailableLeave.objects.none()
        if not self.request.user.is_authenticated:
            return AvailableLeave.objects.none()
        available_leave = AvailableLeave.objects.all().order_by("-id")
        return filtersubordinates(
            self.request, available_leave, "leave.view_availableleave"
        )

    @method_decorator(
        permission_required("leave.view_availableleave", raise_exception=True),
        name="dispatch",
    )
    def get(self, request):
        available_leave = AvailableLeave.objects.all().order_by("-id")
        queryset = filtersubordinates(
            request, available_leave, "leave.view_availableleave"
        )
        filterset = self.filterset_class(request.GET, queryset=queryset)
        paginator = HorillaPageNumberPagination()
        field_name = request.GET.get("groupby_field", None)
        if field_name:
            url = request.build_absolute_uri()
            return groupby_queryset(request, url, field_name, filterset.qs)
        page = paginator.paginate_queryset(filterset.qs, request)
        serializer = AssignLeaveGetSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(
        permission_required("leave.add_availableleave", raise_exception=True),
        name="dispatch",
    )
    def post(self, request):
        serializer = AssignLeaveCreateSerializer(data=request.data)
        if serializer.is_valid():
            employee_ids = serializer.validated_data.get("employee_ids")
            leave_type_ids = serializer.validated_data.get("leave_type_ids")
            for employee_id in employee_ids:
                for leave_type_id in leave_type_ids:
                    if not AvailableLeave.objects.filter(
                        employee_id=employee_id, leave_type_id=leave_type_id
                    ).exists():
                        AvailableLeave.objects.create(
                            employee_id=employee_id,
                            leave_type_id=leave_type_id,
                            available_days=leave_type_id.total_days,
                        )
                        with contextlib.suppress(Exception):
                            notify.send(
                                request.user.employee_get,
                                recipient=employee_id.employee_user_id,
                                verb=gettext_noop("New leave type is assigned to you"),
                                icon="people-circle",
                                redirect="/leave/user-request-view",
                                api_redirect="/api/leave/user-request/",
                            )
            return Response(status=201)
        return Response(serializer.errors, status=400)


class AssignLeaveGetUpdateDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_available_leave(self, pk):
        try:
            return AvailableLeave.objects.get(pk=pk)
        except AvailableLeave.DoesNotExist as e:
            raise serializers.ValidationError(e)

    @method_decorator(
        permission_required("leave.view_availableleave", raise_exception=True),
        name="dispatch",
    )
    def get(self, request, pk):
        available_leave = self.get_available_leave(pk)
        serializer = AssignLeaveGetSerializer(available_leave)
        return Response(serializer.data, status=200)

    @method_decorator(
        permission_required("leave.change_availableleave", raise_exception=True),
        name="dispatch",
    )
    def put(self, request, pk):
        available_leave = self.get_available_leave(pk)
        serializer = AvailableLeaveUpdateSerializer(available_leave, data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(status=201)
        return Response(serializer.errors, status=400)

    @method_decorator(
        permission_required("leave.delete_availableleave", raise_exception=True),
        name="dispatch",
    )
    def delete(self, request, pk):
        available_leave = self.get_available_leave(pk)
        available_leave.delete()
        return Response(status=200)


class LeaveRequestGetCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_class = LeaveRequestFilter
    queryset = LeaveRequest.objects.none()  # For drf-yasg schema generation

    def get_queryset(self):
        # Handle schema generation for DRF-YASG
        if getattr(self, "swagger_fake_view", False):
            return LeaveRequest.objects.none()
        if not self.request.user.is_authenticated:
            return LeaveRequest.objects.none()
        leave_request = LeaveRequest.objects.all().order_by("-id")
        multiple_approvals = filter_conditional_leave_request(self.request)
        return (
            filtersubordinates(self.request, leave_request, "leave.view_leaverequest")
            | multiple_approvals
        )

    @manager_permission_required("leave.view_leaverequest")
    def get(self, request):
        leave_request = LeaveRequest.objects.all().order_by("-id")
        multiple_approvals = filter_conditional_leave_request(request)
        queryset = (
            filtersubordinates(request, leave_request, "leave.view_leaverequest")
            | multiple_approvals
        )
        filterset = self.filterset_class(request.GET, queryset=queryset)
        paginator = HorillaPageNumberPagination()
        field_name = request.GET.get("groupby_field", None)
        if field_name:
            url = request.build_absolute_uri()
            return groupby_queryset(request, url, field_name, filterset.qs)
        page = paginator.paginate_queryset(filterset.qs, request)
        serializer = LeaveRequestGetAllSerilaizer(
            page, context={"request": request}, many=True
        )
        return paginator.get_paginated_response(serializer.data)

    @manager_or_owner_permission_required(LeaveRequest, "leave.add_leaverequest")
    def post(self, request):
        data = request.data
        if isinstance(data, QueryDict):
            data = data.dict()
        data["end_date"] = (
            data.get("start_date") if not data.get("end_date") else data.get("end_date")
        )
        serializer = LeaveRequestCreateUpdateSerializer(data=data)
        if serializer.is_valid():
            leave_request = serializer.save()
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=leave_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                    verb=gettext_noop("New leave request created for %(employee)s."),
                    verb_params={"employee": str(leave_request.employee_id)},
                    icon="people-circle",
                    redirect=f"/leave/request-view?id={leave_request.id}",
                    api_redirect=f"/api/leave/request/{leave_request.id}/",
                )
            return Response(
                LeaveRequestGetSerilaizer(
                    leave_request, context={"request": request}
                ).data,
                status=201,
            )
        return Response(serializer.errors, status=400)


class LeaveRequestGetUpdateDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_request(self, pk):
        try:
            return LeaveRequest.objects.get(pk=pk)
        except LeaveRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    @manager_or_owner_permission_required(LeaveRequest, "leave.view_leaverequest")
    def get(self, request, pk):
        leave_request = self.get_leave_request(pk)
        serializer = LeaveRequestGetSerilaizer(
            leave_request, context={"request": request}
        )
        return Response(serializer.data, status=200)

    @manager_or_owner_permission_required(LeaveRequest, "leave.change_leaverequest")
    def put(self, request, pk):
        leave_request = self.get_leave_request(pk)
        if leave_request.status == "requested":
            data = request.data
            if isinstance(data, QueryDict):
                data = data.dict()
            data["end_date"] = (
                data.get("start_date")
                if not data.get("end_date")
                else data.get("end_date")
            )
            serializer = LeaveRequestCreateUpdateSerializer(leave_request, data=data)
            if serializer.is_valid():
                leave_request = serializer.save()
                with contextlib.suppress(Exception):
                    notify.send(
                        request.user.employee_get,
                        recipient=leave_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                        verb=gettext_noop("Leave request updated for %(employee)s."),
                        verb_params={"employee": str(leave_request.employee_id)},
                        icon="people-circle",
                        redirect=f"/leave/request-view?id={leave_request.id}",
                        api_redirect=f"/api/leave/request/{leave_request.id}/",
                    )
                return Response(
                    UserLeaveRequestGetSerilaizer(
                        leave_request, context={"request": request}
                    ).data,
                    status=201,
                )
            return Response(serializer.errors, status=400)
        raise serializers.ValidationError({"error": _("Access Denied..")})

    @manager_or_owner_permission_required(LeaveRequest, "leave.delete_leaverequest")
    def delete(self, request, pk):
        leave_request = self.get_leave_request(pk)
        if leave_request.status == "requested":
            leave_request.delete()
            return Response(status=200)
        raise serializers.ValidationError({"error": _("Access Denied..")})


def company_of_new_record(user):
    """The company a new holiday or weekly off day counts for; None, for a superuser, is
    every company."""
    if may_write_company(user, None):
        return None
    return Company.objects.filter(pk=get_selected_company()).first()


def refuse_shared_record(user, record):
    """A record that also counts for other companies is not changed from one of them."""
    if not may_write_record(user, record):
        raise PermissionDenied(_("This is used by other companies as well."))


class CompanyLeaveGetCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @method_decorator(
        permission_required("base.view_companyleaves", raise_exception=True),
        name="dispatch",
    )
    def get(self, request):
        company_leave = CompanyLeaves.objects.all().order_by("-id")
        paginator = HorillaPageNumberPagination()
        page = paginator.paginate_queryset(company_leave, request)
        serializer = CompanyLeaveSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(
        permission_required("leave.add_companyleave", raise_exception=True),
        name="dispatch",
    )
    def post(self, request):
        serializer = CompanyLeaveSerializer(data=request.data)
        if serializer.is_valid():
            company = company_of_new_record(request.user)
            serializer.save(company_id=[company] if company else [])
            return Response(serializer.data, status=201)
        return Response(serializer.errors, status=400)


class CompanyLeaveGetUpdateDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_company_leave(self, pk):
        try:
            return CompanyLeaves.objects.get(pk=pk)
        except CompanyLeaves.DoesNotExist as e:
            raise serializers.ValidationError(e)

    @method_decorator(
        permission_required("base.view_companyleaves", raise_exception=True),
        name="dispatch",
    )
    def get(self, request, pk):
        company_leave = self.get_company_leave(pk)
        serializer = CompanyLeaveSerializer(company_leave)
        return Response(serializer.data, status=200)

    @method_decorator(
        permission_required("base.change_companyleaves", raise_exception=True),
        name="dispatch",
    )
    def put(self, request, pk):
        company_leave = self.get_company_leave(pk)
        refuse_shared_record(request.user, company_leave)
        serializer = CompanyLeaveSerializer(company_leave, data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=200)
        return Response(serializer.errors, status=400)

    @method_decorator(
        permission_required("base.delete_companyleaves", raise_exception=True),
        name="dispatch",
    )
    def delete(self, request, pk):
        company_leave = self.get_company_leave(pk)
        refuse_shared_record(request.user, company_leave)
        company_leave.delete()
        return Response(status=200)


class HolidayGetCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @method_decorator(
        permission_required("base.view_holidays", raise_exception=True), name="dispatch"
    )
    def get(self, request):
        holiday = Holidays.objects.all().order_by("-id")
        paginator = HorillaPageNumberPagination()
        page = paginator.paginate_queryset(holiday, request)
        serializer = HoildaySerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(
        permission_required("base.add_holidays", raise_exception=True), name="dispatch"
    )
    def post(self, request):
        company = company_of_new_record(request.user)
        serializer = HoildaySerializer(data=request.data, context={"company": company})
        if serializer.is_valid():
            serializer.save(company_id=company)
            return Response(serializer.data, status=201)
        return Response(serializer.errors, status=400)


class HolidayGetUpdateDeleteAPIView(APIView):

    def get_holiday(self, pk):
        try:
            return Holidays.objects.get(pk=pk)
        except Holidays.DoesNotExist as e:
            raise serializers.ValidationError(e)

    @method_decorator(
        permission_required("base.view_holidays", raise_exception=True), name="dispatch"
    )
    def get(self, request, pk):
        holiday = self.get_holiday(pk)
        serializer = HoildaySerializer(holiday)
        return Response(serializer.data, status=200)

    @method_decorator(
        permission_required("base.change_holidays", raise_exception=True),
        name="dispatch",
    )
    def put(self, request, pk):
        holiday = self.get_holiday(pk)
        refuse_shared_record(request.user, holiday)
        serializer = HoildaySerializer(holiday, data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=201)
        return Response(serializer.errors, status=400)

    @method_decorator(
        permission_required("base.delete_holidays", raise_exception=True),
        name="dispatch",
    )
    def delete(self, request, pk):
        holiday = self.get_holiday(pk)
        refuse_shared_record(request.user, holiday)
        holiday.delete()
        return Response(status=200)


def _leave_condition_approvers(leave_request):
    """
    The managers a multiple-approval condition nominated for this request.

    They approve in sequence and are frequently neither the requester's
    reporting manager nor holders of ``leave.change_leaverequest``, so the
    scoped manager test on its own would shut the chain out.
    """
    conditional = leave_request.multiple_approvals()
    return conditional["managers"] if conditional else []


class LeaveRequestApproveAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_request(self, pk):
        try:
            return LeaveRequest.objects.get(pk=pk)
        except LeaveRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def leave_approve_calculation(self, leave_request, available_leave):
        charge_leave_request(leave_request, available_leave)
        available_leave.save()

    def leave_multiple_approve(self, request, leave_request, available_leave):
        if request.user.is_superuser:
            LeaveRequestConditionApproval.objects.filter(
                leave_request_id=leave_request
            ).update(is_approved=True)
            self.leave_approve_calculation(leave_request, available_leave)
            leave_request.status = "approved"
            leave_request.save()
        else:
            conditional_requests = leave_request.multiple_approvals()
            approver = [
                manager
                for manager in conditional_requests["managers"]
                if manager.employee_user_id == request.user
            ]
            condition_approval = LeaveRequestConditionApproval.objects.filter(
                manager_id=approver[0], leave_request_id=leave_request
            ).first()
            condition_approval.is_approved = True
            condition_approval.save()
            if approver[0] == conditional_requests["managers"][-1]:
                self.leave_approve_calculation(leave_request, available_leave)
                leave_request.status = "approved"
                leave_request.save()

    @approver_permission_required(
        LeaveRequest,
        "leave.change_leaverequest",
        designated_approvers=_leave_condition_approvers,
    )
    def put(self, request, pk):
        leave_request = self.get_leave_request(pk)
        if leave_request.status == "cancel_requested":
            # Re-approving would deduct the days a second time.
            raise serializers.ValidationError(
                _("Decide on the pending cancellation request instead.")
            )
        serializer = LeaveRequestApproveSerializer(leave_request, data=request.data)
        if serializer.is_valid():
            available_leave = serializer.validated_data.get("available_leave")
            if not leave_request.multiple_approvals():
                self.leave_approve_calculation(leave_request, available_leave)
                leave_request.status = "approved"
                leave_request.save()
            else:
                self.leave_multiple_approve(request, leave_request, available_leave)
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=leave_request.employee_id.employee_user_id,
                    verb=gettext_noop("Your Leave request has been approved"),
                    icon="people-circle",
                    redirect=f"/leave/user-request-view?id={leave_request.id}",
                    api_redirect=f"/api/leave/user-request/{leave_request.id}",
                )
            return Response(status=200)
        return Response(serializer.errors, status=400)


class LeaveRequestRejectAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_request(self, pk):
        try:
            return LeaveRequest.objects.get(pk=pk)
        except LeaveRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def leave_calculation(self, leave_request, employee_id):
        leave_type_id = leave_request.leave_type_id
        available_leave = AvailableLeave.objects.get(
            leave_type_id=leave_type_id, employee_id=employee_id
        )
        refund_leave_days(leave_request, available_leave)
        available_leave.save()
        leave_request.status = "rejected"
        leave_request.save()

    @approver_permission_required(
        LeaveRequest,
        "leave.change_leaverequest",
        designated_approvers=_leave_condition_approvers,
    )
    def put(self, request, pk):
        leave_request = self.get_leave_request(pk)
        employee_id = request.user.employee_get
        if leave_request.status == "cancel_requested":
            raise serializers.ValidationError(
                _("Decide on the pending cancellation request instead.")
            )
        if leave_request.status != "rejected":
            reason = reject_reason_from(request)
            if reason:
                # The field the web reject form fills; saved by
                # leave_calculation below.
                leave_request.reject_reason = reason
            self.leave_calculation(leave_request, employee_id)
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=leave_request.employee_id.employee_user_id,
                    verb=gettext_noop("Your Leave request has been rejected"),
                    icon="people-circle",
                    redirect=f"/leave/user-request-view?id={leave_request.id}",
                    api_redirect=f"/api/leave/user-request/{leave_request.id}/",
                )
            return Response(status=200)
        raise serializers.ValidationError(_("Nothing to reject."))


class LeaveRequestCancelAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_request(self, pk):
        try:
            return LeaveRequest.objects.get(pk=pk)
        except LeaveRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def put(self, request, pk):
        """Request cancellation of an approved leave; a manager decides it."""
        leave_request = self.get_leave_request(pk)
        employee = request.user.employee_get
        if leave_request.employee_id != employee:
            raise serializers.ValidationError(_("Access Denied."))
        reason = reject_reason_from(request) or ""
        leave_request, error = request_leave_cancellation(pk, reason, employee)
        if error:
            raise serializers.ValidationError(error)
        with contextlib.suppress(Exception):
            notify.send(
                employee,
                recipient=employee.get_reporting_manager().employee_user_id,
                verb=gettext_noop(
                    "%(employee)s has requested to cancel an approved leave."
                ),
                verb_params={"employee": str(employee)},
                icon="people-circle",
                redirect=f"/leave/request-view?id={leave_request.id}",
            )
        return Response(status=200)


class LeaveCancellationDecisionAPIView(APIView):
    """Approve or reject a pending leave cancellation request."""

    permission_classes = [IsAuthenticated]
    approve = True

    @approver_permission_required(
        LeaveRequest,
        "leave.change_leaverequest",
        designated_approvers=_leave_condition_approvers,
    )
    def put(self, request, pk):
        leave_request, error = decide_leave_cancellation(
            pk,
            self.approve,
            request.user.employee_get,
            "" if self.approve else (reject_reason_from(request) or ""),
        )
        if error:
            raise serializers.ValidationError(error)
        with contextlib.suppress(Exception):
            notify.send(
                request.user.employee_get,
                recipient=leave_request.employee_id.employee_user_id,
                verb=(
                    gettext_noop("Your leave cancellation request has been approved.")
                    if self.approve
                    else gettext_noop(
                        "Your leave cancellation request has been rejected."
                    )
                ),
                icon="people-circle",
                redirect=f"/leave/user-request-view?id={leave_request.id}",
                api_redirect=f"/api/leave/user-request/{leave_request.id}/",
            )
        return Response(status=200)


class LeaveCancellationRejectAPIView(LeaveCancellationDecisionAPIView):
    approve = False


class LeaveAllocationApproveAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_allocation_request(self, pk):
        try:
            return LeaveAllocationRequest.objects.get(pk=pk)
        except LeaveAllocationRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def approve_calculations(self, leave_allocation_request):
        available_leave = AvailableLeave.objects.get_or_create(
            employee_id=leave_allocation_request.employee_id,
            leave_type_id=leave_allocation_request.leave_type_id,
        )[0]
        available_leave.available_days += leave_allocation_request.requested_days
        available_leave.save()

    # Approving credits requested_days straight onto the requester's balance,
    # so this needs a second person who actually manages them -- not
    # manager_permission_required, which passes anyone who manages anybody and
    # let a manager approve their own allocation (GHSA-gc35-jfv9-r3cm).
    @approver_permission_required(
        LeaveAllocationRequest, "leave.change_leaveallocationrequest"
    )
    def put(self, request, pk):
        leave_allocation_request = self.get_leave_allocation_request(pk)
        if leave_allocation_request.status == "requested":
            self.approve_calculations(leave_allocation_request)
            leave_allocation_request.status = "approved"
            leave_allocation_request.save()
            return Response(status=200)
        raise serializers.ValidationError(_("Access Denied."))


class LeaveAllocationRequestRejectAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_allocation_request(self, pk):
        try:
            return LeaveAllocationRequest.objects.get(pk=pk)
        except LeaveAllocationRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def reject_calculation(self, leave_allocation_request):
        if leave_allocation_request.status == "approved":
            leave_type = leave_allocation_request.leave_type_id
            requested_days = leave_allocation_request.requested_days
            available_leave = AvailableLeave.objects.filter(
                leave_type_id=leave_type,
                employee_id=leave_allocation_request.employee_id,
            ).first()
            available_leave.available_days = max(
                0, available_leave.available_days - requested_days
            )
            available_leave.save()

    # Rejecting an already-approved allocation subtracts the days again, so the
    # same gate applies: an unscoped manager could zero out another employee's
    # balance. Not in the report, same decorator, same reach.
    @approver_permission_required(
        LeaveAllocationRequest, "leave.change_leaveallocationrequest"
    )
    def put(self, request, pk):
        leave_allocation_request = self.get_leave_allocation_request(pk)
        if leave_allocation_request.status != "rejected":
            self.reject_calculation(leave_allocation_request)
            leave_allocation_request.status = "rejected"
            reason = reject_reason_from(request)
            if reason:
                leave_allocation_request.reject_reason = reason
            leave_allocation_request.save()
            return Response(status=200)
        raise serializers.ValidationError(_("Access Denied."))


class LeaveRequestBulkApproveDeleteAPIview(APIView):
    permission_classes = [IsAuthenticated]

    def get_leave_requests(self, request, approving=False):
        try:
            leave_request_ids = request.data.getlist("leave_request_id")
        except Exception as e:
            raise serializers.ValidationError(
                {"leave_request_id": [_("This field is required")]}
            )
        leave_requests = LeaveRequest.objects.filter(id__in=leave_request_ids)
        if approving:
            # Only a pending request is approved: rejected, cancelled and
            # cancel-requested ones were charged or refunded already.
            leave_requests = leave_requests.filter(status="requested")
        else:
            leave_requests = leave_requests.exclude(
                status__in=["reject", "cancelled", "approved"]
            )
        if leave_requests:
            return leave_requests
        raise serializers.ValidationError(_("Nothing to approve"))

    def scoped_to_caller(self, request, leave_requests, approving):
        """
        Narrow a bulk action to the requests this caller may actually act on.

        The by-pk approve and reject endpoints name their target and are scoped
        by decorator; this one takes a list of ids from the body, so the same
        rule has to be applied per record or the bulk route is simply the
        unscoped version of the endpoint next door (GHSA-97wm-28fj-g4pj).
        """
        employee = request.user.employee_get
        perm = "leave.change_leaverequest" if approving else "leave.delete_leaverequest"
        if request.user.has_perm(perm):
            return leave_requests

        allowed = []
        for leave_request in leave_requests:
            own = leave_request.employee_id == employee
            if approving:
                # Never your own, exactly as the single-record endpoint.
                if own:
                    continue
                if check_manager(
                    employee, leave_request
                ) or employee in _leave_condition_approvers(leave_request):
                    allowed.append(leave_request.pk)
            elif own or check_manager(employee, leave_request):
                allowed.append(leave_request.pk)
        return leave_requests.filter(pk__in=allowed)

    def leave_approve_calculation(self, leave_request, available_leave):
        charge_leave_request(leave_request, available_leave)
        available_leave.save()

    @manager_permission_required("leave.change_leaverequest")
    def put(self, request):
        leave_requests = self.scoped_to_caller(
            request, self.get_leave_requests(request, approving=True), approving=True
        )
        for leave_request in leave_requests:
            employee_id = leave_request.employee_id
            leave_type_id = leave_request.leave_type_id
            available_leave = AvailableLeave.objects.get(
                leave_type_id=leave_type_id, employee_id=employee_id
            )
            if forecast.check(
                available_leave,
                leave_request.end_date,
                leave_request.requested_days,
                exclude=leave_request,
            ).ok:
                if leave_request.multiple_approvals():
                    # A request with an approval chain advances one approver at
                    # a time, exactly as the single-record endpoint does; only
                    # the last approver (or a superuser) finishes it.
                    in_chain = (
                        request.user.is_superuser
                        or request.user.employee_get
                        in (_leave_condition_approvers(leave_request))
                    )
                    if in_chain:
                        LeaveRequestApproveAPIView().leave_multiple_approve(
                            request, leave_request, available_leave
                        )
                    continue
                self.leave_approve_calculation(leave_request, available_leave)
                leave_request.status = "approved"
                leave_request.save()
        return Response(status=200)

    @manager_permission_required("leave.delete_leaverequest")
    def delete(self, request):
        leave_requests = self.scoped_to_caller(
            request, self.get_leave_requests(request), approving=False
        )
        leave_requests.delete()
        return Response(status=200)


class EmployeeLeaveAllocationGetCreateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_class = LeaveAllocationRequestFilter
    queryset = LeaveAllocationRequest.objects.none()  # For drf-yasg schema generation

    def get_queryset(self):
        # Handle schema generation for DRF-YASG
        if getattr(self, "swagger_fake_view", False):
            return LeaveAllocationRequest.objects.none()
        if not self.request.user.is_authenticated:
            return LeaveAllocationRequest.objects.none()
        employee = self.request.user.employee_get
        return employee.leaveallocationrequest_set.all().order_by("-id")

    def get_user(self, request):
        user = request.user
        if isinstance(user, AnonymousUser):
            raise Http404("AnonymousUser")
        return user

    def get(self, request):
        employee = self.get_user(request).employee_get
        allocation_requests = employee.leaveallocationrequest_set.all().order_by("-id")
        filterset = self.filterset_class(request.GET, queryset=allocation_requests)
        paginator = HorillaPageNumberPagination()
        field_name = request.GET.get("groupby_field", None)
        if field_name:
            url = request.build_absolute_uri()
            return groupby_queryset(request, url, field_name, filterset.qs)
        page = paginator.paginate_queryset(filterset.qs, request)
        serializer = LeaveAllocationRequestGetSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def post(self, request):
        data = request.data
        employee_id = self.get_user(request).employee_get.id
        if isinstance(data, QueryDict):
            data = data.dict()
        data["employee_id"] = employee_id
        data["created_by"] = employee_id
        serializer = LeaveAllocationRequestCreateSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response(status=200)
        return Response(serializer.errors, status=400)


class EmployeeLeaveAllocationUpdateDeleteAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_allocation_request(self, request, pk):
        user = request.user
        if isinstance(user, AnonymousUser):
            raise Http404("AnonymousUser")
        try:
            allocation_request = LeaveAllocationRequest.objects.get(id=pk)
            if allocation_request.employee_id == user.employee_get:
                return allocation_request
        except LeaveAllocationRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def put(self, request, pk):
        allocation_request = self.get_allocation_request(request, pk)
        if allocation_request.status == "requested":
            data = request.data
            employee_id = request.user.employee_get.id
            if isinstance(data, QueryDict):
                data = data.dict()
            data["employee_id"] = employee_id
            data["created_by"] = employee_id
            serializer = LeaveAllocationRequestSerilaizer(allocation_request, data=data)
            if serializer.is_valid():
                allocation_request = serializer.save()
                return Response(
                    LeaveAllocationRequestGetSerializer(allocation_request).data,
                    status=201,
                )
            return Response(serializer.errors, status=400)
        raise serializers.ValidationError({"error": _("Access Denied..")})
        return Response(status=200)

    def delete(self, request, pk):
        allocation_request = self.get_allocation_request(request, pk)
        if allocation_request.status == "requested":
            allocation_request.delete()
            return Response(status=200)
        raise serializers.ValidationError({"error": _("Access Denied..")})


class LeaveRequestedApprovedCountAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @manager_permission_required("leave.view_leaverequest")
    def get(self, request):
        leave_requests = LeaveRequest.objects.all()
        multiple_approvals = filter_conditional_leave_request(request)
        queryset = (
            filtersubordinates(request, leave_requests, "leave.view_leaverequest")
            | multiple_approvals
        )
        requested = queryset.filter(status="requested").count()
        approved = queryset.filter(status="approved").count()
        data = {"requested": requested, "approved": approved}
        return Response(data, status=200)


class EmployeeAvailableLeaveTypeGetAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_employee(self, pk):
        try:
            return Employee.objects.get(pk=pk)
        except Employee.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def get(self, request, pk):
        if not may_see_leave_balance(request, pk):
            return Response({"error": _("You don't have permission")}, status=403)
        employee = self.get_employee(pk)
        available_leave = employee.available_leave.all()
        leave_type_ids = available_leave.values_list("leave_type_id", flat=True)
        leave_types = LeaveType.objects.filter(id__in=leave_type_ids)
        paginator = HorillaPageNumberPagination()
        page = paginator.paginate_queryset(leave_types, request)
        serializer = LeaveTypeAllGetSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class LeaveTypeGetPermissionCheckAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @method_decorator(
        permission_required("leave.add_leavetype", raise_exception=True),
        name="dispatch",
    )
    def get(self, request):
        return Response(status=200)


class LeaveAllocationGetPermissionCheckAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @manager_permission_required("leave.view_leaveallocationrequest")
    def get(self, request):
        return Response(status=200)


class LeaveRequestGetPermissionCheckAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @manager_permission_required("leave.view_leaverequest")
    def get(self, request):
        return Response(status=200)


class LeaveAssignGetPermissionCheckAPIView(APIView):
    permission_classes = [IsAuthenticated]

    @method_decorator(
        permission_required("leave.view_availableleave", raise_exception=True),
        name="dispatch",
    )
    def get(self, request):
        return Response(status=200)


class LeavePermissionCheckAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        leave_type = LeaveTypeGetPermissionCheckAPIView()
        leave_allocation = LeaveAllocationGetPermissionCheckAPIView()
        leave_request = LeaveRequestGetPermissionCheckAPIView()
        leave_assign = LeaveAssignGetPermissionCheckAPIView()
        perm_list = []
        try:
            if leave_type.get(request).status_code == 200:
                perm_list.append("leave_type")
        except:
            pass
        try:
            if leave_allocation.get(request).status_code == 200:
                perm_list.append("leave_allocation")
        except:
            pass
        try:
            if leave_request.get(request).status_code == 200:
                perm_list.append("leave_request")
                perm_list.append("leave_overview")
        except:
            pass
        try:
            if leave_assign.get(request).status_code == 200:
                perm_list.append("leave_assign")
        except:
            pass
        return Response({"perm_list": perm_list}, status=200)
