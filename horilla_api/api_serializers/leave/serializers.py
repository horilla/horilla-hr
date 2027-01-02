from datetime import date

from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from base.models import CompanyLeaves, Holidays
from employee.models import Employee
from horilla import horilla_middlewares
from horilla_api.api_serializers.scoped import ScopedModelSerializer, ScopedRelatedField
from leave import forecast
from leave.methods import calculate_requested_days, leave_too_long
from leave.models import *
from leave.services import lock_waiting


def check_with_the_model(model, instance, data):
    """
    Hold what was sent to the checks of the model, ``clean()``, which the web form runs too. ``instance`` is the
    record being edited; the fields that were not sent keep their value. A message about a field is answered under
    that field, any other one under ``non_field_errors``.
    """
    candidate = model()
    if instance is not None:
        for field in model._meta.concrete_fields:
            setattr(candidate, field.attname, getattr(instance, field.attname))
    for name, value in data.items():
        setattr(candidate, name, value)
    try:
        candidate.clean()
    except ModelValidationError as error:
        if hasattr(error, "error_dict"):
            raise serializers.ValidationError(error.message_dict)
        raise serializers.ValidationError(error.messages)


class WaitingOnly:
    """A request is edited only while it waits for a decision, also when it is decided during the edit."""

    def update(self, instance, validated_data):
        with transaction.atomic():
            if not lock_waiting(instance):
                raise serializers.ValidationError({"error": _("Access Denied..")})
            return super().update(instance, validated_data)


def leave_Validations(self, data):
    start_date = data.get("start_date")
    end_date = data.get("end_date")
    start_date_breakdown = (
        data.get("start_date_breakdown")
        if data.get("start_date_breakdown") is not None
        else "full_day"
    )
    end_date_breakdown = (
        data.get("end_date_breakdown")
        if data.get("end_date_breakdown") is not None
        else "full_day"
    )
    too_long = leave_too_long(start_date, end_date)
    if too_long:
        raise serializers.ValidationError({"end_date": [too_long]})
    employee = data.get("employee_id")
    leave_type_id = data.get("leave_type_id")
    attachment = data.get("attachment") or getattr(self.instance, "attachment", None)
    available_leave = (
        AvailableLeave.objects.filter(
            leave_type_id=leave_type_id, employee_id=employee
        )[0]
        if AvailableLeave.objects.filter(
            leave_type_id=leave_type_id, employee_id=employee
        ).exists()
        else None
    )
    if not available_leave:
        raise serializers.ValidationError(
            _("Employee is not assigned with leave type %(leave_type)s.")
            % {"leave_type": leave_type_id}
        )

    notice = leave_type_id.notice_error(
        employee, start_date, end_date, getattr(self.instance, "pk", None)
    )
    if notice:
        raise serializers.ValidationError({"start_date": [notice]})

    requested_days = calculate_requested_days(
        start_date, end_date, start_date_breakdown, end_date_breakdown
    )
    effective_requested_days = cal_effective_requested_days(
        start_date=start_date,
        end_date=end_date,
        leave_type_id=leave_type_id,
        requested_days=requested_days,
        start_date_breakdown=start_date_breakdown,
        end_date_breakdown=end_date_breakdown,
        employee=employee,
    )

    errors = {}
    # checking if there is any requested days is overlapping with the existing leave request
    # Cancelled and rejected requests don't hold the dates -- the same rule
    # LeaveRequest.clean() applies on the web.
    leave_requests = employee.leaverequest_set.filter(
        start_date__lte=end_date, end_date__gte=start_date
    ).exclude(status__in=["cancelled", "rejected"])
    if self.instance:
        leave_requests = leave_requests.exclude(id=self.instance.id)
    if leave_requests:
        raise serializers.ValidationError(
            _("There is already a leave request for this date range.")
        )

    # Past-date restriction -- mirrors LeaveRequest.clean() on the web
    request = getattr(horilla_middlewares._thread_locals, "request", None)
    if request and not request.user.is_superuser:
        emp_company = getattr(
            getattr(employee, "employee_work_info", None), "company_id", None
        )
        restrict = EmployeePastLeaveRestrict.objects.filter(
            enabled=True, company_id=emp_company
        ).first()
        if restrict and start_date < date.today():
            raise serializers.ValidationError(
                _("Requests cannot be made for past dates.")
            )

    # checking if the end date is less than the start date
    if not start_date <= end_date:
        errors["end_date"] = [_("End date should not be less than start date.")]

    if start_date == end_date and start_date_breakdown != end_date_breakdown:
        raise serializers.ValidationError(
            _("There is a mismatch in the breakdown of the start date and end date.")
        )

    # The balance held now, or failing that the balance of the end date after the resets before it (the same
    # rule as the web form), with the other waiting requests counted.
    if not forecast.check(
        available_leave,
        end_date,
        effective_requested_days,
        exclude=self.instance,
        include_pending=True,
    ).ok:
        raise serializers.ValidationError(
            _("Employee doesn't have enough leave days..")
        )

    if leave_type_id.require_attachment == "yes" and not attachment:
        errors["attachment"] = [_("This field is required.")]

    if errors:
        raise serializers.ValidationError(errors)

    # The rest of the rules of the web form: restricted days, no day left after the days off, ...
    check_with_the_model(LeaveRequest, self.instance, data)


