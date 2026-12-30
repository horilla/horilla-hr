"""
base/cbv/roster.py

Class-based views for the Shift Roster Planner.
Provides roster grid, cell editing, publish, my roster, and import/export.
"""

import calendar
import io
import json
from datetime import date, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

import openpyxl
from django.apps import apps
from django.contrib import messages
from django.db.models import Count, Exists, OuterRef, Q, Value
from django.db.models.functions import Coalesce, Concat
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import TemplateView
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from base.filters import RosterFilter
from base.forms import RosterCellUpdateForm
from base.methods import WEEKDAY_NAMES, get_subordinate_employee_ids, resolve_days
from base.models import (
    EmployeeShift,
    EmployeeShiftSchedule,
    Roster,
    RosterPublishLog,
    RotatingShiftAssign,
)
from employee.models import Employee
from horilla.company_scope import work_where_held
from horilla.date_range import clamp_date_range
from horilla.decorators import hx_request_required, manager_can_enter
from horilla.export_safety import safe_cell
from horilla.filters import filter_name_or_badge_terms
from horilla.methods import handle_no_permission
from horilla.upload_limits import UploadRefused, sheet_content
from horilla.week import week_start
from horilla_views.cbv_methods import WEEK, login_required, paginator_qry
from horilla_views.generic.cbv.views import HorillaCardView, HorillaNavView

# The dates of an imported sheet may lie this many days apart; the template has 28.
MAX_IMPORT_DAYS = 366

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_date(value, fallback):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return fallback


def _publish_window(from_date, to_date):
    """
    The part of a requested range that can still be published.

    Parameters:
        from_date: first date requested.
        to_date: last date requested, or None for open-ended.

    Returns:
        tuple of (start, end) with start no earlier than today, or None when the
        whole range is in the past.
    """
    today = date.today()
    if to_date and to_date < today:
        return None
    return max(from_date, today), to_date


def _week_start():
    today = date.today()
    return week_start(today)


def roster_quick_date_ranges(today):
    """
    The quick date ranges of the roster grid.

    Parameters:
        today: the date the offsets are counted from.

    Returns:
        list of (label, start, end) as get_quick_date_filters reads them: whole
        months as day offsets from today, whole weeks as WEEK ranges.
    """
    this_first = today.replace(day=1)
    this_last = this_first.replace(day=calendar.monthrange(today.year, today.month)[1])
    next_first = this_last + timedelta(days=1)
    next_last = next_first.replace(
        day=calendar.monthrange(next_first.year, next_first.month)[1]
    )
    previous_last = this_first - timedelta(days=1)
    previous_first = previous_last.replace(day=1)
    return [
        (_("This Week"), WEEK, 0),
        (_("Next Week"), WEEK, 1),
        (_("Previous Week"), WEEK, -1),
        (_("This Month"), (this_first - today).days, (this_last - today).days),
        (_("Next Month"), (next_first - today).days, (next_last - today).days),
        (
            _("Previous Month"),
            (previous_first - today).days,
            (previous_last - today).days,
        ),
    ]


# ---------------------------------------------------------------------------
# Roster Home
# ---------------------------------------------------------------------------


def _roster_scope(request, perm):
    """
    Whose roster the caller may reach with one roster permission.

    Parameters:
        request: the HTTP request.
        perm: the dotted roster permission the action needs.

    Returns:
        None when the caller holds the permission (everyone's roster), otherwise
        the set of ids of their own reports.
    """
    if request.user.has_perm(perm):
        work_where_held(request.user, perm)
        return None
    return {int(pk) for pk in get_subordinate_employee_ids(request)}


def _in_roster_scope(scope, employee_id):
    if scope is None:
        return True
    return str(employee_id).isdigit() and int(employee_id) in scope


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.view_roster"), name="dispatch")
class RosterHomeView(TemplateView):
    template_name = "base/roster/roster_home.html"


