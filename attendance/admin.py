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
    PunchLog,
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


@admin.register(PunchLog)
class PunchLogAdmin(DecisionAdmin):
    """Shows archived punches too, and can bring them back; the own punches are for somebody else."""

    list_display = (
        "employee_id",
        "punch_time",
        "punch_code",
        "source",
        "pair_status",
        "archived_at",
    )
    list_filter = ("source", "punch_code", ("archived_at", admin.EmptyFieldListFilter))
    actions = ["restore_punches"]

    def get_queryset(self, request):
        return PunchLog.with_archived.all()

    @admin.action(description="Restore Archived Punches", permissions=["change"])
    def restore_punches(self, request, queryset):
        for punch in queryset.filter(archived_at__isnull=False):
            if self.has_change_permission(request, punch):
                punch.restore()


admin.site.register(AttendanceLateComeEarlyOut)
admin.site.register(AttendanceValidationCondition)
admin.site.register(GraceTime)
admin.site.register(AttendanceRequestComment)
