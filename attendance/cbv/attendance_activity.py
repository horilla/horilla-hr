"""
this page is handling the cbv methods of  attendance activity page
"""

from typing import Any

from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from attendance.filters import (
    AttendanceActivityFilter,
    PunchFixRequestFilter,
    PunchLogFilter,
)
from attendance.forms import AttendanceActivityExportForm
from attendance.models import AttendanceActivity, PunchFixRequest, PunchLog
from attendance.views.punch_fix import requests_visible_to
from base.methods import filtersubordinates, has_export_access, is_reportingmanager
from horilla_views.cbv_methods import (
    RecordAccessMixin,
    employee_record_rule,
    hx_request_required,
    login_required,
)
from horilla_views.generic.cbv.views import (
    HorillaDetailedView,
    HorillaListView,
    HorillaNavView,
    HorillaTabContentShell,
    HorillaTabView,
    TemplateView,
)


@method_decorator(login_required, name="dispatch")
class AttendanceActivityView(TemplateView):
    """
    for my attendance page view
    """

    template_name = "cbv/attendance_activity/attendance_activity_home.html"


@method_decorator(login_required, name="dispatch")
class AttendanceActivityListView(HorillaListView):
    """
    list view of the page
    """

    quick_export = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("attendance-activity-search")
        self.filter_instance = (
            AttendanceActivityFilter()
        )  # a new filter each time, so its dates open on today
        self.action_method = None
        self.view_id = "deleteview"
        if self.request.user.has_perm(
            "attendance.delete_attendanceactivity"
        ) or self.request.user.has_perm("attendance.change_punchlog"):
            self.action_method = "row_actions"

    def get_queryset(self):
        queryset = super().get_queryset()
        self_attendance_activities = queryset.filter(
            employee_id__employee_user_id=self.request.user
        )
        queryset = filtersubordinates(
            self.request, queryset, "attendance.view_attendanceactivity"
        )
        found = queryset | self_attendance_activities
        params = self.request.GET
        opened = "default_filter" in params or (
            "attendance_date_from" not in params
            and "attendance_date_till" not in params
        )
        if (
            opened
            and not params.get("attendance_date_from")
            and not params.get("attendance_date_till")
        ):
            # the tab has just opened: today's activity. Clearing the dates afterwards sends them empty without
            # the first-load marker, which shows every day.
            found = found.filter(attendance_date=timezone.localdate())
        return found

    def get_context_data(self, **kwargs):
        """Add how many punches still lack a pair, so the list can point at them."""
        context = super().get_context_data(**kwargs)
        punches = PunchLog.objects.all()
        own = punches.filter(employee_id__employee_user_id=self.request.user)
        team = filtersubordinates(
            self.request, punches, "attendance.view_attendanceactivity"
        )
        visible = (team | own).distinct()
        context["pairing_summary"] = {
            "conflict": visible.filter(pair_status=PunchLog.CONFLICT).count(),
            "unpaired": visible.filter(pair_status=PunchLog.UNPAIRED).count(),
            "not_computed": visible.filter(pair_status="").count(),
        }
        return context

    filter_class = AttendanceActivityFilter
    model = AttendanceActivity
    template_name = "cbv/attendance_activity/delete_inherit.html"
    history_tracking = False

    columns = [
        (_("Employee"), "employee_id", "employee_id__get_avatar"),
        (_("Attendance Date"), "attendance_date"),
        (_("In Date"), "clock_in_date"),
        (_("Check In"), "check_in_shown"),
        (_("Check Out"), "clock_out"),
        (_("Out Date"), "clock_out_date"),
        (_("Duration (HH:MM:SS)"), "duration_format"),
        (_("Pairing"), "pairing"),
        (_("Check-In Address"), "check_in_address_col"),
        (_("Check-Out Address"), "check_out_address_col"),
    ]

    header_attrs = {
        "action": """ style="width:100px !important; min-width:100px !important;" """,
    }

    row_attrs = """
                {diff_cell}
                hx-get='{attendance_detail_view}?instance_ids={ordered_ids}'
                hx-target="#genericModalBody"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
                """
    sortby_mapping = [
        (_("Employee"), "employee_id__get_full_name", "employee_id__get_avatar"),
        (_("Attendance Date"), "attendance_date"),
        (_("Check In"), "clock_in"),
        (_("In Date"), "clock_in_date"),
        (_("Check Out"), "clock_out"),
        (_("Out Date"), "clock_out_date"),
        (_("Duration (HH:MM:SS)"), "duration_format"),
        (_("Check-In Address"), "check_in_address"),
        (_("Check-Out Address"), "check_out_address"),
    ]
    # Mirrors AttendanceActivityNavView.nested_group_by_fields -- needed
    # here too since this (List) and Nav are separate classes; see the
    # same split in employee/cbv/employees.py's EmployeesList/EmployeeNav.
    nested_group_by_fields = [
        ("employee_id", _("Employee")),
        ("attendance_date", _("Attendance Date")),
        ("clock_in_date", _("In Date")),
        ("clock_out_date", _("Out Date")),
        ("shift_day", _("Shift Day")),
        ("employee_id__country", _("Country")),
        (
            "employee_id__employee_work_info__reporting_manager_id",
            _("Reporting Manager"),
        ),
        ("employee_id__employee_work_info__shift_id", _("Shift")),
        ("employee_id__employee_work_info__work_type_id", _("Work Type")),
        ("employee_id__employee_work_info__department_id", _("Department")),
        ("employee_id__employee_work_info__job_position_id", _("Job Position")),
        ("employee_id__employee_work_info__employee_type_id", _("Employment Type")),
        ("employee_id__employee_work_info__company_id", _("Company")),
    ]


