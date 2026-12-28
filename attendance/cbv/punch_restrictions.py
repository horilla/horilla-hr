"""
The lists on the Punch Restrictions pages (Geofencing, IP Restriction, Punch Treatments), as Horilla list views.

One list and one navigation bar serve the three pages; ``kind`` in the URL says which. The rows are the company
defaults followed by the entries created, as built for the page in ``attendance.views.punch_restrictions``.
"""

import json

from django.apps import apps
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from attendance.punch_filters import PunchEmployeeFilter, PunchTreatmentFilter
from attendance.views.punch_restrictions import (
    PERMISSION,
    _check,
    _default_entries,
    _ids,
    _rule_entries,
    _session_employees,
    _with_a_company,
    set_active_for,
    set_treatment_for,
)
from base.methods import get_session_company
from base.models import AllowedNetwork, PunchTreatment
from employee.models import Employee
from horilla.company_scope import may_write_company
from horilla_views.cbv_methods import login_required, render_template
from horilla_views.generic.cbv.views import HorillaListView, HorillaNavView

TITLES = {
    "location": _("Locations"),
    "network": _("Networks"),
    "treatment": _("Treatments"),
}


def _employees_in_filter(request):
    """The ids of the employees the filter picks, or None when no filter is applied (every entry is listed)."""
    filters = PunchEmployeeFilter(
        request.GET, queryset=_with_a_company(Employee.objects.entire())
    )
    applied = any(any(request.GET.getlist(name)) for name in filters.filters)
    if not applied:
        return None
    return set(filters.qs.values_list("pk", flat=True))


def _picked(text):
    """The row ids a list sent: a JSON list, or ids split by commas."""
    try:
        loaded = json.loads(text or "[]")
    except ValueError:
        loaded = [part for part in str(text).split(",") if part.strip()]
    return [str(item) for item in loaded] if isinstance(loaded, list) else []


class PunchRow:
    """One row of a list: an entry created, or the default of a company."""

    def __init__(self, kind, entry, may_change=True):
        self.kind = kind
        self.may_change = may_change
        self.default = entry["default"]
        self.pk = f"default-{entry['pk']}" if self.default else entry["pk"]
        self.entry_pk = entry["pk"]
        name = str(entry["name"])
        self.name = f"{name} ({_('Default')})" if self.default else name
        self.company = str(entry["company"])
        self.detail = str(entry["detail"])
        count = entry["reach"]
        self.applies_to = f"{count} {_('Employee') if count == 1 else _('Employees')}"
        # a click on the row opens the form to edit it
        self.row_url = (
            reverse("punch-default-form", args=[kind, entry["pk"]])
            if self.default
            else reverse("punch-rule-form", args=[kind, entry["pk"]])
        )
        self.active = str(_("Yes") if entry["active"] else _("No"))

    def action_col(self):
        """Edit and remove, for the row."""
        return render_template(
            path="attendance/settings/_punch_action_col.html", context={"row": self}
        )


class _PunchAccess:
    """404 for an unknown kind, a refusal for someone who may not manage it."""

    def dispatch(self, request, *args, **kwargs):
        refused = _check(request, self.kind)
        if refused:
            return refused
        return super().dispatch(request, *args, **kwargs)


