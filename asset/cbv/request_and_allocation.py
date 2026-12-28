"""
Request and allocation page
"""

from datetime import timedelta
from typing import Any

from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods
from django.views.generic.edit import DeleteView

from asset import decisions
from asset.events import log_event
from asset.filters import (
    AssetAllocationFilter,
    AssetRenewalFilter,
    AssetRequestFilter,
    AssetServiceRequestFilter,
    CustomAssetFilter,
)
from asset.forms import (
    AssetAllocationForm,
    AssetReassignForm,
    AssetRequestForm,
    AssetServiceRequestForm,
)
from asset.models import (
    Asset,
    AssetAssignment,
    AssetItem,
    AssetRequest,
    AssetServiceRequest,
    ReturnImages,
)
from base.methods import filtersubordinates
from employee.models import Employee
from horilla.company_scope import (
    holds_permission_on,
    work_in_company_of,
    work_where_held,
)
from horilla.horilla_middlewares import _thread_locals
from horilla.http.response import HorillaRedirect
from horilla.methods import handle_no_permission, horilla_users_with_perms
from horilla_views.cbv_methods import (
    login_required,
    owner_can_enter,
    permission_required,
)
from horilla_views.generic.cbv.views import (
    HorillaDetailedView,
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    HorillaTabContentShell,
    HorillaTabView,
    TemplateView,
)
from notifications.signals import notify


@method_decorator(login_required, name="dispatch")
class RequestAndAllocationView(TemplateView):
    """
    for request and allocation page
    """

    template_name = "cbv/request_and_allocation/request_and_allocation.html"

    def get(self, request, *args, **kwargs):
        # Stash ?asset_request_status in the session for AssetRequestList to pick
        # up, since it'd otherwise be dropped when the page's htmx filter form rebuilds the URL.
        status = request.GET.get("asset_request_status")
        if status:
            request.session["asset_request_deep_link_status"] = status
        else:
            request.session.pop("asset_request_deep_link_status", None)
        return super().get(request, *args, **kwargs)


@method_decorator(login_required, name="dispatch")
class AllocationList(HorillaListView):
    """
    For both  asset allocation and asset tab
    """

    # view_id = "view-container"

    bulk_update_fields = ["asset_id__expiry_date"]

    model = AssetAssignment
    filter_class = AssetAllocationFilter

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("list-asset")

    def get_queryset(self, *args, **kwargs):
        # Who holds which asset: everyone with the view permission, otherwise
        # the caller's own and their reports' allocations.
        queryset = super().get_queryset(*args, **kwargs)
        return filtersubordinates(
            self.request,
            queryset,
            "asset.view_assetassignment",
            field="assigned_to_employee_id",
        )

    columns = [
        (_("Asset"), "asset_id", "get_avatar"),
        (_("Category"), "asset_id__asset_category_id"),
        (_("Warranty Expiry Date"), "asset_id__expiry_date"),
    ]

    header_attrs = {
        "action": """ style = "width:140px !important" """,
        "asset_id": """ style = "width:250px !important" """,
        "asset_id__asset_category_id": """ style = "width:250px !important" """,
        "asset_id__expiry_date": """ style = "width:250px !important" """,
    }

    sortby_mapping = [
        (_("Category"), "asset_id__asset_category_id__asset_category_name"),
        (_("Warranty Expiry Date"), "asset_id__expiry_date"),
    ]

    action_method = "asset_action"

    row_attrs = """
        hx-get='{detail_view_asset}?instance_ids={ordered_ids}'
        hx-target="#genericModalBody"
        data-target="#genericModal"
        data-toggle="oh-modal-toggle"
    """

    # Mixed fields from both tabs' models; HorillaListView falls back silently
    # for whichever fields don't exist on the currently active tab's model.
    nested_group_by_fields = [
        ("requested_employee_id", _("Asset Request / Employee")),
        ("asset_category_id", _("Asset Request / Asset Category")),
        ("asset_request_date", _("Asset Request / Request Date")),
        ("asset_request_status", _("Asset Request / Status")),
        ("assigned_to_employee_id", _("Asset Allocation / Employee")),
        ("assigned_date", _("Asset Allocation / Assigned Date")),
        ("return_date", _("Asset Allocation / Return Date")),
    ]


@method_decorator(login_required, name="dispatch")
class AssetList(AllocationList):
    """
    Asset tab
    """

    # view_id = "assetlist"
    def get_queryset(self):
        """
        Returns a queryset of AssetRequest objects filtered by
        the current user's employee ID.
        """
        queryset = super().get_queryset()
        employee = self.request.user.employee_get
        queryset = queryset.filter(assigned_to_employee_id=employee).exclude(
            return_status__isnull=False
        )
        return queryset

    selected_instances_key_id = "assetlistInstances"


