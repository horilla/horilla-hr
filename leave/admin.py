"""
Module for registering LeaveType, LeaveRequest, AvailableLeave
models with the Django admin site.
"""

from django.apps import apps
from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from leave.forms import LeaveTypeAdminForm

from .models import (
    AvailableLeave,
    LeaveAllocationRequest,
    LeaveallocationrequestComment,
    LeaveGeneralSetting,
    LeaveRequest,
    LeaverequestComment,
    LeaveRequestConditionApproval,
    LeaveType,
    RestrictLeave,
)


class LeaveTypeAdmin(admin.ModelAdmin):
    form = LeaveTypeAdminForm


class RequestAdmin(admin.ModelAdmin):
    """
    A request is decided on its own page, which also moves the balance. Here its state is only read, and a decided
    one is neither edited nor deleted.
    """

    readonly_fields = ("status",)

    def has_change_permission(self, request, obj=None):
        if obj is not None and obj.status != "requested":
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.status != "requested":
            return False
        return super().has_delete_permission(request, obj)

    def delete_queryset(self, request, queryset):
        for record in queryset.filter(status="requested"):
            record.delete()


class LeaveRequestAdmin(RequestAdmin):
    readonly_fields = (
        "status",
        "approved_available_days",
        "approved_carryforward_days",
        "provided_cycle",
    )


class ApprovalStageAdmin(admin.ModelAdmin):
    """A stage is approved by its manager, on the page of the request."""

    readonly_fields = ("is_approved", "is_rejected")


class LeaveAllocationRequestAdmin(RequestAdmin, SimpleHistoryAdmin):
    pass


# Register your models here.
admin.site.register(LeaveType, LeaveTypeAdmin)
admin.site.register(LeaveRequest, LeaveRequestAdmin)
admin.site.register(AvailableLeave)
admin.site.register(LeaveAllocationRequest, LeaveAllocationRequestAdmin)
admin.site.register(LeaveRequestConditionApproval, ApprovalStageAdmin)
admin.site.register(LeaverequestComment)
admin.site.register(LeaveallocationrequestComment)
admin.site.register(RestrictLeave)
admin.site.register(LeaveGeneralSetting)
if apps.is_installed("attendance"):
    from .models import CompensatoryLeaveRequest

    admin.site.register(CompensatoryLeaveRequest, RequestAdmin)