class PunchRuleList(_PunchAccess, HorillaListView):
    """The list of one kind: a subclass for each, as a list view is bound to a model."""

    kind = ""
    bulk_select_option = False
    show_toggle_form = False
    columns = [
        (_("Name"), "name"),
        (_("Company"), "company"),
        (_("Details"), "detail"),
        (_("Applies To"), "applies_to"),
        (_("Active"), "active"),
    ]
    action_method = "action_col"
    # the update of the rows picked: its form and its change are ours (see below), for the kinds that offer it
    bulk_update_fields = []
    row_attrs = """
                hx-get="{row_url}"
                hx-trigger="click"
                hx-target="#genericModalBody"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.view_id = f"punch-rules-{self.kind}"

    def select_all(self, *args, **kwargs):
        """The ids the Select button picks: every row, the company defaults as ``default-<id>``."""
        return json.dumps([row.pk for row in self.get_queryset()])

    def handler_permission(self, handler) -> str:
        return PERMISSION[self.kind]

    def bulk_update_accessibility(self) -> bool:
        return self.request.user.has_perm(PERMISSION[self.kind])

    def serve_bulk_form(self, request):
        """The form of the Update button: the active status to give the rows picked."""
        if not self.bulk_update_accessibility():
            return HttpResponse("You don't have permission")
        tokens = _picked(request.POST.get("instance_ids", ""))
        return render(
            request,
            "attendance/settings/punch_rule_bulk.html",
            {
                "post_path": self.post_bulk_path,
                "ids": json.dumps(tokens),
                "count": len(tokens),
                "title": TITLES[self.kind],
            },
        )

    def handle_bulk_submission(self, request):
        """Give the status chosen to the rows picked, then close the form and reload the list."""
        if not self.bulk_update_accessibility():
            return HttpResponse("You don't have permission")
        tokens = _picked(request.POST.get("instance_ids", ""))
        chosen = request.POST.get("is_active")
        if chosen not in ("true", "false"):
            return self.serve_bulk_form(request)
        company = get_session_company(request)
        count = set_active_for(
            self.kind,
            tokens,
            chosen == "true",
            company,
            shared=company is None and may_write_company(request.user, None),
        )
        # the selection is spent: it must not come back as a count with nothing ticked when the list reloads
        request.session["hlv_selected_ids"] = []
        messages.success(
            request, _("Status Saved For %(count)s Entries.") % {"count": count}
        )
        return HttpResponse(
            f"""
            <script id="punchBulkDone">
                $("#punchBulkDone").closest(".oh-modal--show").removeClass("oh-modal--show");
                $("#{self.selected_instances_key_id}").attr("data-ids", "[]");
                if (typeof clearSelectionsOnTabSwitch === "function") {{ clearSelectionsOnTabSwitch("{self.view_id}"); }}
                $(".reload-record").click();
                $("#reloadMessagesButton").click();
            </script>
            """
        )

    def get_queryset(self, *args, **kwargs):
        self._saved_filters = self.request.GET.copy()
        company = get_session_company(self.request)
        within = _employees_in_filter(self.request)
        entries = _default_entries(self.kind, company, within) + _rule_entries(
            self.kind, company, within
        )
        may_change_shared = may_write_company(self.request.user, None)
        self.queryset = [
            PunchRow(
                self.kind, entry, may_change_shared or not entry.get("shared", False)
            )
            for entry in entries
        ]
        return self.queryset


@method_decorator(login_required, name="dispatch")
class NetworkList(PunchRuleList):
    kind = "network"
    model = AllowedNetwork
    # the networks can be picked and switched on or off together
    bulk_select_option = True
    bulk_update = True
    bulk_update_fields = ["is_active"]


@method_decorator(login_required, name="dispatch")
class TreatmentList(PunchRuleList):
    kind = "treatment"
    model = PunchTreatment


LISTS = {"network": NetworkList, "treatment": TreatmentList}
if apps.is_installed("geofencing"):
    from geofencing.models import GeoLocation

    @method_decorator(login_required, name="dispatch")
    class LocationList(PunchRuleList):
        kind = "location"
        model = GeoLocation
        # the locations can be picked and switched on or off together
        bulk_select_option = True
        bulk_update = True
        bulk_update_fields = ["is_active"]

    LISTS["location"] = LocationList


def punch_rule_list(request, kind):
    """The list of ``kind`` (404 for one that does not exist)."""
    if kind not in LISTS:
        raise Http404
    return LISTS[kind].as_view()(request)


@method_decorator(login_required, name="dispatch")
class PunchRuleNav(_PunchAccess, HorillaNavView):
    """The title and Create button of one kind."""

    kind = ""
    # the compact card-header bar the other settings lists use (grace time, ...)
    template_name = "generic/inline_nav.html"
    filter_instance = PunchEmployeeFilter()
    filter_body_template = "attendance/settings/punch_filter.html"
    modern_filter = True

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.nav_title = TITLES.get(self.kind, "")
        self.search_url = reverse("punch-rule-list", args=[self.kind])
        self.search_swap_target = f"#punch-list-{self.kind}"
        self.create_attrs = f"""
            onclick="event.stopPropagation();"
            data-toggle="oh-modal-toggle"
            data-target="#genericModal"
            hx-target="#genericModalBody"
            hx-get="{reverse('punch-rule-form', args=[self.kind])}"
        """


# ---------------------------------------------------------------- the employees and their treatment
@method_decorator(login_required, name="dispatch")
class PunchTreatmentList(HorillaListView):
    """Every employee with their treatment, which can be changed from the row."""

    model = Employee
    filter_class = PunchTreatmentFilter
    bulk_select_option = True
    bulk_update = True
    records_per_page = 20
    show_toggle_form = False
    quick_export = False
    # the Update button of the select toolbar: its form and its change are ours (see below)
    bulk_update_fields = ["mode"]
    columns = [
        (_("Name"), "get_full_name", "get_avatar"),
        (_("Badge ID"), "badge_id"),
        (_("Department"), "employee_work_info__department_id"),
        (_("Treatment"), "punch_treatment_col"),
    ]
    # shares of the width, so the table fits whatever the screen: long values are cut short, never scrolled to
    header_attrs = {
        "get_full_name": """ style="width:26% !important" """,
        "badge_id": """ style="width:14% !important" """,
        "employee_work_info__department_id": """ style="width:20% !important" """,
        "punch_treatment_col": """ style="width:40% !important" """,
    }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.view_id = "punch-employee-treatments"
        self.search_url = reverse("punch-treatment-list")

    def handler_permission(self, handler) -> str:
        return PERMISSION["treatment"]

    def bulk_update_accessibility(self) -> bool:
        return self.request.user.has_perm("attendance.add_attendance")

    def serve_bulk_form(self, request):
        """The form of the Update button: the treatment to give the employees selected."""
        if not self.bulk_update_accessibility():
            return HttpResponse("You don't have permission")
        ids = _ids(request.POST.get("instance_ids", ""))
        return render(
            request,
            "attendance/settings/punch_treatment_bulk.html",
            {
                "post_path": self.post_bulk_path,
                "ids": json.dumps(ids),
                "count": _session_employees(request).filter(pk__in=ids).count(),
                "choices": PunchTreatment.MODE_CHOICES,
                "default": PunchTreatment.DEFAULT_MODE,
            },
        )

    def handle_bulk_submission(self, request):
        """Give the treatment chosen to the employees selected, then close the form and reload the list."""
        if not self.bulk_update_accessibility():
            return HttpResponse("You don't have permission")
        ids = _ids(request.POST.get("instance_ids", ""))
        mode = request.POST.get("mode")
        if mode not in dict(PunchTreatment.MODE_CHOICES):
            return self.serve_bulk_form(request)
        count = set_treatment_for(_session_employees(request).filter(pk__in=ids), mode)
        # the selection is spent: it must not come back as a count with nothing ticked when the list reloads
        request.session["hlv_selected_ids"] = []
        messages.success(
            request, _("Treatment Saved For %(count)s Employees.") % {"count": count}
        )
        return HttpResponse(
            f"""
            <script id="punchBulkDone">
                $("#punchBulkDone").closest(".oh-modal--show").removeClass("oh-modal--show");
                $("#{self.selected_instances_key_id}").attr("data-ids", "[]");
                if (typeof clearSelectionsOnTabSwitch === "function") {{ clearSelectionsOnTabSwitch("{self.view_id}"); }}
                $(".reload-record").click();
                $("#reloadMessagesButton").click();
            </script>
            """
        )

    def dispatch(self, request, *args, **kwargs):
        refused = _check(request, "treatment")
        if refused:
            return refused
        return super().dispatch(request, *args, **kwargs)

    def get_queryset(self, queryset=None, filtered=False, *args, **kwargs):
        people = _session_employees(self.request)
        people = people.select_related(
            "employee_work_info__department_id", "punch_treatment"
        ).order_by("employee_first_name", "employee_last_name", "pk")
        return super().get_queryset(queryset=people, filtered=filtered, *args, **kwargs)


@method_decorator(login_required, name="dispatch")
class PunchTreatmentNav(HorillaNavView):
    """The search, filters, grouping and the bulk update of the treatment list."""

    template_name = "generic/inline_nav.html"
    nav_title = _("Employee Treatments")
    filter_instance = PunchTreatmentFilter()
    filter_body_template = "attendance/settings/punch_filter.html"
    search_swap_target = "#listContainer"
    modern_filter = True

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("punch-treatment-list")

    def dispatch(self, request, *args, **kwargs):
        refused = _check(request, "treatment")
        if refused:
            return refused
        return super().dispatch(request, *args, **kwargs)