@method_decorator(login_required, name="dispatch")
class AssetAllocationList(AllocationList):
    """
    Asset allocation tab
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("list-asset-allocation")

        if any(
            self.request.user.has_perm(p)
            for p in [
                "asset.delete_assetassignment",
                "asset.change_assetassignment",
                "asset.add_assetassignment",
            ]
        ):
            self.action_method = "allocation_action"
            self.option_method = "allocation_option"

    header_attrs = {
        "option": """ style = "width:110px !important" """,
        "action": """ style = "width:140px !important" """,
    }

    columns = [
        (
            _("Allocated User"),
            "assigned_to_employee_id",
            "assigned_to_employee_id__get_avatar",
        ),
        (_("Asset"), "asset_id__asset_name"),
        (_("Asset Item"), "asset_item_id__tracking_id"),
        (_("Assigned Date"), "assigned_date"),
        (_("Return Date"), "return_status_col"),
        (_("Return Status"), "return_status"),
    ]

    sortby_mapping = [
        (_("Allocated User"), "assigned_to_employee_id__get_full_name"),
        (_("Asset"), "asset_id__asset_name"),
        (_("Asset Item"), "asset_item_id__tracking_id"),
        (_("Assigned Date"), "assigned_date"),
        (_("Return Date"), "return_status_col"),
        (_("Return Status"), "return_status"),
    ]

    row_attrs = """
        hx-get='{detail_view_asset_allocation}'
        hx-target="#genericModalBody"
        data-target="#genericModal"
        data-toggle="oh-modal-toggle"
    """


@method_decorator(login_required, name="dispatch")
class AssetRequestList(HorillaListView):
    """
    Asset Request Tab
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

        self.search_url = reverse("list-asset-request")
        # self.view_id = "view-container"
        self.action_method = "action_col"

    model = AssetRequest
    filter_class = AssetRequestFilter

    def get_queryset(self):
        """
        Returns a filtered queryset of AssetRequest objects
        based on user permissions and employee ID.
        """

        queryset = super().get_queryset()
        queryset = filtersubordinates(
            request=self.request,
            perm="asset.view_assetrequest",
            queryset=queryset,
            field="requested_employee_id",
        ) | queryset.filter(requested_employee_id=self.request.user.employee_get)

        # Deep-link fallback from RequestAndAllocationView.get; checked by key
        # presence (not truthiness) since clearing the status chip resubmits
        # the field as "", which must not re-trigger this fallback.
        if "asset_request_status" not in self.request.GET:
            deep_link_status = self.request.session.get(
                "asset_request_deep_link_status"
            )
            if deep_link_status:
                queryset = queryset.filter(asset_request_status=deep_link_status)
                # Reflect it in the "Filters:" chip row too, which reads
                # _saved_filters rather than the queryset itself.
                saved_filters = self._saved_filters.copy()
                saved_filters["asset_request_status"] = deep_link_status
                self._saved_filters = saved_filters
        else:
            self.request.session.pop("asset_request_deep_link_status", None)
        return queryset

    columns = [
        (
            _("Request User"),
            "requested_employee_id",
            "requested_employee_id__get_avatar",
        ),
        (_("Asset Category"), "asset_category_id"),
        (_("Requested Date"), "asset_request_date"),
        (_("Status"), "status_col"),
    ]

    header_attrs = {"action": """ style = "width:180px !important" """}

    sortby_mapping = [
        ("Request User", "requested_employee_id__get_full_name"),
        ("Asset Category", "asset_category_id__asset_category_name"),
        ("Requested Date", "asset_request_date"),
        ("Status", "status_col"),
    ]

    row_attrs = """
        hx-get='{detail_view_asset_request}?instance_ids={ordered_ids}'
        hx-target="#genericModalBody"
        data-target="#genericModal"
        data-toggle="oh-modal-toggle"
    """

    # Mirrors AllocationList.nested_group_by_fields
    nested_group_by_fields = [
        ("requested_employee_id", _("Asset Request / Employee")),
        ("asset_category_id", _("Asset Request / Asset Category")),
        ("asset_request_date", _("Asset Request / Request Date")),
        ("asset_request_status", _("Asset Request / Status")),
        ("assigned_to_employee_id", _("Asset Allocation / Employee")),
        ("assigned_date", _("Asset Allocation / Assigned Date")),
        ("return_date", _("Asset Allocation / Return Date")),
    ]


@method_decorator(login_required, name="dispatch")
class AssetServiceRequestList(HorillaListView):
    """
    Service Request Tab -- every service request for managers with
    asset.change_assetassignment, otherwise only the user's own and their
    subordinates' requests.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("list-asset-service-request")
        self.action_method = "list_action_col"

    model = AssetServiceRequest
    filter_class = AssetServiceRequestFilter

    def get_queryset(self):
        """
        Returns the service requests visible to the current user.
        """
        queryset = super().get_queryset()
        return filtersubordinates(
            request=self.request,
            perm="asset.change_assetassignment",
            queryset=queryset,
            field="requested_employee_id",
        )

    header_attrs = {"action": """ style = "width:120px !important" """}

    columns = [
        (
            _("Requested By"),
            "requested_employee_id",
            "requested_employee_id__get_avatar",
        ),
        (_("Asset"), "assignment_id__asset_id"),
        (_("Requested Date"), "request_date"),
        (_("Status"), "status_col"),
    ]

    sortby_mapping = [
        ("Requested By", "requested_employee_id__get_full_name"),
        ("Asset", "assignment_id__asset_id__asset_name"),
        ("Requested Date", "request_date"),
        ("Status", "status_col"),
    ]

    row_status_indications = [
        (
            "blue--dot",
            _("Requested"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('Requested');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "orange--dot",
            _("In Progress"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('In Progress');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "yellow--dot",
            _("Completed"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('Completed');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "red--dot",
            _("Rejected"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('Rejected');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "gray--dot",
            _("Returned"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('Returned');
                $('#applyFilter').click();
            "
            """,
        ),
    ]
    row_status_class = "{row_status_class}"

    row_attrs = """
        hx-get='{detail_view_url}'
        hx-target="#genericModalBody"
        data-target="#genericModal"
        data-toggle="oh-modal-toggle"
    """