@method_decorator(login_required, name="dispatch")
class AttendanceActivityNavView(HorillaNavView):
    """
    nav bar
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("attendance-activity-search")
        self.filter_instance = (
            AttendanceActivityFilter()
        )  # a new filter each time, so its dates open on today

        actions = []
        if self.request.user.has_perm(
            "attendance.delete_attendanceactivity"
        ) or is_reportingmanager(self.request):
            actions.append(
                {
                    "action": _("Import"),
                    "attrs": f"""
                    "id"="activityInfoImport"
                    data-toggle = "oh-modal-toggle"
                    data-target = "#objectCreateModal"
                    hx-target="#objectCreateModalTarget"
                    hx-get ="{reverse_lazy('attendance-activity-import')}"
                    style="cursor: pointer;"
                """,
                }
            )

        if has_export_access(self.request, AttendanceActivity):
            actions.append(
                {
                    "action": _("Export"),
                    "attrs": f"""
                    data-toggle = "oh-modal-toggle"
                    data-target = "#genericModal"
                    hx-target="#genericModalBody"
                    hx-get ="{reverse_lazy('attendance-bulk-export')}"
                    style="cursor: pointer;"
                """,
                }
            )

        if self.request.user.has_perm("attendance.delete_attendanceactivity"):
            actions.append(
                {
                    "action": _("Delete"),
                    "attrs": """
                    onclick="
                    deleteAttendanceNav();
                    "
                    data-action ="delete"
                    style="cursor: pointer; color:red !important"
                """,
                }
            )
        self.actions = actions or None

    # the grey bar used by navs that sit inside a tab
    template_name = "generic/inline_nav.html"
    nav_title = _("Logs & Activity")
    filter_body_template = "cbv/attendance_activity/filter.html"
    filter_instance = AttendanceActivityFilter()
    filter_form_context_name = "form"
    search_swap_target = "#listContainer"
    # Modern slide-over filter panel (horilla_nav.html's .oh-filter-modern
    # styles) -- AttendanceActivityFilter.ajax_fields carries the
    # AJAX-loaded comboboxes this needs, same as AttendancesNavView.
    modern_filter = True

    group_by_fields = [
        ("employee_id", _("Employee")),
        ("attendance_date", _("Attendance Date")),
        ("clock_in_date", _("In Date")),
        ("clock_out_date", _("Out Date")),
        ("shift_day", _("Shift Day")),
        ("employee_id__country", _("Country")),
        (
            "employee_id__employee_work_info__reporting_manager_id",
            _("Reporting Manager"),
        ),
        ("employee_id__employee_work_info__shift_id", _("Shift")),
        ("employee_id__employee_work_info__work_type_id", _("Work Type")),
        ("employee_id__employee_work_info__department_id", _("Department")),
        ("employee_id__employee_work_info__job_position_id", _("Job Position")),
        ("employee_id__employee_work_info__employee_type_id", _("Employment Type")),
        ("employee_id__employee_work_info__company_id", _("Company")),
    ]
    # Mirrors AttendanceActivityListView.nested_group_by_fields below --
    # List and Nav are separate classes/templates (see
    # employee/cbv/employees.py's EmployeesList/EmployeeNav for the same
    # split), so the inline "add/change field" dropdowns in the "Grouped
    # by" breadcrumb (nested_group_by_table.html, rendered by the List
    # view) need this here too, not just the currently-active fields it
    # already had access to via nested_fields_active.
    nested_group_by_fields = [
        ("employee_id", _("Employee")),
        ("attendance_date", _("Attendance Date")),
        ("clock_in_date", _("In Date")),
        ("clock_out_date", _("Out Date")),
        ("shift_day", _("Shift Day")),
        ("employee_id__country", _("Country")),
        (
            "employee_id__employee_work_info__reporting_manager_id",
            _("Reporting Manager"),
        ),
        ("employee_id__employee_work_info__shift_id", _("Shift")),
        ("employee_id__employee_work_info__work_type_id", _("Work Type")),
        ("employee_id__employee_work_info__department_id", _("Department")),
        ("employee_id__employee_work_info__job_position_id", _("Job Position")),
        ("employee_id__employee_work_info__employee_type_id", _("Employment Type")),
        ("employee_id__employee_work_info__company_id", _("Company")),
    ]


@method_decorator(login_required, name="dispatch")
class AttendanceDetailView(RecordAccessMixin, HorillaDetailedView):
    """
    Detail view of page
    """

    record_rule = employee_record_rule("attendance.view_attendanceactivity")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("attendance-activity-search")

    model = AttendanceActivity

    title = _("Details")
    header = {
        "title": "employee_id__get_full_name",
        "subtitle": "attendance_detail_subtitle",
        "avatar": "employee_id__get_avatar",
    }
    body = [
        (_("Attendance Date"), "attendance_date"),
        (_("Day"), "get_status"),
        (_("Check In"), "clock_in"),
        (_("Check In Date"), "clock_in_date"),
        (_("Check Out"), "clock_out"),
        (_("Check Out Date"), "clock_out_date"),
        (_("Duration"), "duration_format"),
        (_("Shift"), "employee_id__employee_work_info__shift_id"),
        (_("Work Type"), "employee_id__employee_work_info__work_type_id"),
        (_("Locations"), "locations_col", True),
    ]
    cols = {"locations_col": 12}
    action_method = "detail_view_delete_attendance"


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class AttendanceBulkExport(TemplateView):
    """
    for bulk export
    """

    template_name = "cbv/attendance_activity/attendance_export.html"

    def get_context_data(self, **kwargs: Any):
        """
        get data for export
        """
        attendances = AttendanceActivity.objects.all()
        export_form = AttendanceActivityExportForm
        export = AttendanceActivityFilter(queryset=attendances)
        context = super().get_context_data(**kwargs)
        context["export_form"] = export_form
        context["export"] = export
        return context


@method_decorator(login_required, name="dispatch")
class AttendanceLogTabs(HorillaTabView):
    """The two tabs of the Check-in / Check-out Log page: the individual punches and the paired activity."""

    # the two tabs list different records, so a filter saved on one must not apply to the other
    share_saved_filters_across_tabs = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "attendanceLogTabs"
        if not self.request or not self.request.user.is_authenticated:
            return
        punches = filtersubordinates(
            self.request, PunchLog.objects.all(), "attendance.view_attendanceactivity"
        ) | PunchLog.objects.filter(employee_id__employee_user_id=self.request.user)
        activities = filtersubordinates(
            self.request,
            AttendanceActivity.objects.all(),
            "attendance.view_attendanceactivity",
        ) | AttendanceActivity.objects.filter(
            employee_id__employee_user_id=self.request.user
        )
        # the tabs open on today, so that is what the badges count; the list updates its badge when it is filtered
        today = timezone.localdate()
        punches = punches.filter(punch_time__date=today)
        activities = activities.filter(attendance_date=today)
        self.tabs = [
            {
                "title": _("Attendance Activity"),
                "url": reverse("attendance-activity-tab-shell"),
                "badge": activities.distinct().count(),
                "badge_label": _("Records"),
            },
            {
                "title": _("Punch Logs"),
                "url": reverse("punch-log-tab-shell"),
                "badge": punches.distinct().count(),
                "badge_label": _("Punches"),
            },
        ]


class PunchFixTabShell(HorillaTabContentShell):
    """Nav and list container of the Fix Requests tab."""

    nav_url_name = "punch-fix-nav-view"
    container_id = "punchFixListContainer"
    tabs_root_id = "attendanceLogTabs"


class PunchLogTabShell(HorillaTabContentShell):
    """Nav and list container of the Punch Logs tab."""

    nav_url_name = "punch-log-nav-view"
    container_id = "punchLogListContainer"
    tabs_root_id = "attendanceLogTabs"


class AttendanceActivityTabShell(HorillaTabContentShell):
    """Nav and list container of the Attendance Activity tab."""

    nav_url_name = "attendance-nav-view"
    container_id = "listContainer"
    tabs_root_id = "attendanceLogTabs"


@method_decorator(login_required, name="dispatch")
class PunchLogListView(HorillaListView):
    """List of individual punches the user may see: their own and their team's."""

    quick_export = False
    model = PunchLog
    filter_class = PunchLogFilter
    history_tracking = False
    action_method = None

    group_by_fields = [
        ("employee_id", _("Employee")),
        ("punch_code", _("Punch")),
        ("source", _("Source")),
        ("location", _("Location")),
        ("device", _("Device")),
        ("employee_id__employee_work_info__department_id", _("Department")),
        ("employee_id__employee_work_info__shift_id", _("Shift")),
        ("employee_id__employee_work_info__work_type_id", _("Work Type")),
        ("employee_id__employee_work_info__job_position_id", _("Job Position")),
        ("employee_id__employee_work_info__company_id", _("Company")),
    ]
    nested_group_by_fields = group_by_fields

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("punch-log-search")
        # a new filter each time, so its date fields open on today (see PunchLogFilter)
        self.filter_instance = PunchLogFilter()
        if self.request.user.has_perm("attendance.change_punchlog"):
            self.action_method = "resolve_action"

    def get_queryset(self):
        queryset = super().get_queryset()
        own = queryset.filter(employee_id__employee_user_id=self.request.user)
        team = filtersubordinates(
            self.request, queryset, "attendance.view_attendanceactivity"
        )
        found = (team | own).distinct()
        params = self.request.GET
        opened = "default_filter" in params or (
            "date_from" not in params and "date_till" not in params
        )
        if opened and not params.get("date_from") and not params.get("date_till"):
            # the tab has just opened: today's punches. Clearing the dates afterwards sends them empty without
            # the first-load marker, which shows every day.
            found = found.filter(punch_time__date=timezone.localdate())
        return found

    columns = [
        (_("Employee"), "employee_id", "employee_id__get_avatar"),
        (_("Punch"), "get_punch_code_display"),
        (_("Timestamp"), "punch_time"),
        (_("Source"), "get_source_display"),
        (_("Location"), "location"),
        (_("Device"), "device__name"),
        (_("Pairing"), "pairing"),
        (_("Geotag"), "geotag"),
    ]
    # the same fields in the nav's Group By, and here for the "Grouped by" bar the list draws
    nested_group_by_fields = [
        ("employee_id", _("Employee")),
        ("punch_code", _("Punch")),
        ("source", _("Source")),
        ("location", _("Location")),
        ("device", _("Device")),
        ("employee_id__employee_work_info__department_id", _("Department")),
        ("employee_id__employee_work_info__shift_id", _("Shift")),
        ("employee_id__employee_work_info__work_type_id", _("Work Type")),
        ("employee_id__employee_work_info__job_position_id", _("Job Position")),
        ("employee_id__employee_work_info__company_id", _("Company")),
    ]
    sortby_mapping = [
        (_("Employee"), "employee_id__get_full_name", "employee_id__get_avatar"),
        (_("Timestamp"), "punch_time"),
        (_("Source"), "source"),
        (_("Location"), "location"),
        (_("Device"), "device__name"),
    ]