class GetAvailableLeaveTypeSerializer(ScopedModelSerializer):
    leave_type_id = serializers.SerializerMethodField()
    icon = serializers.SerializerMethodField()
    total_leave_days = serializers.SerializerMethodField()

    class Meta:
        model = AvailableLeave
        fields = [
            "id",
            "leave_type_id",
            "icon",
            "available_days",
            "carryforward_days",
            "total_leave_days",
        ]

    def get_leave_type_id(self, obj):
        if obj.leave_type_id:
            return LeaveTypeAllGetSerializer(obj.leave_type_id).data
        return None

    def get_icon(self, obj):
        try:
            return obj.leave_type_id.icon.url
        except:
            return None

    def get_total_leave_days(self, obj):
        return obj.available_days + obj.carryforward_days


class userLeaveRequestGetAllSerilaizer(ScopedModelSerializer):
    leave_type_id = serializers.SerializerMethodField()

    class Meta:
        model = LeaveRequest
        exclude = [
            "requested_date",
            "description",
            "attachment",
            "approved_available_days",
            "approved_carryforward_days",
            "created_at",
            "reject_reason",
            "employee_id",
            "created_by",
        ]

    def get_leave_type_id(self, obj):
        if obj.leave_type_id:
            return LeaveTypeAllGetSerializer(obj.leave_type_id).data
        return None


class UserLeaveRequestGetSerilaizer(ScopedModelSerializer):
    leave_type_id = serializers.SerializerMethodField()

    class Meta:
        model = LeaveRequest
        exclude = [
            "requested_date",
            "approved_available_days",
            "approved_carryforward_days",
            "created_at",
            "reject_reason",
            "employee_id",
            "created_by",
        ]

    def get_leave_type_id(self, obj):
        if obj.leave_type_id:
            return LeaveTypeAllGetSerializer(obj.leave_type_id).data
        return None


class LeaveRequestCreateUpdateSerializer(WaitingOnly, ScopedModelSerializer):

    class Meta:
        model = LeaveRequest
        fields = [
            "employee_id",
            "leave_type_id",
            "start_date",
            "start_date_breakdown",
            "end_date",
            "end_date_breakdown",
            "description",
            "attachment",
        ]

    def validate(self, data):
        leave_Validations(self, data)
        return data