@method_decorator(login_required, name="dispatch")
@method_decorator(require_http_methods(["POST"]), name="dispatch")
@method_decorator(
    permission_required(perm="asset.delete_assetassignment"), name="dispatch"
)
class AssetAllocationDelete(DeleteView):
    """
    This the Asset Allocation Delete View
    """

    model = AssetAssignment

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        asset_item = self.object.asset_item_id
        was_active = not self.object.return_date
        self.object.delete()
        if was_active and asset_item:
            asset_item.status = "Available"
            asset_item.save()
        messages.success(request, _("Allocation deleted successfully"))

        return HorillaFormView.HttpResponse()


@method_decorator(login_required, name="dispatch")
@method_decorator(require_http_methods(["POST"]), name="dispatch")
@method_decorator(
    permission_required(perm="asset.delete_assetrequest"), name="dispatch"
)
class AssetRequestDelete(DeleteView):
    """
    This the Asset Request Delete View
    """

    model = AssetRequest

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        self.object.delete()
        messages.success(request, _("Asset request deleted successfully"))

        return HorillaFormView.HttpResponse()


def _query_for_tab(params, filter_class, all_filters):
    """
    The query string for one tab: the page's query minus the filters that only
    other tabs' lists have, and minus the "+ Add filter" rows (custom_field /
    custom_lookup / custom_value) that name a field this tab's filter doesn't
    offer. Parameters nobody's filter owns (filter_applied, nested_fields,
    search ...) go through.
    """
    own = set(filter_class.base_filters)
    foreign = set()
    for other in all_filters:
        foreign |= set(other.base_filters)
    foreign -= own
    custom = ("custom_field", "custom_lookup", "custom_value")

    query = QueryDict(mutable=True)
    for key, values in params.lists():
        if key in foreign or key in custom:
            continue
        query.setlist(key, values)

    allowed = {field["key"] for field in filter_class().custom_filter_fields}
    rows = zip(*(params.getlist(key) for key in custom))
    for field, lookup, value in rows:
        if field in allowed:
            query.appendlist("custom_field", field)
            query.appendlist("custom_lookup", lookup)
            query.appendlist("custom_value", value)
    return query.urlencode()


@method_decorator(login_required, name="dispatch")
class RequestAndAllocationTab(HorillaTabView):
    """
    Tab View
    """

    # Asset, Asset Request, Asset Allocation and Service Request are lists of
    # different records, so a filter saved on one must not apply on another.
    share_saved_filters_across_tabs = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "assetReqAllocContainer"
        if not self.request or not self.request.user.is_authenticated:
            return
        employee = self.request.user.employee_get
        asset_qs = AssetAssignment.objects.filter(
            assigned_to_employee_id=employee
        ).exclude(return_status__isnull=False)
        asset_count = AssetAllocationFilter(
            self.request.GET, queryset=asset_qs
        ).qs.count()

        request_qs = (
            filtersubordinates(
                request=self.request,
                perm="asset.view_assetrequest",
                queryset=AssetRequest.objects.all(),
                field="requested_employee_id",
            )
            | AssetRequest.objects.filter(requested_employee_id=employee)
        ).distinct()
        request_count = AssetRequestFilter(
            self.request.GET, queryset=request_qs
        ).qs.count()

        allocation_count = AssetAllocationFilter(
            self.request.GET,
            queryset=filtersubordinates(
                self.request,
                AssetAssignment.objects.all(),
                "asset.view_assetassignment",
                field="assigned_to_employee_id",
            ),
        ).qs.count()

        service_request_count = AssetServiceRequestFilter(
            self.request.GET,
            queryset=filtersubordinates(
                request=self.request,
                perm="asset.change_assetassignment",
                queryset=AssetServiceRequest.objects.all(),
                field="requested_employee_id",
            ),
        ).qs.count()

        # Each tab's shell hands its query string on to its own nav and list. Without
        # it they only had HX-Current-Url to go on, which is stale when the page was
        # reached by a boosted (htmx) navigation -- so a deep link such as
        # ?assigned_to_employee_id=<id> filtered the first time and not after.
        # Each tab only gets the filters its own list understands: a deep link
        # made for one tab (?asset_request_status=Requested&custom_field=...)
        # must not show up as filter tags on the others.
        extra_params = self.request.GET.copy()
        extra_params.pop("open_tab", None)
        extra_params.pop("view", None)
        all_filters = (
            AssetAllocationFilter,
            CustomAssetFilter,
            AssetRequestFilter,
            AssetServiceRequestFilter,
        )

        def tab_url(name, filter_class):
            query = _query_for_tab(extra_params, filter_class, all_filters)
            url = reverse(name)
            return f"{url}?{query}" if query else url

        self.tabs = [
            {
                "title": _("My Assets"),
                "url": tab_url("req-alloc-asset-tab-shell", AssetAllocationFilter),
                "badge": asset_count,
                "query_scoped": True,
            },
            {
                "title": _("Asset Request"),
                "url": tab_url("req-alloc-asset-request-tab-shell", AssetRequestFilter),
                "badge": request_count,
                "query_scoped": True,
            },
            {
                "title": _("Service Request"),
                "url": tab_url(
                    "req-alloc-service-request-tab-shell", AssetServiceRequestFilter
                ),
                "badge": service_request_count,
                "query_scoped": True,
            },
        ]
        if self.request.user.has_perm("asset.view_assetassignment"):
            self.tabs.append(
                {
                    "title": _("Asset Allocation"),
                    "url": tab_url(
                        "req-alloc-asset-allocation-tab-shell", AssetAllocationFilter
                    ),
                    "badge": allocation_count,
                    "query_scoped": True,
                },
            )