@method_decorator(login_required, name="dispatch")
class PunchLogNavView(HorillaNavView):
    """Search and filter bar of the Punch Logs tab."""

    template_name = "generic/inline_nav.html"
    nav_title = _("Punch Logs")
    filter_body_template = "cbv/attendance_activity/punch_log_filter.html"
    filter_instance = PunchLogFilter()
    filter_form_context_name = "form"
    search_swap_target = "#punchLogListContainer"
    modern_filter = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("punch-log-search")
        self.filter_instance = (
            PunchLogFilter()
        )  # a new filter each time, so its dates open on today
        self.actions = []
        if self.request.user.has_perm("attendance.add_attendanceactivity"):
            self.actions.append(
                {
                    "action": _("Compute Activity"),
                    "attrs": """
                    onclick="computePunchActivity();"
                    style="cursor: pointer;"
                """,
                }
            )
        if self.request.user.has_perm("attendance.delete_punchlog"):
            self.actions += [
                {
                    "action": _("Delete"),
                    "attrs": """
                    onclick="deletePunchLogNav();"
                    style="cursor: pointer; color:red !important"
                """,
                }
            ]


@method_decorator(login_required, name="dispatch")
class PunchFixListView(HorillaListView):
    """The punch fix requests the user may see: their own, their team's and, for an admin, everyone's."""

    quick_export = False
    model = PunchFixRequest
    filter_class = PunchFixRequestFilter
    history_tracking = False
    action_method = "fix_actions"
    header_attrs = {
        "action": """ style="width:110px !important; min-width:110px !important;" """,
    }
    row_status_indications = [
        (
            "fix-requested--dot",
            _("Requested"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('requested');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "fix-approved--dot",
            _("Approved"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('approved');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "fix-rejected--dot",
            _("Rejected"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('rejected');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "fix-cancelled--dot",
            _("Cancelled"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('cancelled');
                $('#applyFilter').click();
            "
            """,
        ),
    ]
    row_attrs = """
                hx-get='{review_url}'
                hx-target="#genericModalBody"
                hx-trigger="click"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
                """
    columns = [
        (_("Employee"), "employee_id", "employee_id__get_avatar"),
        (_("Date"), "day"),
        (_("Changes"), "change_summary"),
        (_("First In"), "first_in"),
        (_("Last Out"), "last_out"),
        (_("Worked"), "worked_time"),
        (_("Break"), "break_time"),
        (_("Pending"), "pending_time"),
        (_("Shift"), "shift_name"),
        (_("Minimum Hour"), "minimum_hour"),
        (_("Day"), "day_status"),
        (_("Reason"), "reason"),
        (_("Status"), "status_badge"),
        (_("Reviewed By"), "reviewer_name"),
    ]
    sortby_mapping = [
        (_("Employee"), "employee_id__get_full_name", "employee_id__get_avatar"),
        (_("Date"), "day"),
        (_("Status"), "status"),
    ]
    group_by_fields = [
        ("employee_id", _("Employee")),
        ("status", _("Status")),
        ("day", _("Date")),
    ]
    nested_group_by_fields = group_by_fields

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("punch-fix-search")
        self.filter_instance = PunchFixRequestFilter()

    def get_queryset(self):
        return super().get_queryset(
            requests_visible_to(self.request).select_related(
                "employee_id", "reviewed_by"
            )
        )


@method_decorator(login_required, name="dispatch")
class PunchFixNavView(HorillaNavView):
    """Search and filter bar of the Fix Requests tab; the Request button opens the employee's editor."""

    template_name = "generic/inline_nav.html"
    nav_title = _("Fix Requests")
    filter_body_template = "cbv/attendance_activity/punch_fix_filter.html"
    filter_instance = PunchFixRequestFilter()
    filter_form_context_name = "form"
    search_swap_target = "#punchFixListContainer"
    modern_filter = True
    group_by_fields = PunchFixListView.group_by_fields
    nested_group_by_fields = PunchFixListView.group_by_fields

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("punch-fix-search")
        self.actions = [
            {
                "action": _("Approve Selected"),
                "attrs": 'onclick="punchFixBulk();" style="cursor: pointer;"',
            },
        ]
        self.create_attrs = f"""
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-get="{reverse('punch-fix-multiple')}"
                hx-target="#genericModalBody"
                """
