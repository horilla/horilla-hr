"""
This page is handling the cbv methods of asset tab in profile page.
"""

from typing import Any

from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from asset.cbv.request_and_allocation import AllocationList, AssetRequestList
from asset.models import AssetAssignment, AssetRequest
from base.cbv.work_shift_tab import ProfileTabShellView
from employee.cbv.employee_profile import EmployeeProfileView
from employee.models import Employee
from horilla_views.cbv_methods import (
    login_required,
    owner_can_enter,
    record_rule_required,
)
from horilla_views.generic.cbv.views import HorillaNavView, HorillaTabView


# Every view below is opened with the *employee's* id in the url (pk), so the
# decorator has to resolve pk as an Employee. Resolving it as an AssetAssignment
# / AssetRequest id picked some other record's owner, and the employee viewing
# their own profile got "You don't have permission." (and a page refresh, in a
# loop).
# The profile tab's accessibility rule, also on this route (see dispatch_profile_tab).
@method_decorator(
    record_rule_required("asset.cbv.accessibility.asset_accessibility"),
    name="dispatch",
)
@method_decorator(login_required, name="dispatch")
@method_decorator(
    owner_can_enter("asset.view_assetassignment", Employee),
    name="dispatch",
)
class AssetTabListView(AllocationList):
    """
    Asset tab in individual view
    """

    show_saved_filters = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        pk = self.request.resolver_match.kwargs.get("pk")
        self.search_url = reverse("assets-tab-list-view", kwargs={"pk": pk})
        self.view_id = "asset-div"

    columns = AllocationList.columns + [
        (_("Status"), "status_display"),
        (_("Assigned Date"), "assigned_date_display"),
    ]

    def get_queryset(self):
        """
        Returns a filtered queryset of records assigned to a specific employee
        """

        queryset = super().get_queryset()
        pk = self.kwargs.get("pk")
        queryset = self.model.objects.filter(assigned_to_employee_id=pk).exclude(
            return_status__isnull=False
        )
        return queryset


# The profile tab's accessibility rule, also on this route (see dispatch_profile_tab).
@method_decorator(
    record_rule_required("asset.cbv.accessibility.asset_accessibility"),
    name="dispatch",
)
@method_decorator(login_required, name="dispatch")
@method_decorator(
    owner_can_enter("asset.view_assetrequest", Employee),
    name="dispatch",
)
class AssetRequestTab(AssetRequestList):
    """
    Asset request tab
    """

    show_saved_filters = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        pk = self.request.resolver_match.kwargs.get("pk")
        self.search_url = reverse("asset-request-tab-list-view", kwargs={"pk": pk})
        self.view_id = "asset-request-div"

    def get_queryset(self):
        """
        Returns a filtered queryset of records for the requested employee.
        """

        queryset = super().get_queryset()
        pk = self.kwargs.get("pk")
        queryset = self.model.objects.filter(requested_employee_id=pk)
        return queryset


# The profile tab's accessibility rule, also on this route (see dispatch_profile_tab).
@method_decorator(
    record_rule_required("asset.cbv.accessibility.asset_accessibility"),
    name="dispatch",
)
class AssetRequestIndividualTabShell(ProfileTabShellView):
    """
    Shell for the Asset Request profile tab.
    """

    shell_target_id = "asset-request-shell"
    nav_url_name = "asset-request-tab-nav"


# The profile tab's accessibility rule, also on this route (see dispatch_profile_tab).
@method_decorator(
    record_rule_required("asset.cbv.accessibility.asset_accessibility"),
    name="dispatch",
)
@method_decorator(
    owner_can_enter("asset.view_assetrequest", Employee),
    name="dispatch",
)
class AssetRequestIndividualNav(HorillaNavView):
    """
    Minimal nav (Create button only) for the Asset Request profile tab -
    matches the original create_asset_request_accessibility check (perm,
    or viewing your own profile).
    """

    template_name = "generic/inline_nav.html"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        pk = self.request.resolver_match.kwargs.get("pk")
        self.search_url = reverse("asset-request-tab-list-view", kwargs={"pk": pk})
        self.search_swap_target = "#asset-request-shell"
        employee = Employee.objects.filter(pk=pk).first()
        can_create = self.request.user.has_perm("asset.add_assetrequest") or (
            employee and employee.employee_user_id == self.request.user
        )
        if can_create:
            self.create_attrs = f"""
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-get="{reverse('asset-request-creation')}?pk={pk}"
                hx-target="#genericModalBody"
            """

    nav_title = _("Asset Request")


@method_decorator(
    owner_can_enter("asset.view_assetassignment", Employee),
    name="dispatch",
)
class AssetTabView(HorillaTabView):
    """
    generic tab view for asset tab
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "asset-tab"

    def get_context_data(self, **kwargs):
        """
        Adds the employee details and tab information to the context.
        """

        context = super().get_context_data(**kwargs)
        pk = self.kwargs.get("pk")
        context["emp_id"] = pk
        employee = Employee.objects.get(id=pk)
        context["instance"] = employee
        context["tabs"] = [
            {
                "title": _("Assets"),
                "url": f"{reverse('assets-tab-list-view',kwargs={'pk': pk})}",
                "badge": AssetAssignment.objects.filter(assigned_to_employee_id=pk)
                .exclude(return_status__isnull=False)
                .count(),
            },
            {
                "title": _("Asset Request"),
                "url": f"{reverse('asset-request-tab-shell',kwargs={'pk': pk})}",
                "badge": AssetRequest.objects.filter(requested_employee_id=pk).count(),
            },
        ]
        return context


EmployeeProfileView.add_tab(
    tabs=[
        {
            "title": _("Asset"),
            "view": AssetTabView.as_view(),
            "accessibility": "asset.cbv.accessibility.asset_accessibility",
        },
    ]
)