@method_decorator(login_required, name="dispatch")
class AssetNav(HorillaNavView):
    """
    Independent Nav for the Asset tab. No create flow of its own (this tab
    just lists the logged-in employee's own allocations).
    """

    nav_title = _("My Assets")
    filter_instance = CustomAssetFilter()
    filter_form_context_name = "form"
    filter_body_template = "cbv/request_and_allocation/asset_filter.html"
    # Modern slide-over filter panel (generic/horilla_nav.html's {% if modern_filter %} branch).
    modern_filter = True

    group_by_fields = [
        ("assigned_to_employee_id", _("Employee")),
        ("assigned_date", _("Assigned Date")),
        ("return_date", _("Return Date")),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("list-asset")
        self.search_swap_target = "#assetListContainer"


@method_decorator(login_required, name="dispatch")
class AssetRequestNav(HorillaNavView):
    """
    Independent Nav for the Asset Request tab.
    """

    nav_title = _("Asset Request")
    filter_instance = AssetRequestFilter()
    filter_form_context_name = "form"
    filter_body_template = "cbv/request_and_allocation/asset_request_filter.html"
    # Modern slide-over filter panel; AssetRequestFilter.ajax_fields feeds its AJAX comboboxes.
    modern_filter = True

    group_by_fields = [
        ("requested_employee_id", _("Employee")),
        ("asset_category_id", _("Asset Category")),
        ("asset_request_date", _("Request Date")),
        ("asset_request_status", _("Status")),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("list-asset-request")
        self.search_swap_target = "#assetRequestListContainer"
        self.search_in = [
            ("requested_employee_id", _("Employee")),
            ("asset_category_id", _("Asset Category")),
        ]
        self.create_attrs = f"""
                            data-toggle="oh-modal-toggle"
                            data-target="#genericModal"
                            hx-get="{reverse('asset-request-creation')}"
                            hx-target="#genericModalBody"
                            """


@method_decorator(login_required, name="dispatch")
class AssetServiceRequestNav(HorillaNavView):
    """
    Independent Nav for the Service Request tab. No create flow of its
    own -- employees file a service request from their own My Assets tab.
    """

    nav_title = _("Service Request")
    filter_instance = AssetServiceRequestFilter()
    filter_form_context_name = "form"
    filter_body_template = (
        "cbv/request_and_allocation/asset_service_request_filter.html"
    )
    modern_filter = True

    group_by_fields = [
        ("requested_employee_id", _("Employee")),
        ("request_date", _("Request Date")),
        ("status", _("Status")),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("list-asset-service-request")
        self.search_swap_target = "#assetServiceRequestListContainer"
        if self.request.user.has_perm("asset.change_assetassignment"):
            self.create_attrs = f"""
                                data-toggle="oh-modal-toggle"
                                data-target="#genericModal"
                                hx-get="{reverse('asset-service-request-creation')}"
                                hx-target="#genericModalBody"
                                """


@method_decorator(login_required, name="dispatch")
class AssetAllocationNav(HorillaNavView):
    """
    Independent Nav for the Asset Allocation tab.
    """

    nav_title = _("Asset Allocation")
    filter_instance = AssetAllocationFilter()
    filter_form_context_name = "form"
    filter_body_template = "cbv/request_and_allocation/asset_allocation_filter.html"
    # Modern slide-over filter panel; AssetAllocationFilter.ajax_fields feeds its AJAX comboboxes.
    modern_filter = True

    group_by_fields = [
        ("assigned_to_employee_id", _("Employee")),
        ("assigned_date", _("Assigned Date")),
        ("return_date", _("Return Date")),
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("list-asset-allocation")
        self.search_swap_target = "#assetAllocationListContainer"
        self.search_in = [
            ("assigned_to_employee_id", _("Employee")),
            ("asset_id", _("Asset")),
        ]
        if self.request.user.has_perm("asset.add_assetassignment"):
            self.create_attrs = f"""
                                data-toggle="oh-modal-toggle"
                                data-target="#genericModal"
                                hx-get="{reverse('asset-allocate-creation')}"
                                hx-target="#genericModalBody"
                                """
        if self.request.user.has_perm("asset.view_assetassignment"):
            self.actions = [
                {
                    "action": _("Asset Renewal"),
                    "attrs": f"""
                        href="{reverse('asset-renewal')}"
                    """,
                }
            ]


class AssetTabShell(HorillaTabContentShell):
    nav_url_name = "req-alloc-asset-nav"
    container_id = "assetListContainer"
    tabs_root_id = "assetReqAllocContainer"


class AssetRequestTabShell(HorillaTabContentShell):
    nav_url_name = "req-alloc-asset-request-nav"
    container_id = "assetRequestListContainer"
    tabs_root_id = "assetReqAllocContainer"


class AssetAllocationTabShell(HorillaTabContentShell):
    nav_url_name = "req-alloc-asset-allocation-nav"
    container_id = "assetAllocationListContainer"
    tabs_root_id = "assetReqAllocContainer"


class AssetServiceRequestTabShell(HorillaTabContentShell):
    nav_url_name = "req-alloc-service-request-nav"
    container_id = "assetServiceRequestListContainer"
    tabs_root_id = "assetReqAllocContainer"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    owner_can_enter(
        "asset.view_assetassignment",
        AssetAssignment,
        employee_field="assigned_to_employee_id",
    ),
    name="dispatch",
)
class AssetDetailView(HorillaDetailedView):
    """
    detail view of asset tab
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.body = [
            (_("Serial No."), "asset_id__asset_tracking_id"),
            (_("Batch No"), "asset_id__asset_lot_number_id"),
            (_("Assigned Date"), "assigned_date"),
            (_("Status"), "asset_detail_status"),
            (_("Assigned by"), "assigned_by_employee_id"),
            (_("Description"), "asset_id__asset_description"),
            # ("Category","asset_id__asset_category_id")
        ]
        self.cols = {
            "asset_id__asset_description": 12,
        }

    action_method = "asset_detail_action"

    model = AssetAssignment
    title = _("Asset Information")
    header = {
        "title": "asset_id__asset_name",
        "subtitle": "asset_id__asset_category_id",
        "avatar": "get_avatar",
    }


@method_decorator(login_required, name="dispatch")
@method_decorator(
    owner_can_enter(
        "asset.view_assetrequest", AssetRequest, employee_field="requested_employee_id"
    ),
    name="dispatch",
)
class AssetRequestDetailView(HorillaDetailedView):
    """
    detail view of asset request tab
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.body = [
            (_("Asset Category"), "asset_category_id"),
            (_("Requested Date"), "asset_request_date"),
            (_("Status"), "status_col"),
            (_("Request Description"), "description"),
        ]

        self.cols = {
            "description": 12,
        }

    model = AssetRequest
    title = _("Details")
    header = {
        "title": "requested_employee_id",
        "subtitle": "asset_request_detail_subtitle",
        "avatar": "requested_employee_id__get_avatar",
    }
    action_method = "detail_action_col"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    owner_can_enter(
        "asset.view_assetassignment",
        AssetAssignment,
        employee_field="assigned_to_employee_id",
    ),
    name="dispatch",
)
class AssetAllocationDetailView(HorillaDetailedView):
    """
    detail view of asset allocation tab
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.body = [
            (_("Returned Status"), "return_status"),
            (_("Allocated User"), "assigned_by_employee_id"),
            (_("Allocated Date"), "assigned_date"),
            (_("Return Date"), "return_date"),
            (_("Asset"), "asset_id__asset_name"),
            (_("Asset Item"), "asset_item_id__tracking_id"),
            (_("Status"), "detail_status"),
            (_("Return Description"), "return_condition"),
        ]

        self.cols = {
            "return_condition": 12,
        }

    model = AssetAssignment
    title = _("Details")
    header = {
        "title": "assigned_to_employee_id",
        "subtitle": "asset_allocation_detail_subtitle",
        "avatar": "assigned_to_employee_id__get_avatar",
    }
    action_method = "asset_allocation_detail_action"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    owner_can_enter(
        "asset.view_assetassignment",
        AssetAssignment,
        employee_field="assigned_to_employee_id",
    ),
    name="dispatch",
)
class AssetServiceRequestHistoryView(HorillaDetailedView):
    """
    Read-only view of every service request ever raised against one
    allocation, newest first -- opened from a button on that request's
    own detail view (AssetServiceRequestDetailView), since an allocation
    can be serviced, completed, and serviced again any number of times.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.body = [
            (_("Service History"), "service_history_display", True),
        ]
        self.cols = {
            "service_history_display": 12,
        }

    model = AssetAssignment
    title = _("Service Requests")
    header = {
        "title": "asset_id",
        "subtitle": "asset_allocation_detail_subtitle",
        "avatar": "get_avatar",
    }


@method_decorator(login_required, name="dispatch")
@method_decorator(
    owner_can_enter(
        "asset.view_assetservicerequest",
        AssetServiceRequest,
        employee_field="requested_employee_id",
    ),
    name="dispatch",
)
class AssetServiceRequestDetailView(HorillaDetailedView):
    """
    Detail view of a single service request. Status is a stepper at the
    top right (self-submits back to this same view); notes accumulate
    below it as a log, one or more per request. History gives access to
    every other request raised on the same allocation.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.body = [
            (_(""), "status_edit_display", True),
            (_("Asset"), "assignment_id__asset_id"),
            (_("Requested Date"), "request_date"),
            (_("Issue Description"), "issue_description"),
            (_("Notes"), "notes_display", True),
        ]
        self.cols = {
            "assignment_id__asset_id": 6,
            "status_edit_display": 12,
            "issue_description": 12,
            "notes_display": 12,
        }

    model = AssetServiceRequest
    title = _("Service Request")
    header = {
        "title": "assignment_id__asset_id",
        "subtitle": "requested_employee_id",
        "avatar": "requested_employee_id__get_avatar",
    }
    action_method = "list_action_col"

    def post(self, request, *args, **kwargs):
        instance = AssetServiceRequest.objects.filter(pk=kwargs.get("pk")).first()
        if not instance:
            messages.error(request, _("Service request not found."))
            return self.get(request, *args, **kwargs)
        if not holds_permission_on(
            request.user, "asset.change_assetassignment", instance
        ):
            messages.error(request, _("You don't have permission."))
            return self.get(request, *args, **kwargs)

        if "status" in request.POST:
            new_status = request.POST.get("status")
            if new_status in dict(AssetServiceRequest.STATUS):
                if new_status == "In Progress" and instance.status != "In Progress":
                    log_event(
                        instance.assignment_id.asset_id,
                        "service_in_progress",
                        employee=instance.requested_employee_id,
                        assignment=instance.assignment_id,
                        service_request=instance,
                    )
                instance.status = new_status
                if new_status in ("Completed", "Rejected"):
                    instance.resolved_by_employee_id = request.user.employee_get
                    instance.resolved_date = timezone.now().date()
                instance.save()
                messages.success(request, _("Service request updated."))
                if new_status in ("Completed", "Rejected"):
                    verb = (
                        gettext_noop("Your asset service request has been completed!")
                        if new_status == "Completed"
                        else gettext_noop("Your asset service request was rejected.")
                    )
                    notify.send(
                        request.user.employee_get,
                        recipient=instance.requested_employee_id.employee_user_id,
                        verb=verb,
                        redirect=reverse("asset-request-allocation-view"),
                        icon=(
                            "checkmark-circle-outline"
                            if new_status == "Completed"
                            else "close-circle-outline"
                        ),
                    )
        return self.get(request, *args, **kwargs)


@method_decorator(login_required, name="dispatch")
class AssetRequestCreateForm(HorillaFormView):
    """
    Create Asset request
    """

    # An employee asks for an asset; dispatch keeps an edit to the owner.
    write_rule = "own asset request"
    model = AssetRequest
    form_class = AssetRequestForm
    template_name = "cbv/request_and_allocation/forms/req_form.html"
    new_display_title = _("Asset Request")

    def dispatch(self, request, *args, **kwargs):
        pk = kwargs.get("pk")
        if pk:
            asset_request = AssetRequest.objects.filter(id=pk).first()
            if asset_request:
                employee = asset_request.requested_employee_id
                is_owner = request.user.employee_get == employee
                has_perm = holds_permission_on(
                    request.user, "asset.change_assetrequest", asset_request
                )
                if not (is_owner or has_perm):
                    messages.error(request, _("You don't have permission."))
                    return HorillaRedirect(request)
                if asset_request.asset_request_status == "Approved":
                    messages.error(request, decisions.ALREADY_DECIDED)
                    return HorillaRedirect(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.request.GET.get("pk"):
            pk = self.request.GET.get("pk")
            # Only someone the form offers this caller anyway.
            field = self.form.fields["requested_employee_id"]
            if pk.isdecimal() and field.queryset.filter(id=pk).exists():
                field.queryset = field.queryset.filter(id=pk)
                field.initial = pk

        if self.form.instance.pk:
            self.form_class.verbose_name = _("Asset Request")
        return context

    def form_valid(self, form: AssetRequestForm) -> HttpResponse:
        """
        Handles validation and saving of an AssetRequestForm.
        """
        if form.is_valid():
            message = _("Asset Request Created Successfully")
            form.save()
            messages.success(self.request, message)
            return self.HttpResponse()
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
class AssetServiceRequestCreateForm(HorillaFormView):
    """
    Create Asset Service Request -- self-service, launched from an
    employee's own My Assets row.
    """

    # An employee reports a problem with an asset assigned to them.
    write_rule = "own service request"
    model = AssetServiceRequest
    form_class = AssetServiceRequestForm
    template_name = "cbv/request_and_allocation/forms/service_request_form.html"
    new_display_title = _("Service Request")

    def get_context_data(self, **kwargs):
        assignment_id = self.request.GET.get("assignment_id")
        if assignment_id:
            assignment = AssetAssignment.objects.filter(pk=assignment_id).first()
            if assignment:
                self.new_display_title = _("Service Request - %(asset)s") % {
                    "asset": assignment.asset_id
                }
        return super().get_context_data(**kwargs)

    def form_valid(self, form: AssetServiceRequestForm) -> HttpResponse:
        if form.is_valid():
            instance = form.save()
            messages.success(self.request, _("Service request raised successfully."))
            notify.send(
                instance.requested_employee_id,
                recipient=horilla_users_with_perms("asset.change_assetassignment"),
                verb=gettext_noop(
                    "Service request for %(asset_id)s raised by %(employee)s"
                ),
                verb_params={
                    "asset_id": str(instance.assignment_id.asset_id),
                    "employee": str(instance.requested_employee_id),
                },
                redirect=reverse("asset-request-allocation-view"),
                icon="build-outline",
            )
            return self.HttpResponse()
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
class AssetAllocationFormView(HorillaFormView):
    """
    Create or change an asset allocation. Creating asks for the permission to
    add an allocation, changing one for the permission to change it.
    """

    model = AssetAssignment
    form_class = AssetAllocationForm
    new_display_title = _("Asset Allocation")

    def dispatch(self, request, *args, **kwargs):
        pk = kwargs.get("pk")
        perm = "asset.change_assetassignment" if pk else "asset.add_assetassignment"
        if pk:
            work_in_company_of(
                request.user, AssetAssignment.objects.filter(id=pk).first()
            )
        else:
            work_where_held(request.user, perm)
        if not request.user.has_perm(perm):
            return handle_no_permission(request)
        if pk and not AssetAssignment.objects.filter(id=pk).exists():
            messages.error(request, _("Asset allocation not found."))
            return HorillaRedirect(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        if self.form.instance.pk:
            self.form_class.verbose_name = _("Asset Allocation")
        return context

    def form_valid(self, form: AssetAllocationForm) -> HttpResponse:
        """
        form valid function
        """
        if form.is_valid():
            message = _("Asset allocated Successfully")
            previous_item_id = form.initial.get("asset_item_id")
            try:
                with transaction.atomic():
                    if not form.instance.pk:
                        decisions.free_unit(
                            form.cleaned_data["asset_id"],
                            form.cleaned_data.get("asset_item_id"),
                        )
                    instance = form.save()
                    if instance.asset_item_id_id:
                        instance.asset_item_id.status = "In use"
                        instance.asset_item_id.save()
            except decisions.Refused as refused:
                messages.error(self.request, refused.message)
                return self.HttpResponse()
            asset = instance.asset_id
            if previous_item_id and previous_item_id != instance.asset_item_id_id:
                previous_item = AssetItem.objects.filter(pk=previous_item_id).first()
                if previous_item:
                    previous_item.status = "Available"
                    previous_item.save()
            active_count = AssetAssignment.objects.filter(
                asset_id=asset, return_date__isnull=True
            ).count()
            if active_count >= asset.quantity:
                asset.asset_status = "In use"
                asset.save()
            request = getattr(_thread_locals, "request", None)
            files = request.FILES.getlist("assign_images")
            attachments = []
            if request.FILES:
                for file in files:
                    attachment = ReturnImages()
                    attachment.image = file
                    attachment.save()
                    attachments.append(attachment)
                form.instance.assign_images.add(*attachments)
            messages.success(self.request, message)
            return self.HttpResponse()
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="asset.add_assetassignment"), name="dispatch"
)
class AssetApproveFormView(HorillaFormView):
    """
    Create Asset Allocation
    """

    model = AssetAssignment
    form_class = AssetAllocationForm
    template_name = "cbv/request_and_allocation/forms/asset_approve_form.html"
    new_display_title = _("Asset Allocation")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        req_id = self.kwargs.get("req_id")
        asset_request = AssetRequest.objects.filter(id=req_id).first()
        if not asset_request:
            messages.error(self.request, _("Asset request not found."))
            return context
        asset_category = asset_request.asset_category_id
        assets = Asset.available_assets().filter(asset_category_id=asset_category)
        self.form.fields["asset_id"].queryset = assets
        self.form.fields["assigned_to_employee_id"].initial = (
            asset_request.requested_employee_id
        )
        self.form.fields["assigned_by_employee_id"].initial = (
            self.request.user.employee_get
        )
        return context

    def form_invalid(self, form: Any) -> HttpResponse:
        if not form.is_valid():
            errors = form.errors.as_data()
            return render(
                self.request, self.template_name, {"form": form, "errors": errors}
            )
        return super().form_invalid(form)

    def form_valid(self, form: AssetAllocationForm) -> HttpResponse:
        """
        form valid function
        """
        req_id = self.kwargs.get("req_id")
        asset_request = AssetRequest.objects.filter(id=req_id).first()
        if not asset_request:
            messages.error(self.request, _("Asset request not found."))
            return self.HttpResponse()
        if form.is_valid():
            data = form.cleaned_data
            try:
                instance = decisions.approve_request(
                    self.request.user,
                    asset_request,
                    data["asset_id"],
                    data.get("asset_item_id"),
                    data.get("assigned_by_employee_id"),
                )
            except decisions.Refused as refused:
                messages.error(self.request, refused.message)
                return self.HttpResponse(targets_to_reload=["#applyFilter"])
            asset_request.refresh_from_db()
            request = getattr(_thread_locals, "request", None)
            files = request.FILES.getlist("assign_images")
            attachments = []
            if request.FILES:
                for file in files:
                    attachment = ReturnImages()
                    attachment.image = file
                    attachment.save()
                    attachments.append(attachment)
                instance.assign_images.add(*attachments)
            messages.success(self.request, _("Asset request approved successfully!."))
            notify.send(
                self.request.user.employee_get,
                recipient=asset_request.requested_employee_id.employee_user_id,
                verb=gettext_noop("Your asset request approved!"),
                redirect=reverse("asset-request-allocation-view")
                + f"?asset_request_date={asset_request.asset_request_date}\
                &asset_request_status={asset_request.asset_request_status}",
                icon="bag-check",
            )
            return self.HttpResponse(targets_to_reload=["#applyFilter"])
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="asset.change_assetassignment"), name="dispatch"
)
class AssetRenewalView(TemplateView):
    """
    Page wrapper for the asset renewal / expiring assignments view.
    """

    template_name = "cbv/request_and_allocation/asset_renewal.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="asset.change_assetassignment"), name="dispatch"
)
class AssetRenewalNav(HorillaNavView):
    """
    Nav bar for the asset renewal page.
    """

    nav_title = _("Asset Renewal")
    search_swap_target = "#listContainer"
    filter_body_template = "cbv/request_and_allocation/asset_renewal_filter.html"
    filter_form_context_name = "form"
    filter_instance = AssetRenewalFilter()

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("asset-renewal-list")


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="asset.change_assetassignment"), name="dispatch"
)
class ExpiringAssignmentList(HorillaListView):
    """
    Lists active assignments whose asset expires within 30 days (or is already expired).
    """

    model = AssetAssignment
    filter_class = AssetRenewalFilter
    action_method = "reassign_action"
    row_attrs = ""

    columns = [
        (
            _("Employee"),
            "assigned_to_employee_id",
            "assigned_to_employee_id__get_avatar",
        ),
        (_("Asset"), "asset_id__asset_name_display"),
        (_("Category"), "asset_id__asset_category_id"),
        (_("Warranty Expiry Date"), "asset_id__expiry_date"),
        (_("Days Left"), "days_left_display"),
    ]

    bulk_update_fields = ["asset_id"]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("asset-renewal-list")

    def get_queryset(self):
        queryset = super().get_queryset()
        today = timezone.now().date()
        threshold = today + timedelta(days=30)
        queryset = queryset.filter(
            return_date__isnull=True,
            asset_id__expiry_date__isnull=False,
            asset_id__expiry_date__lte=threshold,
        ).order_by("asset_id__expiry_date")
        return queryset


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="asset.change_assetassignment"), name="dispatch"
)
class AssetReassignFormView(HorillaFormView):
    """
    Modal form to swap the asset on an existing assignment to a replacement.
    """

    model = AssetAssignment
    form_class = AssetReassignForm
    template_name = "cbv/request_and_allocation/forms/reassign_form.html"
    new_display_title = _("Reassign Asset")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["assignment"] = AssetAssignment.objects.get(pk=self.kwargs["pk"])
        return context

    def form_valid(self, form):
        old_asset = AssetAssignment.objects.get(pk=self.kwargs["pk"]).asset_id
        instance = form.save()
        new_asset = instance.asset_id
        if new_asset != old_asset:
            employee = instance.assigned_to_employee_id
            log_event(
                old_asset,
                "reassigned_out",
                employee=employee,
                assignment=instance,
                description=str(new_asset),
            )
            log_event(
                new_asset,
                "reassigned_in",
                employee=employee,
                assignment=instance,
                description=str(old_asset),
            )

        old_active = AssetAssignment.objects.filter(
            asset_id=old_asset, return_date__isnull=True
        ).count()
        if old_active < old_asset.quantity and not old_asset.is_expired:
            old_asset.asset_status = "Available"
            old_asset.save()

        new_active = AssetAssignment.objects.filter(
            asset_id=new_asset, return_date__isnull=True
        ).count()
        if new_active >= new_asset.quantity:
            new_asset.asset_status = "In use"
            new_asset.save()

        messages.success(self.request, _("Asset reassigned successfully."))
        return self.HttpResponse(targets_to_reload=["#listContainer"])