class LeaveTypeGetCreateSerilaizer(ScopedModelSerializer):
    class Meta:
        model = LeaveType
        fields = "__all__"

    def validate(self, data):
        reset = data.get("reset")
        reset_based = data.get("reset_based")
        reset_month = data.get("reset_month")
        reset_day = data.get("reset_day")
        reset_weekday = data.get("reset_weekday")
        carryforward_type = data.get("carryforward_type")
        carryforward_max = data.get("carryforward_max")
        if reset == True:
            if reset_based == None:
                raise serializers.ValidationError(
                    {"reset_based": [_("This field is required.")]}
                )
            elif reset_based == "yearly" and reset_month == None:
                raise serializers.ValidationError(
                    {"reset_month": [_("This field is required.")]}
                )
            elif reset_based in ["yearly", "monthly"] and reset_day == "":
                raise serializers.ValidationError(
                    {"reset_day": [_("This field is required.")]}
                )
            elif reset_based == "weekly" and reset_weekday == None:
                raise serializers.ValidationError(
                    {"reset_weekday": [_("This field is required.")]}
                )
            # elif carryforward_type in ['carryforward', 'carryforward expire'] and carryforward_max
        return data


class LeaveTypeAllGetSerializer(ScopedModelSerializer):
    # "yes" or "no": lets a client ask for the file up front instead of finding out on submit.
    class Meta:
        model = LeaveType
        fields = ["id", "name", "icon", "require_attachment"]


class LeaveAllocationRequestCreateSerializer(ScopedModelSerializer):
    requested_days = serializers.FloatField(required=True)

    class Meta:
        model = LeaveAllocationRequest
        fields = [
            "leave_type_id",
            "employee_id",
            "requested_days",
            "created_by",
            "description",
            "attachment",
        ]

    def validate(self, data):
        check_with_the_model(LeaveAllocationRequest, self.instance, data)
        return data


class AssignLeaveCreateSerializer(serializers.Serializer):
    leave_type_ids = ScopedRelatedField(many=True, queryset=LeaveType.objects.all())
    employee_ids = ScopedRelatedField(many=True, queryset=Employee.objects.all())

    def validate_leave_type_ids(self, value):
        if not value:
            raise serializers.ValidationError(
                {"leave_type_ids": [_("This field is required.")]}
            )
        return value

    def validate_employee_ids(self, value):
        if not value:
            raise serializers.ValidationError(
                {"employee_ids": [_("This field is required.")]}
            )
        return value


class AssignLeaveGetSerializer(ScopedModelSerializer):

    employee_id = serializers.SerializerMethodField()
    leave_type_id = serializers.SerializerMethodField()

    class Meta:
        model = AvailableLeave
        exclude = ["reset_date", "expired_date"]

    def get_employee_id(self, obj):
        employee = obj.employee_id
        if employee:
            return EmployeeGetSerializer(employee).data
        return None

    def get_leave_type_id(self, obj):
        if obj.leave_type_id:
            return LeaveTypeAllGetSerializer(obj.leave_type_id).data
        return None


class EmployeeGetSerializer(ScopedModelSerializer):
    full_name = serializers.SerializerMethodField()

    class Meta:
        model = Employee
        fields = ["id", "full_name", "employee_profile", "badge_id"]

    def get_full_name(self, obj):
        return obj.get_full_name()


class AvailableLeaveUpdateSerializer(ScopedModelSerializer):
    available_days = serializers.FloatField(required=True)

    class Meta:
        model = AvailableLeave
        fields = ["available_days", "carryforward_days"]


class LeaveRequestGetAllSerilaizer(ScopedModelSerializer):
    employee_id = serializers.SerializerMethodField()
    leave_type_id = serializers.SerializerMethodField()
    multiple_approve = serializers.SerializerMethodField()

    class Meta:
        model = LeaveRequest
        exclude = [
            "requested_date",
            "description",
            "attachment",
            "approved_available_days",
            "approved_carryforward_days",
            "created_at",
            "reject_reason",
            "created_by",
        ]

    def get_employee_id(self, obj):
        employee = obj.employee_id
        if employee:
            return EmployeeGetSerializer(employee).data
        return None

    def get_leave_type_id(self, obj):
        if obj.leave_type_id:
            return LeaveTypeAllGetSerializer(obj.leave_type_id).data
        return None

    def get_multiple_approve(self, obj):
        approvals = LeaveRequestConditionApproval.objects.filter(leave_request_id=obj)
        employee = self.context["request"].user.employee_get
        if approvals and obj.status == "requested":
            is_approved = approvals.filter(is_approved=True)
            count = f"{is_approved.count()} / {approvals.count()}"
            is_approved = (
                True if is_approved.filter(manager_id=employee).exists() else False
            )
            return {"count": count, "is_approved": is_approved}
        return None