# ---------------------------------------------------------------------------
# Roster Nav
# ---------------------------------------------------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.view_roster"), name="dispatch")
class RosterNavView(HorillaNavView):
    nav_title = _("Roster Planner")
    template_name = "generic/inline_nav.html"
    search_url = reverse_lazy("roster-grid")
    search_swap_target = "#rosterGridContainer"
    filter_body_template = "base/roster/roster_filter.html"
    filter_instance = RosterFilter()
    filter_form_context_name = "form"
    apply_first_filter = True
    # Modern slide-over filter panel (generic/inline_nav.html's own
    # {% if modern_filter %} branch, mirroring horilla_nav.html's
    # .oh-filter-modern styles) -- same treatment as every other panel
    # this session. RosterFilter.ajax_fields carries the AJAX-loaded
    # Employee/Department comboboxes this needs.
    modern_filter = True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.search_in = [
            ("employee", _("Employee")),
            ("shift", _("Shift")),
            ("department", _("Department")),
        ]
        actions = [
            {
                "action": _("Import Roster"),
                "permission": "base.add_roster",
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-target="#genericModalBody"
                    hx-get="{reverse('roster-import-form')}"
                """,
            },
            {
                "action": _("Publish Roster"),
                "permission": "base.change_roster",
                "attrs": f"""
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    hx-target="#genericModalBody"
                    hx-get="{reverse('roster-publish-form')}"
                """,
            },
        ]
        self.actions = [
            action
            for action in actions
            if self.request.user.has_perm(action["permission"])
        ]


# ---------------------------------------------------------------------------
# Roster Grid
# ---------------------------------------------------------------------------


def _approved_leaves(employee_ids, start, end):
    """
    Approved leave of the given employees in a range.

    Parameters:
        employee_ids: ids of the employees.
        start: first date.
        end: last date.

    Returns:
        dict of (employee id, date) to leave type name.
    """
    if not apps.is_installed("leave") or not employee_ids:
        return {}
    from leave.models import LeaveRequest

    leaves = {}
    requests = LeaveRequest.objects.filter(
        employee_id__in=employee_ids,
        status="approved",
        start_date__lte=end,
    ).select_related("leave_type_id")
    for leave in requests:
        last = leave.end_date or leave.start_date
        if last < start:
            continue
        first = max(leave.start_date, start)
        for offset in range((min(last, end) - first).days + 1):
            leaves[(leave.employee_id_id, first + timedelta(days=offset))] = (
                leave.leave_type_id.name
            )
    return leaves


def _single_cell(employee, day):
    """
    The grid cell of one employee on one date.

    Parameters:
        employee: an Employee instance.
        day: the date of the cell.

    Returns:
        dict with date, row (the roster row in force, or None), day (ResolvedDay),
        locked and leave, as the grid builds for each cell.
    """
    resolved = resolve_days([employee], day, day, include_drafts=True)
    resolved_day = resolved.day(employee, day)
    row = resolved.row(employee, day)
    return {
        "date": day,
        "row": row if row is not None and resolved_day.source == row.source else None,
        "day": resolved_day,
        "locked": day < date.today(),
        "leave": _approved_leaves([employee.pk], day, day).get((employee.pk, day)),
    }


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.view_roster"), name="dispatch")
class RosterGridView(HorillaCardView):
    model = Roster
    filter_class = RosterFilter
    template_name = "base/roster/roster_grid.html"
    search_url = reverse_lazy("roster-grid")
    show_quick_date_filters = True
    quick_date_fields = ("", "from_date", "to_date")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.quick_date_ranges = roster_quick_date_ranges(timezone.localdate())

    def get_queryset(self):
        """
        Fill the saved-filter state of the base view.

        Returns:
            an empty Roster queryset; the grid is built from employees.
        """
        super().get_queryset()
        self.queryset = Roster.objects.none()
        return self.queryset

    def _grid_employees(self, params, start, end):
        """
        The employees the grid lists.

        Parameters:
            params: the effective filter parameters.
            start: first date shown.
            end: last date shown.

        Returns:
            Employee queryset of active employees the caller may plan, filtered.
        """
        employees = Employee.objects.filter(
            is_active=True, employee_work_info__isnull=False
        )
        scope = _roster_scope(self.request, "base.view_roster")
        if scope is not None:
            employees = employees.filter(pk__in=scope)

        picked = [pk for pk in params.getlist("employee") if str(pk).isdigit()]
        if picked:
            employees = employees.filter(pk__in=picked)
        department = params.get("department")
        if department and str(department).isdigit():
            employees = employees.filter(employee_work_info__department_id=department)
        employees = filter_name_or_badge_terms(
            employees,
            params.get("name_or_badge", ""),
            "employee_first_name",
            "employee_last_name",
            "badge_id",
        )

        search = " ".join(params.get("search", "").split())
        if search:
            search_field = params.get("search_field")
            if search_field == "department":
                employees = employees.filter(
                    employee_work_info__department_id__department__icontains=search
                )
            elif search_field == "shift":
                shift_ids = list(
                    EmployeeShift.objects.filter(
                        employee_shift__icontains=search
                    ).values_list("pk", flat=True)
                )
                in_range = Roster.objects.filter(
                    employee_id=OuterRef("pk"), date__range=(start, end)
                )
                rotating = (
                    RotatingShiftAssign.objects.entire()
                    .filter(employee_id=OuterRef("pk"))
                    .filter(Q(valid_from__isnull=True) | Q(valid_from__lte=end))
                    .filter(Q(is_active=True) | Q(valid_to__gte=start))
                    .exclude(valid_to__lt=start)
                )
                employees = employees.filter(
                    Exists(in_range.filter(shift_id__in=shift_ids))
                    | Exists(
                        rotating.filter(
                            Q(rotating_shift_id__shift1__in=shift_ids)
                            | Q(rotating_shift_id__shift2__in=shift_ids)
                        )
                    )
                    | (
                        Q(employee_work_info__shift_id__in=shift_ids)
                        & ~Exists(in_range)
                        & ~Exists(rotating)
                    )
                )
            else:
                employees = employees.annotate(
                    grid_full_name=Concat(
                        Coalesce("employee_first_name", Value("")),
                        Value(" "),
                        Coalesce("employee_last_name", Value("")),
                    )
                ).filter(grid_full_name__icontains=search)

        return employees.select_related("employee_work_info__department_id").order_by(
            "employee_first_name", "employee_last_name", "pk"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        params = self._saved_filters
        today = date.today()
        # Yesterday first: a night shift that began then is still running this morning.
        from_date = _parse_date(params.get("from_date"), today - timedelta(days=1))
        to_date = _parse_date(params.get("to_date"), from_date + timedelta(days=6))
        # A column is drawn for every day, so the grid takes six weeks at most.
        from_date, to_date = clamp_date_range(from_date, to_date, max_days=41)
        date_range = [
            from_date + timedelta(days=i) for i in range((to_date - from_date).days + 1)
        ]

        employees = self._grid_employees(params, from_date, to_date)
        emp_ids = list(employees.values_list("pk", flat=True))
        paginated = paginator_qry(
            employees, self.request.GET.get("page"), self.records_per_page
        )
        page_emp_ids = [emp.pk for emp in paginated]

        resolved = resolve_days(page_emp_ids, from_date, to_date, include_drafts=True)
        leaves = _approved_leaves(page_emp_ids, from_date, to_date)

        counts = Roster.objects.filter(
            employee_id__in=emp_ids,
            date__range=(from_date, to_date),
            source="manual",
        ).aggregate(
            published=Count("pk", filter=Q(is_published=True)),
            pending=Count("pk", filter=Q(is_published=False, date__gte=today)),
            past=Count("pk", filter=Q(is_published=False, date__lt=today)),
        )

        rows = []
        for emp in paginated:
            cells = []
            for d in date_range:
                day = resolved.day(emp.pk, d)
                row = resolved.row(emp.pk, d)
                governing = (
                    row if row is not None and day.source == row.source else None
                )
                cells.append(
                    {
                        "date": d,
                        "row": governing,
                        "day": day,
                        "locked": d < today,
                        "leave": leaves.get((emp.pk, d)),
                    }
                )
            rows.append({"employee": emp, "cells": cells})

        get_params = self.request.GET.copy()
        get_params.pop("page", None)

        context.update(
            {
                "date_range": date_range,
                "rows": rows,
                "from_date": from_date,
                "to_date": to_date,
                "today": today,
                "paginated_employees": paginated,
                "publish_summary": counts,
                "roster_filter_params": get_params.urlencode(),
                "view_id": "rosterGrid",
                "selected_instances_key_id": "rosterEmployeeInstances",
                "select_all_ids": json.dumps(emp_ids),
                "queryset": paginated,
                "bulk_select_option": True,
            }
        )
        return context


# ---------------------------------------------------------------------------
# Roster Cell Update (inline HTMX)
# ---------------------------------------------------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.change_roster"), name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RosterCellUpdateView(View):
    template_name = "base/roster/roster_cell_form.html"

    def _get_entry(self, employee_id, cell_date):
        return Roster.objects.filter(employee_id=employee_id, date=cell_date).first()

    def _form_response(self, request, form, employee, cell_date, dept_id, entry):
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "employee": employee,
                "cell_date": cell_date,
                "dept_id": dept_id,
                "entry": entry,
                "cell": _single_cell(employee, cell_date),
                "locked": cell_date < date.today(),
                "schedule_json": json.dumps(form.schedule_map()),
            },
        )

    def _cell_response(self, request, employee, cell_date, dept_id):
        return render(
            request,
            "base/roster/roster_cell.html",
            {
                "cell": _single_cell(employee, cell_date),
                "cell_date": cell_date,
                "employee": employee,
                "dept_id": dept_id,
            },
        )

    def get(self, request, *args, **kwargs):
        from employee.models import Employee

        employee_id = request.GET.get("employee")
        cell_date = _parse_date(request.GET.get("date"), None)
        dept_id = request.GET.get("department")

        if not employee_id or not cell_date:
            return HttpResponse(status=400)

        if not _in_roster_scope(
            _roster_scope(request, "base.change_roster"), employee_id
        ):
            return handle_no_permission(request)
        employee = get_object_or_404(Employee, pk=employee_id)
        entry = self._get_entry(employee_id, cell_date)
        initial = {} if entry else self._current_values(employee, cell_date)
        form = RosterCellUpdateForm(
            instance=entry, cell_date=cell_date, initial=initial
        )
        return self._form_response(request, form, employee, cell_date, dept_id, entry)

    @staticmethod
    def _current_values(employee, cell_date):
        """
        The values to start the form with when the day has no roster row of its own: the
        shift or day off the cell shows now, published when a rotation gives it.

        Parameters:
            employee: the Employee.
            cell_date: the date of the cell.

        Returns:
            dict of initial form values; empty for a holiday or a weekly off.
        """
        day = _single_cell(employee, cell_date)["day"]
        if day.kind not in ("working", "week_off"):
            return {}
        return {
            "shift": day.shift.pk if day.kind == "working" and day.shift else None,
            "is_off": day.kind == "week_off",
            "is_published": day.source in ("rotation", "default"),
        }

    def post(self, request, *args, **kwargs):
        from employee.models import Employee

        employee_id = request.POST.get("employee")
        cell_date = _parse_date(request.POST.get("date"), None)
        dept_id = request.POST.get("department")

        if not employee_id or not cell_date:
            return HttpResponse(status=400)

        if not _in_roster_scope(
            _roster_scope(request, "base.change_roster"), employee_id
        ):
            return handle_no_permission(request)
        employee = get_object_or_404(Employee, pk=employee_id)
        department = employee.get_department()
        entry = self._get_entry(employee_id, cell_date)
        form = RosterCellUpdateForm(request.POST, instance=entry, cell_date=cell_date)

        if request.POST.get("clear") and entry and cell_date >= date.today():
            entry.delete()
            return self._cell_response(request, employee, cell_date, dept_id)

        if form.is_valid():
            roster = form.save(commit=False)
            roster.employee = employee
            roster.date = cell_date
            roster.source = "manual"
            if department:
                roster.department = department
            if not roster.created_by_id:
                roster.created_by = getattr(request.user, "employee_get", None)
            roster.save()
            return self._cell_response(request, employee, cell_date, dept_id)

        return self._form_response(request, form, employee, cell_date, dept_id, entry)


# ---------------------------------------------------------------------------
# Roster Publish Form (GET) + Publish Action (POST)
# ---------------------------------------------------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.change_roster"), name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RosterPublishFormView(View):
    template_name = "base/roster/publish_form.html"

    def get(self, request, *args, **kwargs):
        from base.models import Department

        return render(
            request,
            self.template_name,
            {
                "departments": Department.objects.all(),
            },
        )


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.change_roster"), name="dispatch")
class RosterPublishView(View):

    def post(self, request, *args, **kwargs):
        from base.models import Department
        from notifications.signals import notify

        dept_id = request.POST.get("department") or None
        from_date = _parse_date(request.POST.get("from_date"), None)
        to_date = _parse_date(request.POST.get("to_date"), None)

        if not from_date:
            return JsonResponse({"error": "From date is required."}, status=400)

        requested_from = from_date
        window = _publish_window(from_date, to_date)
        if window is None:
            messages.info(
                request,
                _("Nothing to publish: dates before today cannot be published."),
            )
            return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
        from_date, to_date = window

        if dept_id:
            departments = Department.objects.filter(pk=dept_id)
        else:
            departments = Department.objects.all()

        publisher = getattr(request.user, "employee_get", None)
        scope = _roster_scope(request, "base.change_roster")
        all_employee_ids = set()
        skipped_past = 0
        for department in departments:
            qs = Roster.objects.filter(
                department=department,
                date__gte=from_date,
                is_published=False,
            )
            past = Roster.objects.filter(
                department=department,
                date__gte=requested_from,
                date__lt=from_date,
                is_published=False,
            )
            if to_date:
                qs = qs.filter(date__lte=to_date)
            if scope is not None:
                qs = qs.filter(employee_id__in=scope)
                past = past.filter(employee_id__in=scope)
            skipped_past += past.count()

            emp_ids = set(qs.values_list("employee_id", flat=True))
            all_employee_ids.update(emp_ids)
            qs.update(is_published=True)

            if scope is not None and not emp_ids:
                continue
            RosterPublishLog.objects.create(
                department=department,
                from_date=from_date,
                to_date=to_date or from_date,
                published_by=publisher,
                total_employees=len(emp_ids),
            )

        date_label = f"{from_date}" if not to_date else f"{from_date} - {to_date}"
        seen = set()
        notify_qs = Roster.objects.filter(
            employee_id__in=all_employee_ids,
            date__gte=from_date,
            is_published=True,
        ).select_related("employee__employee_user_id")
        if to_date:
            notify_qs = notify_qs.filter(date__lte=to_date)
        for entry in notify_qs:
            if entry.employee_id in seen:
                continue
            seen.add(entry.employee_id)
            try:
                notify.send(
                    publisher,
                    recipient=entry.employee.employee_user_id,
                    verb=f"Your roster from {date_label} has been published.",
                    icon="calendar-outline",
                )
            except Exception:
                pass

        dept_label = departments.first() if dept_id else _("All Departments")
        if all_employee_ids:
            messages.success(
                request,
                _("Roster published for %(dept)s (%(range)s).")
                % {"dept": dept_label, "range": date_label},
            )
        else:
            messages.info(
                request,
                _("Nothing to publish for %(dept)s (%(range)s).")
                % {"dept": dept_label, "range": date_label},
            )
        if skipped_past:
            messages.warning(
                request,
                _("%(count)s entries before today were not published.")
                % {"count": skipped_past},
            )
        grid_params = f"from_date={requested_from}"
        if to_date:
            grid_params += f"&to_date={to_date}"
        if dept_id:
            grid_params += f"&department={dept_id}"
        return HttpResponse(
            "<script>$('#genericModal').removeClass('oh-modal--show');"
            f"htmx.ajax('GET', '{reverse('roster-grid')}?{grid_params}', "
            "{'target':'#rosterGridContainer','swap':'innerHTML'});"
            "$('#reloadMessagesButton').click();</script>"
        )


# ---------------------------------------------------------------------------
# Roster Bulk Publish by Employee
# ---------------------------------------------------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.change_roster"), name="dispatch")
class RosterEmployeeBulkPublishView(View):

    def post(self, request, *args, **kwargs):
        from notifications.signals import notify

        employee_ids = request.POST.getlist("employee_ids")
        from_date = _parse_date(request.POST.get("from_date"), None)
        to_date = _parse_date(request.POST.get("to_date"), None)

        if not employee_ids or not from_date:
            return HttpResponse(status=400)
        scope = _roster_scope(request, "base.change_roster")
        if not all(_in_roster_scope(scope, pk) for pk in employee_ids):
            return handle_no_permission(request)

        publisher = getattr(request.user, "employee_get", None)

        requested_from = from_date
        window = _publish_window(from_date, to_date)
        if window is None:
            messages.info(
                request,
                _("Nothing to publish: dates before today cannot be published."),
            )
            return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
        from_date, to_date = window

        qs = Roster.objects.filter(
            employee_id__in=employee_ids,
            date__gte=from_date,
            is_published=False,
        )
        past = Roster.objects.filter(
            employee_id__in=employee_ids,
            date__gte=requested_from,
            date__lt=from_date,
            is_published=False,
        )
        if to_date:
            qs = qs.filter(date__lte=to_date)
        skipped_past = past.count()

        count = qs.values("employee_id").distinct().count()
        qs.update(is_published=True)

        seen = set()
        notify_qs = Roster.objects.filter(
            employee_id__in=employee_ids,
            date__gte=from_date,
            is_published=True,
        ).select_related("employee__employee_user_id")
        if to_date:
            notify_qs = notify_qs.filter(date__lte=to_date)
        for entry in notify_qs:
            if entry.employee_id in seen:
                continue
            seen.add(entry.employee_id)
            try:
                notify.send(
                    publisher,
                    recipient=entry.employee.employee_user_id,
                    verb="Your roster has been published.",
                    icon="calendar-outline",
                )
            except Exception:
                pass

        messages.success(
            request,
            _("Roster published for %(count)s employee(s).") % {"count": count},
        )
        if skipped_past:
            messages.warning(
                request,
                _("%(count)s entries before today were not published.")
                % {"count": skipped_past},
            )
        # These params are interpolated into a <script> block below, where
        # neither template autoescaping nor HTML escaping applies -- a raw
        # department value could close the string and inject JS. urlencode
        # percent-encodes quotes and angle brackets, which both fixes that
        # and produces a correctly-formed query string.
        params = {"from_date": requested_from}
        if to_date:
            params["to_date"] = to_date
        dept_id = request.POST.get("department")
        if dept_id:
            params["department"] = dept_id
        grid_params = urlencode(params)
        return HttpResponse(
            "<script>"
            "$('#rosterEmployeeInstances').attr('data-ids', JSON.stringify([]));"
            f"htmx.ajax('GET', '{reverse('roster-grid')}?{grid_params}', "
            "{'target':'#rosterGridContainer','swap':'innerHTML'});"
            "$('#reloadMessagesButton').click();</script>"
        )


# ---------------------------------------------------------------------------
# My Roster (employee self-service)
# ---------------------------------------------------------------------------


@method_decorator(login_required, name="dispatch")
class MyRosterView(View):
    template_name = "base/roster/my_roster.html"

    @staticmethod
    def _rotation_entries(employee, start, end, stored):
        """
        The days the rotation or the work information shift gives the employee, where no
        published roster row covers the date: shifts, week offs, company offs and holidays.

        Parameters:
            employee: the Employee.
            start: first date.
            end: last date.
            stored: the published roster rows already shown.

        Returns:
            list of simple entries with the fields the template reads.
        """
        covered = {entry.date for entry in stored}
        resolved = resolve_days([employee], start, end)
        department = getattr(
            getattr(employee, "employee_work_info", None), "department_id", None
        )
        return [
            SimpleNamespace(
                date=found.day,
                is_off=not found.is_working,
                shift=found.shift,
                department=department,
                notes=found.holiday_name or "",
                is_published=True,
            )
            for found in resolved.days(employee, start, end)
            if found.day not in covered
            and (found.shift is not None or not found.is_working)
        ]

    def get(self, request, *args, **kwargs):
        employee = getattr(request.user, "employee_get", None)
        today = date.today()
        end = today + timedelta(days=13)

        entries = []
        if employee:
            stored = list(
                Roster.objects.filter(
                    employee=employee,
                    date__range=(today, end),
                    is_published=True,
                ).select_related("shift", "department")
            )
            entries = stored + self._rotation_entries(employee, today, end, stored)
            entries.sort(key=lambda entry: entry.date)

        return render(
            request,
            self.template_name,
            {
                "entries": entries,
                "today": today,
                "end_date": end,
            },
        )


# ---------------------------------------------------------------------------
# Roster Import
# ---------------------------------------------------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.add_roster"), name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RosterImportFormView(View):
    template_name = "base/roster/roster_import_form.html"

    def get(self, request, *args, **kwargs):
        today = _week_start()
        return render(
            request,
            self.template_name,
            {
                "default_start": today.isoformat(),
                "default_end": (today + timedelta(days=6)).isoformat(),
            },
        )


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.add_roster"), name="dispatch")
class RosterTemplateDownloadView(View):

    def get(self, request, *args, **kwargs):

        start_date = max(
            _parse_date(request.GET.get("start_date"), _week_start()), date.today()
        )
        end_date = max(
            _parse_date(request.GET.get("end_date"), start_date + timedelta(days=6)),
            start_date,
        )
        if (end_date - start_date).days > 27:
            end_date = start_date + timedelta(days=27)
        date_range = [
            start_date + timedelta(days=i)
            for i in range((end_date - start_date).days + 1)
        ]

        selected_company = request.session.get("selected_company")
        emp_qs = (
            Employee.objects.filter(is_active=True, employee_work_info__isnull=False)
            .select_related(
                "employee_work_info__department_id", "employee_work_info__company_id"
            )
            .order_by("employee_first_name", "employee_last_name")
        )
        if selected_company and selected_company != "all":
            emp_qs = emp_qs.filter(employee_work_info__company_id=selected_company)
        scope = _roster_scope(request, "base.add_roster")
        if scope is not None:
            emp_qs = emp_qs.filter(pk__in=scope)
        employees = list(emp_qs)

        resolved = resolve_days(employees, start_date, end_date)
        off_days = {}
        for emp in employees:
            for d in date_range:
                day = resolved.day(emp.pk, d)
                if day.kind in ("holiday", "company_leave"):
                    off_days[(emp.pk, d)] = day
        header_off = {
            d
            for d in date_range
            if employees and all((emp.pk, d) in off_days for emp in employees)
        }

        # Names are guarded: one that starts like a formula would run as one. The
        # import knows a shift by its guarded name too.
        shifts = [
            safe_cell(name)
            for name in EmployeeShift.objects.values_list("employee_shift", flat=True)
        ]
        shift_options = ["OFF"] + list(shifts)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Roster"

        header_fill = PatternFill("solid", fgColor="5C6BC0")
        off_fill = PatternFill("solid", fgColor="E0E0E0")
        meta_fill = PatternFill("solid", fgColor="F0F2F8")
        even_fill = PatternFill("solid", fgColor="FAFBFF")
        white_font = Font(bold=True, color="FFFFFF", size=10)
        meta_font = Font(bold=True, color="4A5173", size=10)
        off_font = Font(bold=False, color="000000", size=10)
        center = Alignment(horizontal="center", vertical="center")
        left = Alignment(horizontal="left", vertical="center")

        for col, label in enumerate(["Employee", "Record ID"], start=1):
            c = ws.cell(1, col, label)
            c.fill = meta_fill
            c.font = meta_font
            c.alignment = left if col == 1 else center

        for col_i, d in enumerate(date_range, start=3):
            c = ws.cell(1, col_i)
            c.value = d
            c.number_format = "ddd dd/mm"
            c.alignment = center
            if d in header_off:
                c.fill = off_fill
                c.font = Font(bold=True, color="757575", size=10)
            else:
                c.fill = header_fill
                c.font = white_font
            ws.column_dimensions[get_column_letter(col_i)].width = 13

        ws.column_dimensions["A"].width = 30
        # The import finds each person by this record id, which isn't their Badge
        # ID, so it stays out of sight as it does on the day-wise sheet.
        ws.column_dimensions["B"].hidden = True
        ws.row_dimensions[1].height = 26

        dv_formula = '"' + ",".join(opt[:31] for opt in shift_options)[:255] + '"'
        dv = DataValidation(
            type="list", formula1=dv_formula, allow_blank=True, showErrorMessage=False
        )
        last_row = max(len(employees) + 2, 100)
        dv.sqref = f"C2:{get_column_letter(len(date_range) + 2)}{last_row}"
        ws.add_data_validation(dv)

        for row_i, emp in enumerate(employees, start=2):
            name_cell = ws.cell(
                row_i, 1, safe_cell(emp.employee_name_with_badge_id().strip())
            )
            name_cell.alignment = left
            id_cell = ws.cell(row_i, 2, emp.pk)
            id_cell.alignment = center
            id_cell.font = Font(size=10, color="777777")
            if row_i % 2 == 0:
                ws.cell(row_i, 1).fill = even_fill
                ws.cell(row_i, 2).fill = even_fill
            ws.row_dimensions[row_i].height = 20
            for col_i, d in enumerate(date_range, start=3):
                c = ws.cell(row_i, col_i)
                c.alignment = center
                off_day = off_days.get((emp.pk, d))
                if off_day:
                    c.value = "OFF"
                    c.fill = off_fill
                    c.font = off_font
                    if off_day.kind == "holiday":
                        c.comment = Comment(
                            f"Holiday: {off_day.holiday_name}", "Horilla"
                        )

        ws2 = wb.create_sheet("Available Shifts")
        ws2.cell(1, 1, "Shift Name").font = Font(bold=True, color="4A5173", size=10)
        ws2.cell(2, 1, "OFF").font = Font(bold=True, color="E65100", size=10)
        for i, s in enumerate(shifts, start=3):
            ws2.cell(i, 1, s).font = Font(size=10)
        ws2.column_dimensions["A"].width = 32

        ws.freeze_panes = "C2"

        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        filename = (
            f"roster_template_{start_date.isoformat()}_{end_date.isoformat()}.xlsx"
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        wb.save(response)
        return response


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.add_roster"), name="dispatch")
class RosterImportView(View):

    def post(self, request, *args, **kwargs):
        from datetime import datetime as dt

        import openpyxl

        from base.models import EmployeeShift
        from employee.models import Employee

        uploaded = request.FILES.get("file")
        if not uploaded:
            return self._form_error(request, _("No file uploaded."))
        if not uploaded.name.endswith(".xlsx"):
            return self._form_error(request, _("Please upload a valid .xlsx file."))

        try:
            wb = openpyxl.load_workbook(
                io.BytesIO(sheet_content(uploaded)), data_only=True, read_only=True
            )
            sheet = wb.active
            sheet.reset_dimensions()
            grid = list(sheet.iter_rows(values_only=True))
        except UploadRefused as refused:
            return self._form_error(request, str(refused))
        except Exception:
            return self._form_error(
                request,
                _("Could not read the file. Please upload the unmodified template."),
            )

        def cell(row, col):
            values = grid[row - 1] if row <= len(grid) else ()
            return values[col - 1] if col <= len(values) else None

        dates = []
        for col in range(3, len(grid[0] if grid else ()) + 1):
            val = cell(1, col)
            if val is None:
                break
            if isinstance(val, dt):
                dates.append(val.date())
            elif isinstance(val, date):
                dates.append(val)
            else:
                dates.append(None)

        if not any(dates):
            return self._form_error(
                request,
                _("Could not read date headers. Please use the downloaded template."),
            )

        given = [d for d in dates if d]
        if (max(given) - min(given)).days >= MAX_IMPORT_DAYS:
            return self._form_error(
                request,
                _("The dates of the sheet may cover at most %(days)s days.")
                % {"days": MAX_IMPORT_DAYS},
            )

        shift_map = {s.employee_shift.lower(): s for s in EmployeeShift.objects.all()}
        for name, shift in list(shift_map.items()):
            shift_map.setdefault(safe_cell(name), shift)
        scheduled = {
            (shift_id, WEEKDAY_NAMES.index(day_name))
            for shift_id, day_name in EmployeeShiftSchedule.objects.values_list(
                "shift_id", "day__day"
            )
        }
        publisher = getattr(request.user, "employee_get", None)
        created = updated = skipped = past_skipped = 0
        errors = []
        scope = _roster_scope(request, "base.add_roster")
        today = date.today()

        sheet_rows = {}
        for row in range(2, len(grid) + 1):
            emp_id_val = cell(row, 2)
            if emp_id_val is None:
                continue
            try:
                sheet_rows[row] = int(emp_id_val)
            except (ValueError, TypeError):
                errors.append(f"Row {row}: Employee not found.")
        employees = {
            emp.pk: emp
            for emp in Employee.objects.filter(
                pk__in=set(sheet_rows.values())
            ).select_related("employee_work_info__department_id")
        }

        resolved = None
        existing = {}
        upcoming = [d for d in dates if d and d >= today]
        if upcoming:
            first, last = min(upcoming), max(upcoming)
            loaded = [pk for pk in employees if _in_roster_scope(scope, pk)]
            resolved = resolve_days(loaded, first, last, include_drafts=True)
            existing = {
                (entry.employee_id, entry.date): entry
                for entry in Roster.objects.filter(
                    employee_id__in=loaded, date__range=(first, last)
                )
            }

        for row, emp_id in sheet_rows.items():
            emp = employees.get(emp_id)
            # An employee outside the caller's team reads as "not found", so the
            # message does not confirm that the id is real.
            if emp is None or not _in_roster_scope(scope, emp.pk):
                errors.append(f"Row {row}: Employee not found.")
                continue

            work_info = getattr(emp, "employee_work_info", None)
            dept = getattr(work_info, "department_id", None)

            for col_offset, roster_date in enumerate(dates):
                if not roster_date:
                    skipped += 1
                    continue
                raw = cell(row, col_offset + 3)
                if raw is None or str(raw).strip() == "":
                    skipped += 1
                    continue
                if roster_date < today:
                    past_skipped += 1
                    continue

                value = str(raw).strip()
                is_off = value.lower() == "off"
                shift = None

                if not is_off:
                    shift = shift_map.get(value.lower())
                    if not shift:
                        errors.append(
                            f"Row {row}, {roster_date}: Unknown shift '{value}'."
                        )
                        skipped += 1
                        continue
                    if (shift.pk, roster_date.weekday()) not in scheduled:
                        errors.append(
                            f"Row {row}, {roster_date}: '{value}' has no schedule "
                            "on this weekday. Set its times in the roster grid."
                        )
                        skipped += 1
                        continue

                entry = existing.get((emp.pk, roster_date))
                if entry is None:
                    if is_off and resolved.day(emp.pk, roster_date).kind in (
                        "holiday",
                        "company_leave",
                    ):
                        skipped += 1
                        continue
                    Roster.objects.create(
                        employee=emp,
                        date=roster_date,
                        shift=shift,
                        department=dept,
                        is_off=is_off,
                        is_published=False,
                        source="manual",
                        created_by=publisher,
                    )
                    created += 1
                else:
                    changed = entry.is_off != is_off or entry.shift_id != (
                        shift.pk if shift else None
                    )
                    entry.shift = shift
                    entry.is_off = is_off
                    entry.source = "manual"
                    entry.start_time = None
                    entry.end_time = None
                    entry.minimum_working_hour = None
                    if changed:
                        entry.is_published = False
                    if dept:
                        entry.department = dept
                    entry.save()
                    updated += 1

        return render(
            request,
            "base/roster/roster_import_result.html",
            {
                "created": created,
                "updated": updated,
                "skipped": skipped,
                "past_skipped": past_skipped,
                "errors": errors,
            },
        )

    def _form_error(self, request, message):
        return render(
            request,
            "base/roster/roster_import_form.html",
            {
                "default_week": _week_start().isoformat(),
                "error": message,
            },
        )
