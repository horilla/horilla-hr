"""
admin.py

This page is used to register base models with admins site.
"""

from django.contrib import admin

from base.models import (
    Announcement,
    Attachment,
    AttendanceAllowedIP,
    Company,
    CompanyGroupAssignment,
    CompanyLeaves,
    DashboardEmployeeCharts,
    DefaultExportPermission,
    Department,
    DynamicEmailConfiguration,
    DynamicPagination,
    EmailLog,
    EmployeeShift,
    EmployeeShiftDay,
    EmployeeShiftSchedule,
    EmployeeType,
    Holidays,
    JobPosition,
    JobRole,
    MultipleApprovalCondition,
    MultipleApprovalManagers,
    PenaltyAccounts,
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    ShiftRequest,
    ShiftRequestComment,
    Tags,
    WorkType,
    WorkTypeRequest,
    WorkTypeRequestComment,
)
from horilla.decision_admin import DecisionAdmin
from horilla.history_admin import HistoryAdmin
from horilla.secret_fields import admin_with_secrets

# Register your models here.

admin.site.register(CompanyGroupAssignment)
admin.site.register(Company)
admin.site.register(Department, HistoryAdmin)
admin.site.register(JobPosition)
admin.site.register(JobRole)
admin.site.register(EmployeeShift)
admin.site.register(EmployeeShiftSchedule)
admin.site.register(EmployeeShiftDay)
admin.site.register(EmployeeType)
admin.site.register(WorkType)
admin.site.register(RotatingWorkType)
admin.site.register(RotatingWorkTypeAssign)
admin.site.register(RotatingShift)
admin.site.register(RotatingShiftAssign)


@admin.register(ShiftRequest)
class ShiftRequestAdmin(DecisionAdmin):
    decision_fields = (
        "approved",
        "canceled",
        "reallocate_approved",
        "reallocate_canceled",
        "shift_changed",
    )


@admin.register(WorkTypeRequest)
class WorkTypeRequestAdmin(DecisionAdmin):
    decision_fields = ("approved", "canceled", "work_type_changed")


admin.site.register(Tags)
admin.site.register(
    DynamicEmailConfiguration, admin_with_secrets("password", destinations=["host"])
)
admin.site.register(MultipleApprovalManagers)
admin.site.register(ShiftRequestComment)
admin.site.register(WorkTypeRequestComment)
admin.site.register(DynamicPagination)
admin.site.register(Announcement)
admin.site.register(Attachment)
admin.site.register(EmailLog)
admin.site.register(DashboardEmployeeCharts)
admin.site.register(Holidays)
admin.site.register(CompanyLeaves)
admin.site.register(PenaltyAccounts)
admin.site.register(MultipleApprovalCondition)
admin.site.register(AttendanceAllowedIP)
admin.site.register(DefaultExportPermission)