class LeaveRequestGetSerilaizer(ScopedModelSerializer):
    employee_id = serializers.SerializerMethodField()
    leave_type_id = serializers.SerializerMethodField()
    multiple_approve = serializers.SerializerMethodField()

    class Meta:
        model = LeaveRequest
        exclude = [
            "requested_date",
            "approved_available_days",
            "approved_carryforward_days",
            "created_at",
            "reject_reason",
            "created_by",
        ]

    def get_employee_id(self, obj):
        employee = obj.employee_id
        if employee:
            return EmployeeGetSerializer(employee).data
        return None

    def get_leave_type_id(self, obj):
        if obj.leave_type_id:
            return LeaveTypeAllGetSerializer(obj.leave_type_id).data
        return None

    def get_multiple_approve(self, obj):
        approvals = LeaveRequestConditionApproval.objects.filter(leave_request_id=obj)
        employee = self.context["request"].user.employee_get
        if approvals and obj.status == "requested":
            is_approved = approvals.filter(is_approved=True)
            count = f"{is_approved.count()} / {approvals.count()}"
            is_approved = (
                True if is_approved.filter(manager_id=employee).exists() else False
            )
            return {"count": count, "is_approved": is_approved}
        return None


class LeaveAllocationRequestSerilaizer(WaitingOnly, ScopedModelSerializer):
    class Meta:
        model = LeaveAllocationRequest
        exclude = [
            "requested_date",
            "status",
            "created_by",
            "created_at",
            "reject_reason",
        ]

    def validate(self, data):
        check_with_the_model(LeaveAllocationRequest, self.instance, data)
        return data


class LeaveAllocationRequestGetSerializer(ScopedModelSerializer):
    employee_id = serializers.SerializerMethodField()
    leave_type_id = serializers.SerializerMethodField()
    created_by = serializers.SerializerMethodField()

    class Meta:
        model = LeaveAllocationRequest
        exclude = ["requested_date", "created_at", "reject_reason"]

    def get_employee_id(self, obj):
        employee = obj.employee_id
        if employee:
            return EmployeeGetSerializer(employee).data
        return None

    def get_leave_type_id(self, obj):
        if obj.leave_type_id:
            return LeaveTypeAllGetSerializer(obj.leave_type_id).data
        return None

    def get_created_by(self, obj):
        created_by = obj.created_by
        if created_by:
            return EmployeeGetSerializer(created_by).data
        return None


class CompanyLeaveSerializer(ScopedModelSerializer):
    class Meta:
        model = CompanyLeaves
        exclude = ["company_id"]


class HoildaySerializer(ScopedModelSerializer):
    class Meta:
        model = Holidays
        exclude = ["company_id"]

    def validate(self, data):
        start_date = data.get("start_date")
        end_date = data.get("end_date")
        if end_date and not start_date <= end_date:
            raise serializers.ValidationError(
                {"end_date": [_("End date should not be less than start date.")]}
            )
        # The company is not in the body: a new holiday is for the caller's company.
        duplicates = Holidays.objects.entire().filter(
            company_id=(
                self.instance.company_id
                if self.instance
                else self.context.get("company")
            ),
            start_date=start_date or getattr(self.instance, "start_date", None),
            end_date=end_date,
        )
        if self.instance:
            duplicates = duplicates.exclude(pk=self.instance.pk)
        if end_date is not None and duplicates.exists():
            raise serializers.ValidationError(
                _("A holiday already exists for this date range.")
            )
        return data
