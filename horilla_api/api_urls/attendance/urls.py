"""
horilla_api/urls/attendance/urls.py
"""

from django.urls import path

from horilla_api.api_views.attendance import my_summary, punch_fix
from horilla_api.api_views.attendance.permission_views import AttendancePermissionCheck
from horilla_api.api_views.attendance.views import *

urlpatterns = [
    path("clock-in/", ClockInAPIView.as_view(), name="api-check-in"),
    path("clock-out/", ClockOutAPIView.as_view(), name="api-check-out"),
    path("attendance/", AttendanceView.as_view(), name="api-attendance-list"),
    path("attendance/<int:pk>", AttendanceView.as_view(), name="api-attendance-detail"),
    path(
        "attendance/list/<str:type>",
        AttendanceView.as_view(),
        name="api-attendance-list",
    ),
    path("attendance-validate/<int:pk>", ValidateAttendanceView.as_view()),
    path(
        "attendance-request/",
        AttendanceRequestView.as_view(),
        name="api-attendance-request-view",
    ),
    path(
        "attendance-request/<int:pk>",
        AttendanceRequestView.as_view(),
        name="api-attendance-request-view",
    ),
    path(
        "attendance-request-approve/<int:pk>",
        AttendanceRequestApproveView.as_view(),
        name="api-",
    ),
    path(
        "attendance-request-cancel/<int:pk>",
        AttendanceRequestCancelView.as_view(),
        name="api-",
    ),
    path("overtime-approve/<int:pk>", OvertimeApproveView.as_view(), name="api-"),
    path(
        "attendance-hour-account/<int:pk>/",
        AttendanceOverTimeView.as_view(),
        name="api-",
    ),
    path("attendance-hour-account/", AttendanceOverTimeView.as_view(), name="api-"),
    path("late-come-early-out-view/", LateComeEarlyOutView.as_view(), name="api-"),
    path("attendance-activity/", AttendanceActivityView.as_view(), name="api-"),
    path("today-attendance/", TodayAttendance.as_view(), name="api-"),
    path("offline-employees/count/", OfflineEmployeesCountView.as_view(), name="api-"),
    path("offline-employees/list/", OfflineEmployeesListView.as_view(), name="api-"),
    path("permission-check/attendance", AttendancePermissionCheck.as_view()),
    path("checking-in", CheckingStatus.as_view()),
    path("offline-employee-mail-send", OfflineEmployeeMailsend.as_view()),
    path("converted-mail-template", ConvertedMailTemplateConvert.as_view()),
    path("mail-templates", MailTemplateView.as_view()),
    path("my-attendance/", UserAttendanceView.as_view()),
    path("attendance-type-check/", AttendanceTypeAccessCheck.as_view()),
    path("my-attendance-detailed/<int:id>/", UserAttendanceDetailedView.as_view()),
    # the fix requests of the timeline editor, for the newer app; the endpoints above are what an older app keeps using
    path(
        "my-monthly-summary/",
        my_summary.MyMonthlySummaryView.as_view(),
        name="api-my-monthly-summary",
    ),
    path(
        "punch-fix/day/", punch_fix.PunchFixDayView.as_view(), name="api-punch-fix-day"
    ),
    path(
        "punch-fix/preview/",
        punch_fix.PunchFixPreviewView.as_view(),
        name="api-punch-fix-preview",
    ),
    path(
        "punch-fix/days/",
        punch_fix.PunchFixRibbonView.as_view(),
        name="api-punch-fix-days",
    ),
    path(
        "punch-fix/requests/",
        punch_fix.PunchFixRequestsView.as_view(),
        name="api-punch-fix-requests",
    ),
    path(
        "punch-fix/requests/bulk-approve/",
        punch_fix.PunchFixBulkApproveView.as_view(),
        name="api-punch-fix-bulk",
    ),
    path(
        "punch-fix/requests/<int:pk>/",
        punch_fix.PunchFixRequestDetailView.as_view(),
        name="api-punch-fix-detail",
    ),
]
