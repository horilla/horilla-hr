"""
admin.py

This page is used to register attendance models with admins site.
"""

from django.contrib import admin

from horilla.decision_admin import DecisionAdmin

from .models import (
    Attendance,
    AttendanceActivity,
    AttendanceLateComeEarlyOut,
    AttendanceOverTime,
    AttendanceRequestComment,
    AttendanceValidationCondition,
    GraceTime,
    WorkRecords,
)

# Register your models here.


@admin.register(Attendance)
class AttendanceAdmin(DecisionAdmin):
    decision_fields = (
        "attendance_validated",
        "attendance_overtime_approve",
        "approved_overtime_second",
        "is_validate_request",
        "is_validate_request_approved",
        "approved_by",
        "request_type",
    )


@admin.register(AttendanceOverTime, WorkRecords)
class HourAccountAdmin(DecisionAdmin):
    pass


admin.site.register(AttendanceActivity)
admin.site.register(AttendanceLateComeEarlyOut)
admin.site.register(AttendanceValidationCondition)
admin.site.register(GraceTime)
admin.site.register(AttendanceRequestComment)
