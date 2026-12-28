""" "
asset.py

This module is used to"""

import json
import uuid
from datetime import date
from urllib.parse import parse_qs

import pandas as pd
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.files.storage import FileSystemStorage
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import ProtectedError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods

from asset.events import log_event
from asset.filters import (
    AssetAllocationFilter,
    AssetAllocationReGroup,
    AssetCategoryFilter,
    AssetExportFilter,
    AssetFilter,
    AssetHistoryFilter,
    AssetHistoryReGroup,
    AssetRequestFilter,
    AssetRequestReGroup,
    CustomAssetFilter,
)
from asset.forms import (
    AssetAllocationForm,
    AssetBatchForm,
    AssetCategoryForm,
    AssetForm,
    AssetItemFormSet,
    AssetReportForm,
    AssetRequestForm,
    AssetReturnForm,
)
from asset.models import (
    Asset,
    AssetAssignment,
    AssetCategory,
    AssetDocuments,
    AssetGeneralSetting,
    AssetLot,
    AssetRequest,
    AssetServiceRequest,
    AssetServiceRequestNote,
    ReturnImages,
)
from base.auth_backends import resolve_company_id_for_new_record
from base.import_template_data import import_template_frame, write_import_xlsx
from base.methods import (
    closest_numbers,
    eval_validate,
    filtersubordinates,
    get_key_instances,
    get_pagination,
    get_session_company,
    has_export_access,
    paginator_qry,
    sortby,
)
from base.models import Company
from employee.models import Employee, EmployeeWorkInformation
from horilla import settings
from horilla.company_scope import holds_permission_on, may_write_record
from horilla.decorators import (
    any_permission_required,
    hx_request_required,
    login_required,
    owner_can_enter,
    permission_required,
)
from horilla.export_safety import safe_frame
from horilla.group_by import group_by_queryset
from horilla.http.response import HorillaRedirect
from horilla.import_permissions import may_import, refused_record_message
from horilla.methods import handle_no_permission, horilla_users_with_perms
from horilla.write_rules import own_write_rule
from horilla_views.generic.cbv.views import HorillaFormView
from notifications.signals import notify


def asset_del(request, asset):
    """
    Handle the deletion of an asset and provide message to the user.
    """
    try:
        asset.delete()
        messages.success(request, _("Asset deleted successfully"))
    except ProtectedError:
        messages.error(request, _("You cannot delete this asset."))


@login_required
@hx_request_required
@permission_required("asset.add_asset")
def asset_creation(request, asset_category_id):
    """
    View function for creating a new asset object.
    Args:
        request (HttpRequest): A Django HttpRequest object that contains information
        about the current request.
        asset_category_id (int): An integer representing the ID of the asset category for which
        the asset is being created.

    Returns:
        If the request method is 'POST' and the form is valid, the function saves the
        new asset object to the database
        and redirects to the asset creation page with a success message.
        If the form is not valid, the function returns the asset creation page with the
        form containing the invalid data.
        If the request method is not 'POST', the function renders the asset creation
        page with the form initialized with
        the ID of the asset category for which the asset is being created.
    Raises:
        None
    """
    asset_category = AssetCategory.find(asset_category_id)
    if not asset_category:
        messages.error(request, _("Asset category not found"))
        return HttpResponse(status=204, headers={"HX-Refresh": "true"})

    initial_data = {"asset_category_id": asset_category_id}
    # Use request.GET to pre-fill the form with dynamic create batch number data if available
    form = (
        AssetForm(initial={**initial_data, **request.GET.dict()})
        if request.GET.get("csrfmiddlewaretoken")
        else AssetForm(initial=initial_data)
    )
    if request.method == "POST":
        form = AssetForm(request.POST, initial=initial_data)
        if form.is_valid():
            form.save()
            messages.success(request, _("Asset created successfully"))
            return redirect("asset-creation", asset_category_id=asset_category_id)
    context = {"asset_creation_form": form}
    return render(request, "asset/asset_creation.html", context)


@login_required
@hx_request_required
@own_write_rule("the employee who holds the asset, or the asset permission")
def add_asset_report(request, asset_id=None):
    """
    Function for adding asset report to the asset
    """
    asset_report_form = AssetReportForm()
    if asset_id:
        asset = Asset.find(asset_id)
        if not asset:
            return HorillaRedirect(request, message=_("Asset not found"))
        asset_report_form = AssetReportForm(initial={"asset_id": asset})
    # The person who holds the asset reports on it, or somebody who may change
    # assets. Without an asset in the address only the latter.
    if not holds_permission_on(
        request.user, "asset.change_asset", asset if asset_id else None
    ):
        holds = (
            asset_id
            and AssetAssignment.objects.filter(
                asset_id=asset_id,
                return_date__isnull=True,
                assigned_to_employee_id=getattr(request.user, "employee_get", None),
            ).exists()
        )
        if not holds:
            return handle_no_permission(request)

    if request.method == "POST":
        asset_report_form = AssetReportForm(
            request.POST, request.FILES, initial={"asset_id": asset_id}
        )
        if asset_id:
            asset_report_form.fields["asset_id"].queryset = Asset.objects.filter(
                id=asset_id
            )

        if asset_report_form.is_valid():
            asset_report = asset_report_form.save()
            messages.success(request, _("Report added successfully."))

            if asset_report_form.is_valid() and request.FILES:
                for file in request.FILES.getlist("file"):
                    AssetDocuments.objects.create(asset_report=asset_report, file=file)

    return render(
        request,
        "asset/asset_report_form.html",
        {"asset_report_form": asset_report_form, "asset_id": asset_id},
    )


@login_required
@hx_request_required
@permission_required("asset.change_asset")
def asset_update(request, asset_id):
    """
    Updates an asset with the given ID.
    If the request method is GET, it displays the form to update the asset. If the
    request method is POST and the form is valid, it updates the asset and
    redirects to the asset list view for the asset's category.
    Args:
    - request: the HTTP request object
    - id (int): the ID of the asset to be updated
    Returns:
    - If the request method is GET, the rendered 'asset_update.html' template
      with the form to update the asset.
    - If the request method is POST and the form is valid, a redirect to the asset
      list view for the asset's category.
    """

    if request.method == "GET":
        # modal form get
        asset_under = request.GET.get("asset_under")
    elif request.method == "POST":
        # modal form post
        asset_under = request.POST.get("asset_under")

    if not asset_under:
        # if asset there is no asset_under data that means the request is form the category list
        asset_under = "asset_category"
    instance = Asset.find(asset_id)
    if not instance:
        return HorillaRedirect(request, message=_("Asset not found"))
    asset_form = AssetForm(instance=instance)
    previous_data = request.GET.urlencode()

    if request.method == "POST":
        asset_form = AssetForm(request.POST, instance=instance)
        if asset_form.is_valid():
            asset_form.save()
            messages.success(request, _("Asset Updated"))
    context = {
        "instance": instance,
        "asset_form": asset_form,
        "asset_under": asset_under,
        "pg": previous_data,
        "asset_cat_id": instance.asset_category_id.id,
    }
    requests_ids_json = request.GET.get("requests_ids")
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        request_copy = request.GET.copy()
        request_copy.pop("requests_ids", None)
        previous_data = request_copy.urlencode()
        context["requests_ids"] = requests_ids
        context["pd"] = previous_data
    return render(request, "asset/asset_update.html", context=context)


@login_required
@hx_request_required
@permission_required("asset.view_asset")
def asset_information(request, asset_id):
    """
    Display information about a specific Asset object.
    Args:
        request: the HTTP request object
        asset_id (int): the ID of the Asset object to retrieve
    Returns:
        A rendered HTML template displaying the information about the requested Asset object.
    """

    asset = Asset.find(asset_id)
    if not asset:
        return HorillaRedirect(request, message=_("Asset not found"))
    context = {"asset": asset}
    requests_ids_json = request.GET.get("requests_ids")
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, asset_id)
        context["requests_ids"] = requests_ids_json
        context["previous"] = previous_id
        context["next"] = next_id
    return render(request, "asset/asset_information.html", context)


@login_required
@hx_request_required
@permission_required("asset.change_asset")
def asset_item_bulk_edit(request, asset_id):
    """
    Bulk edit the tracking IDs of an asset's individual AssetItems.
    Args:
        request: the HTTP request object
        asset_id (int): the ID of the Asset whose items are being edited
    Returns:
        The rendered bulk edit table. On a valid POST, tracking IDs are
        saved and the table is re-rendered with the updated values.
    """

    asset = Asset.find(asset_id)
    if not asset:
        return HorillaRedirect(request, message=_("Asset not found"))

    queryset = asset.asset_items.all()
    formset = AssetItemFormSet(queryset=queryset)
    if request.method == "POST":
        formset = AssetItemFormSet(request.POST, queryset=queryset)
        if formset.is_valid():
            formset.save()
            messages.success(request, _("Asset items updated"))
            return HttpResponse(
                """<script>$("#reloadMessagesButton").click();
                document.getElementById("relatedObjectModal")
                    .classList.remove("oh-modal--show");</script>"""
            )

    context = {"asset": asset, "formset": formset}
    return render(request, "asset/asset_item_bulk_edit.html", context)


@login_required
@any_permission_required(
    perms=["asset.add_assetassignment", "asset.change_assetassignment"]
)
@hx_request_required
def get_asset_items_hx(request):
    """
    Returns the "Asset Item" field of the asset allocation form, populated
    with the available AssetItems of the selected asset - only shown when
    there's more than one available item to choose between.
    """
    asset_id = request.GET.get("asset_id")
    asset_item_id = request.GET.get("asset_item_id")
    form = AssetAllocationForm()
    show_field = False
    asset = Asset.objects.filter(id=asset_id).first() if asset_id else None
    if asset:
        available_items = asset.asset_items.filter(status="Available")
        form.fields["asset_item_id"].queryset = available_items
        show_field = available_items.count() > 1
        if asset_item_id:
            form.fields["asset_item_id"].initial = asset_item_id

    html = render_to_string(
        "cbv/request_and_allocation/forms/asset_item_field.html",
        {"form": form, "show_field": show_field},
    )
    return HttpResponse(html)


@login_required
@permission_required(perm="asset.delete_asset")
def asset_delete(request, asset_id):
    """Delete the asset with the given id.
    If the asset is currently in use, display an info message and
    redirect to the asset list.
    Otherwise, delete the asset and display a success message.
    Args:
        request: HttpRequest object representing the current request.
        asset_id: int representing the id of the asset to be deleted.
    Returns:
        If the asset is currently in use or the asset list filter is
        applied, render the asset list template
        with the corresponding context.
        Otherwise, redirect to the asset list view for the asset
        category of the deleted asset.
    """
    if request.method != "POST":
        return render(request, "405.html", status=405)

    request_copy = request.GET.copy()
    request_copy.pop("requests_ids", None)
    previous_data = request_copy.urlencode()
    try:
        asset = Asset.objects.get(id=asset_id)
    except Asset.DoesNotExist:
        messages.error(request, _("Asset not found"))
        return HorillaFormView.HttpResponse()
    asset_cat_id = asset.asset_category_id.id
    is_hx_request = bool(request.headers.get("HX-Request"))
    asset_list_filter = request.GET.get("asset_list")
    asset_allocation = AssetAssignment.objects.filter(asset_id=asset).first()
    active_assignments = AssetAssignment.objects.filter(
        asset_id=asset, return_date__isnull=True
    ).exists()
    if asset_list_filter:
        # if the asset deleted is from the filtered list of asset
        asset_under = "asset_filter"
        assets = Asset.objects.all()
        previous_data = request.GET.urlencode()
        asset_filtered = AssetFilter(request.GET, queryset=assets)
        filtered_assets = asset_filtered.qs
        paginator = Paginator(filtered_assets, get_pagination())
        page_number = request.GET.get("page")
        page_obj = paginator.get_page(page_number)
        context = {
            "assets": page_obj,
            "pg": previous_data,
            "asset_category_id": asset.asset_category_id.id,
            "asset_under": asset_under,
        }
        if active_assignments:
            messages.info(request, _("Asset is in use"))
        elif asset_allocation:
            messages.error(request, _("Asset is used in allocation!."))
        else:
            asset_del(request, asset)
        return HorillaFormView.HttpResponse()

    instances_ids = request.GET.get("requests_ids", "[]")
    instances_list = eval_validate(instances_ids)

    # For category-row HTMX deletes, refresh the same accordion container instead of
    # redirecting to detail pages. This keeps the table in sync immediately.
    if is_hx_request and request.META.get("HTTP_HX_TARGET") != "genericModalBody":
        if active_assignments:
            messages.info(request, _("Asset is in use"))
            return asset_list(request, asset_cat_id)
        if asset_allocation:
            messages.error(request, _("Asset is used in allocation!."))
            return asset_list(request, asset_cat_id)
        asset_del(request, asset)
        return asset_list(request, asset_cat_id)
    if active_assignments:
        messages.info(request, _("Asset is in use"))
        return redirect(
            f"/asset/asset-information/{asset.id}/?{previous_data}&requests_ids={instances_list}&asset_info=true"
        )
    elif asset_allocation:
        messages.error(request, _("Asset is used in allocation!."))
        return redirect(
            f"/asset/asset-information/{asset.id}/?{previous_data}&requests_ids={instances_list}&asset_info=true"
        )
    else:
        asset_del(request, asset)

        if request.GET.get("instance_ids"):
            instances_ids = request.GET.get("instance_ids")
            instances_list = json.loads(instances_ids)
            if asset_id in instances_list:
                instances_list.remove(asset_id)
            if not instances_list:
                return HorillaFormView.HttpResponse()
            previous_instance, next_instance = closest_numbers(
                json.loads(instances_ids), asset_id
            )
            return redirect(
                f"/asset/asset-information/{next_instance}/?{previous_data}&instance_ids={instances_list}&asset_info=true"
            )

        if len(eval_validate(instances_ids)) <= 1:
            return HorillaFormView.HttpResponse()

        if Asset.find(asset.id):
            return redirect(
                f"/asset/asset-information/{asset.id}/?{previous_data}&requests_ids={instances_list}&asset_info=true"
            )
        else:
            instances_ids = request.GET.get("requests_ids")
            instances_list = json.loads(instances_ids)
            if asset_id in instances_list:
                instances_list.remove(asset_id)
    previous_instance, next_instance = closest_numbers(
        json.loads(instances_ids), asset_id
    )
    return redirect(
        f"/asset/asset-information/{next_instance}/?{previous_data}&requests_ids={instances_list}&asset_info=true"
    )


@login_required
@hx_request_required
def asset_list(request, cat_id):
    """
    View function is used as asset list inside a category and also in
    filter asset list
    Args:
        request (HttpRequest): A Django HttpRequest object that contains
        information about the  current request.
        cat_id (int): An integer representing the id of the asset category
        to list assets for.
    Returns:
        A rendered HTML template that displays a paginated list of assets in the given
        asset  category.
    Raises:
        None
    """
    context = {}
    asset_under = ""
    asset_filtered = AssetFilter(request.GET)
    asset_list = asset_filtered.qs.filter(asset_category_id=cat_id)

    paginator = Paginator(asset_list, get_pagination())
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    requests_ids = json.dumps([instance.id for instance in page_obj.object_list])
    previous_data = request.GET.urlencode()
    data_dict = parse_qs(previous_data)
    get_key_instances(Asset, data_dict)
    context = {
        "assets": page_obj,
        "pg": previous_data,
        "asset_category_id": cat_id,
        "asset_under": asset_under,
        "asset_count": len(asset_list) or None,
        "filter_dict": data_dict,
        "requests_ids": requests_ids,
    }
    return render(request, "asset/asset_list.html", context)


@login_required
@hx_request_required
@permission_required(perm="asset.add_assetcategory")
def asset_category_creation(request):
    """
    Allow a user to create a new AssetCategory object using a form.
    Args:
        request: the HTTP request object
    Returns:
        A rendered HTML template displaying the AssetCategory creation form.
    """
    form = AssetCategoryForm()

    if request.method == "POST":
        form = AssetCategoryForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, _("Asset category created successfully"))
            form = AssetCategoryForm()
            if AssetCategory.objects.filter().count() == 1:
                if AssetCategory.objects.count() == 1:
                    return HttpResponse(status=204, headers={"HX-Refresh": "true"})
    context = {"form": form}
    return render(request, "category/asset_category_form.html", context)


@login_required
@hx_request_required
@permission_required(perm="asset.change_assetcategory")
def asset_category_update(request, cat_id):
    """
    This view is used to update an existing asset category.
    Args:
        request: HttpRequest object.
        id: int value representing the id of the asset category to update.
    Returns:
        Rendered HTML template.
    """

    previous_data = request.GET.urlencode()
    asset_category = AssetCategory.find(cat_id)
    if not asset_category:
        messages.error(request, _("Asset category not found"))
        return HttpResponse(status=204, headers={"HX-Refresh": "true"})

    form = AssetCategoryForm(instance=asset_category)
    context = {"form": form, "pg": previous_data}
    if request.method == "POST":
        form = AssetCategoryForm(request.POST, instance=asset_category)
        if form.is_valid():
            form.save()
            messages.success(request, _("Asset category updated successfully"))
        else:
            context["form"] = form

    return render(request, "category/asset_category_form.html", context)


@login_required
@require_http_methods(["POST"])
@permission_required(perm="asset.delete_assetcategory")
def delete_asset_category(request, cat_id):
    """
    This method is used to delete asset category
    """
    previous_data = request.GET.urlencode()

    asset_category = AssetCategory.find(cat_id)
    if not asset_category:
        messages.error(request, _("Asset category not found"))
        return redirect(f"/asset/asset-category-view-search-filter?{previous_data}")

    try:
        asset_category.delete()
        messages.success(request, _("Asset category deleted."))
    except Exception:
        messages.error(request, _("Assets are located within this category."))

    if not AssetCategory.objects.exists():
        return HttpResponse(status=204, headers={"HX-Refresh": "true"})

    if request.headers.get("HX-Request"):
        context = filter_pagination_asset_category(request)
        return render(request, "category/asset_category.html", context)

    return redirect(f"/asset/asset-category-view-search-filter?{previous_data}")


def filter_pagination_asset_category(request):
    """
    This view is used for pagination and filtering asset categories
    """
    search = request.GET.get("search", "")

    previous_data = request.GET.urlencode()

    asset_category_queryset = AssetCategory.objects.all()

    if request.GET:
        asset_category_filtered = AssetCategoryFilter(
            request.GET, queryset=asset_category_queryset
        )
        asset_category_queryset = (
            asset_category_filtered.qs
        )  # Filter the queryset based on the GET params
        asset_category_filtered_form = asset_category_filtered.form  # Show filter form
    else:
        asset_category_filtered_form = None

    # Pagination
    asset_category_paginator = Paginator(
        asset_category_queryset.order_by("id"), get_pagination()
    )
    page_number = request.GET.get("page")
    asset_categories = asset_category_paginator.get_page(page_number)

    # Badge count should reflect active search/filters, not the unfiltered total.
    filter_data = request.GET.copy()
    for key in ("page", "category", "type", "asset_list", "dashboard"):
        filter_data.pop(key, None)
    for category in asset_categories:
        category.filtered_asset_count = AssetFilter(
            filter_data,
            queryset=Asset.objects.filter(asset_category_id=category.pk),
        ).qs.count()

    data_dict = parse_qs(previous_data)
    get_key_instances(Asset, data_dict)  # 882

    asset_creation_form = AssetForm()
    if data_dict.get("type"):
        del data_dict["type"]
    asset_category_form = AssetCategoryForm()
    asset_filter_form = AssetFilter()
    return {
        "asset_creation_form": asset_creation_form,
        "asset_category_form": asset_category_form,
        "asset_categories": asset_categories,
        "asset_category_filter_form": asset_category_filtered_form,
        "asset_filter_form": asset_filter_form.form,
        "pg": previous_data,
        "filter_dict": data_dict,
        "dashboard": request.GET.get("dashboard"),
        "model": AssetCategory,
    }


@login_required
@permission_required(perm="asset.view_assetcategory")
def asset_category_view(request):
    """
    View function for rendering the Asset Category page shell.

    The grouped-by-category asset list itself is rendered through the
    standard HorillaViews nav/list pair (asset.cbv.asset_category
    AssetCategoryNav / AssetCategoryListView), loaded via HTMX from the
    page shell template.
    Args:
        request (HttpRequest): A Django HttpRequest object that contains information
        about the current request.
    Returns:
        A rendered HTML template that displays the Asset Category page.
    Raises:
        None
    """

    # Always the list page, even with no categories yet: an asset's category is
    # chosen (or created) in the asset form now, so the page has to be there to
    # start from.
    return render(
        request,
        "category/asset_category_view.html",
        {"dashboard": request.GET.get("dashboard")},
    )


@login_required
@hx_request_required
@permission_required(perm="asset.view_assetcategory")
def asset_category_view_search_filter(request):
    """
    View function for rendering a paginated list of asset categories with search and filter options.
    Args:
        request (HttpRequest): A Django HttpRequest object that contains information
        about the current request.
    Returns:
        A rendered HTML template that displays a paginated list of asset
        categories  with search and filter options.
    Raises:
        None
    """
    context = filter_pagination_asset_category(request)
    return render(request, "category/asset_category.html", context)


def request_creation_hx_returns(referer, user):
    """
    Determines the hx_url and hx_target based on the referer path
    for asset request creation
    """
    referer = "/" + "/".join(referer.split("/")[3:])
    # Map referer paths to corresponding URLs and targets
    hx_map = {
        "/": ("asset-dashboard-requests", "dashboardAssetRequests"),
        "/asset/dashboard/": ("asset-dashboard-requests", "dashboardAssetRequests"),
        "/asset/asset-request-allocation-view/": (
            "asset-request-allocation-view-search-filter",
            "asset_request_allocation_list",
        ),
        "/employee/employee-profile/": (
            "profile-asset-tab",
            "asset_target",
        ),
    }

    hx_url, hx_target = hx_map.get(
        referer, (None, None)
    )  # Default to None if not in map

    if hx_url == "profile-asset-tab":
        hx_url = reverse(hx_url, kwargs={"emp_id": user.employee_get.id})
    else:
        hx_url = reverse(hx_url) if hx_url else None

    return hx_url, hx_target


@login_required
@hx_request_required
@own_write_rule("own asset request")
def asset_request_creation(request):
    """
    Creates a new AssetRequest object and saves it to the database.
    Renders the asset_request_creation.html template if the request method is GET.
    If the request method is POST and the form data is valid, the new
    AssetRequest is saved to the database and
    the user is redirected to the asset_request_view_search_filter view.
    If the form data is invalid, or if the request method is POST but the
    form data is not present, the user is
    presented with the asset_request_creation.html template with error
    messages displayed.
    """
    # intitial  = {'requested_employee_id':request.user.employee_get}

    referer = request.META.get("HTTP_REFERER", "/")
    hx_url, hx_target = request_creation_hx_returns(referer, request.user)
    form = AssetRequestForm(user=request.user)
    context = {"asset_request_form": form, "hx_url": hx_url, "hx_target": hx_target}
    if request.method == "POST":
        form = AssetRequestForm(request.POST, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, _("Asset request created!"))
        context["asset_request_form"] = form

    return render(request, "request_allocation/asset_request_creation.html", context)


@login_required
@hx_request_required
@permission_required(perm="asset.add_assetassignment")
def asset_request_approve(request, req_id):
    """
    Approves an asset request with the given ID and updates the corresponding asset record
    to mark it as allocated.
    """
    asset_request = AssetRequest.find(req_id)
    homepage_url = request.build_absolute_uri("/")
    error_response = (
        f"<script>" f'window.location.href = "{homepage_url}";' f"</script>"
    )
    if not asset_request:
        messages.error(request, _("Asset request does not exist."))
        return HttpResponse(error_response)

    assets = Asset.available_assets().filter(
        asset_category_id=asset_request.asset_category_id
    )
    if request.method == "POST":
        post_data = request.POST.copy()
        post_data["assigned_to_employee_id"] = asset_request.requested_employee_id
        post_data["assigned_by_employee_id"] = request.user.employee_get

        form = AssetAllocationForm(post_data, request.FILES)
        if form.is_valid():
            try:
                asset = form.cleaned_data["asset_id"]
                allocation = form.save(commit=False)
                allocation.assigned_by_employee_id = request.user.employee_get
                allocation.save()
                active_count = AssetAssignment.objects.filter(
                    asset_id=asset, return_date__isnull=True
                ).count()
                if active_count >= asset.quantity:
                    asset.asset_status = "In use"
                    asset.save()

                asset_request.asset_request_status = "Approved"
                asset_request.save()

                notify.send(
                    request.user.employee_get,
                    recipient=allocation.assigned_to_employee_id.employee_user_id,
                    verb=gettext_noop("Your asset request has been approved!"),
                    redirect=reverse("asset-request-allocation-view")
                    + f"?asset_request_date={asset_request.asset_request_date}&"
                    f"asset_request_status={asset_request.asset_request_status}",
                    icon="bag-check",
                )

                messages.success(request, _("Asset request approved successfully!"))
                return HorillaRedirect(request)
            except Exception as e:
                messages.error(request, _("An error occurred: ") + str(e))
                return HttpResponse(error_response)
    else:
        form = AssetAllocationForm()
        form.fields["asset_id"].queryset = assets

    context = {"asset_allocation_form": form, "id": req_id}
    return render(request, "request_allocation/asset_approve.html", context)


def reject_request_return(request, asset_request, req_id):
    """
    Rejects an asset's pending return request and refreshes whichever
    page container the rejection was triggered from.
    """
    if not request.META.get("HTTP_HX_REQUEST"):
        return HorillaRedirect(request)

    # Request & Allocation page uses tab/list container; refresh that container only.
    referrer = request.META.get("HTTP_REFERER", "")
    if "/asset/asset-request-allocation-view/" in referrer:
        return redirect(
            f"{reverse('tab-asset-request-allocation')}?{request.GET.urlencode()}"
        )

    hx_target = request.META.get("HTTP_HX_TARGET")
    if hx_target == "objectDetailsModalW25Target":
        try:
            requests_ids = json.loads(request.GET.get("requests_ids", "[]"))
        except json.JSONDecodeError:
            requests_ids = []
        return redirect(
            reverse(
                "asset-request-individual-view", kwargs={"asset_request_id": req_id}
            )
            + f"?requests_ids={requests_ids}"
        )

    referrer = request.META.get("HTTP_REFERER", "")
    referrer = "/" + "/".join(referrer.split("/")[3:])
    if referrer.startswith("/employee/employee-view/"):
        return redirect(
            f"/asset/asset-request-tab/{asset_request.requested_employee_id.id}"
        )

    if referrer.endswith("/asset/dashboard/") or referrer == "/":
        return redirect(reverse("asset-dashboard-requests"))

    return redirect(
        f"{reverse('asset-request-allocation-view-search-filter')}?{request.GET.urlencode()}"
    )


@login_required
@require_http_methods(["POST"])
@permission_required(perm="asset.add_assetassignment")
def asset_request_reject(request, req_id):
    """
    View function to reject an asset request.
    Parameters:
    request (HttpRequest): the request object sent by the client
    req_id (int): the id of the AssetRequest object to reject

    Returns:
    HttpResponse: a redirect to the asset request list view with a success
        message if the asset request is rejected successfully, or a redirect to the
        asset request detail view with an error message if the asset request is not
        found or already rejected
    """
    try:
        asset_request = AssetRequest.objects.get(id=req_id)
    except AssetRequest.DoesNotExist:
        messages.error(request, _("Asset request not found."))
        return HorillaRedirect(request)

    asset_request.asset_request_status = "Rejected"
    asset_request.save()
    messages.info(request, _("Asset request has been rejected."))
    notify.send(
        request.user.employee_get,
        recipient=asset_request.requested_employee_id.employee_user_id,
        verb=gettext_noop("Your asset request rejected!"),
        redirect=reverse("asset-request-allocation-view")
        + f"?asset_request_date={asset_request.asset_request_date}\
        &asset_request_status={asset_request.asset_request_status}",
        icon="bag-check",
    )
    return reject_request_return(request, asset_request, req_id)


@login_required
@permission_required(perm="asset.add_assetassignment")
def asset_allocate_creation(request):
    """
    View function to create asset allocation.
    Returns:
    - to allocated view.
    """

    form = AssetAllocationForm(
        initial={"assigned_by_employee_id": request.user.employee_get}
    )
    context = {"asset_allocation_form": form}
    if request.method == "POST":
        form = AssetAllocationForm(request.POST)
        if form.is_valid():
            instance = form.save()
            asset = instance.asset_id
            active_count = AssetAssignment.objects.filter(
                asset_id=asset, return_date__isnull=True
            ).count()
            if active_count >= asset.quantity:
                asset.asset_status = "In use"
                asset.save()
            files = request.FILES.getlist("assign_images")
            attachments = []
            if request.FILES:
                for file in files:
                    attachment = ReturnImages()
                    attachment.image = file
                    attachment.save()
                    attachments.append(attachment)
                instance.assign_images.add(*attachments)
            form = AssetAllocationForm(
                initial={"assigned_by_employee_id": request.user.employee_get}
            )
            messages.success(request, _("Asset allocated successfully!."))
        context["asset_allocation_form"] = form
    return render(request, "request_allocation/asset_allocation_creation.html", context)


@login_required
@require_http_methods(["POST"])
@owner_can_enter(
    "asset.change_assetassignment",
    AssetAssignment,
    employee_field="assigned_to_employee_id",
)
def asset_allocate_return_request(request, asset_id):
    """
    Handle the initiation of a return request for an allocated asset.
    """
    previous_data = request.GET.urlencode()
    try:
        asset_assign = AssetAssignment.objects.get(id=asset_id)
    except AssetAssignment.DoesNotExist:
        messages.error(request, _("Asset assignment not found."))
        return HorillaRedirect(request)

    asset_assign.return_request = True
    asset_assign.save()
    message = _("Return request for {} initiated.").format(asset_assign.asset_id)
    messages.success(request, message)
    permed_users = horilla_users_with_perms("asset.change_assetassignment")
    notify.send(
        request.user.employee_get,
        recipient=permed_users,
        verb=gettext_noop(
            "Return request for %(asset_id)s initiated from %(assigned_to_employee_id)s"
        ),
        verb_params={
            "asset_id": str(asset_assign.asset_id),
            "assigned_to_employee_id": str(asset_assign.assigned_to_employee_id),
        },
        redirect=reverse("asset-request-allocation-view")
        + f"?assigned_to_employee_id={asset_assign.assigned_to_employee_id}&\
        asset_id={asset_assign.asset_id}&assigned_date={asset_assign.assigned_date}",
        icon="bag-check",
    )
    if request.META.get("HTTP_HX_REQUEST") == "true":
        url = reverse("asset-request-allocation-view-search-filter")
        return redirect(f"{url}?{previous_data}")

    return HorillaRedirect(request)


@login_required
@hx_request_required
@permission_required(perm="asset.change_assetassignment")
def asset_allocate_return(request, assignment_id):
    """
    View function to return asset.
    Args:
    - assignment_id: integer value representing the ID of the AssetAssignment
      being returned
    Returns:
    - message of the return
    """

    asset_return_form = AssetReturnForm()
    asset_allocation = AssetAssignment.objects.filter(id=assignment_id).first()
    if not asset_allocation:
        messages.error(request, _("Asset assignment not found."))
        return HorillaRedirect(request)
    if request.method == "POST":
        asset_return_form = AssetReturnForm(request.POST, request.FILES)

        if asset_return_form.is_valid():
            asset = asset_allocation.asset_id
            asset_return_status = asset_return_form.cleaned_data["return_status"]
            asset_return_date = asset_return_form.cleaned_data["return_date"]
            asset_return_condition = asset_return_form.cleaned_data["return_condition"]
            log_event(
                asset,
                "returned_by",
                employee=asset_allocation.assigned_to_employee_id,
                assignment=asset_allocation,
            )
            AssetServiceRequest.objects.filter(
                assignment_id=asset_allocation, status__in=["Requested", "In Progress"]
            ).update(status="Returned")
            files = request.FILES.getlist("return_images")
            attachments = []
            context = {
                "asset_return_form": asset_return_form,
                "assignment_id": assignment_id,
            }
            if asset_return_status == "Healthy":
                asset_allocation.return_date = asset_return_date
                asset_allocation.return_status = asset_return_status
                asset_allocation.return_condition = asset_return_condition
                asset_allocation.return_request = False
                asset_allocation.save()
                if asset_allocation.asset_item_id_id:
                    asset_item = asset_allocation.asset_item_id
                    asset_item.status = "Available"
                    asset_item.save()
                if request.FILES:
                    for file in files:
                        attachment = ReturnImages()
                        attachment.image = file
                        attachment.save()
                        attachments.append(attachment)
                    asset_allocation.return_images.add(*attachments)
                active_count = AssetAssignment.objects.filter(
                    asset_id=asset, return_date__isnull=True
                ).count()
                if active_count < asset.quantity:
                    asset.asset_status = "Available"
                else:
                    asset.asset_status = "In use"
                asset.save()
                messages.success(request, _("Asset Returned Successfully..."))
                return HorillaRedirect(request)
            asset_allocation.return_date = asset_return_date
            asset_allocation.return_status = asset_return_status
            asset_allocation.return_condition = asset_return_condition
            asset_allocation.save()
            if asset_return_status == "Lost" and asset_allocation.asset_item_id_id:
                # A lost unit is gone for good, so it must not stay "In use"
                asset_item = asset_allocation.asset_item_id
                asset_item.status = "Lost"
                asset_item.save()
            if request.FILES:
                for file in files:
                    attachment = ReturnImages()
                    attachment.image = file
                    attachment.save()
                    attachments.append(attachment)
                asset_allocation.return_images.add(*attachments)
            if asset.quantity > 1:
                # Damaged unit removed from pool; reduce serviceable quantity
                asset.quantity = asset.quantity - 1
                active_count = AssetAssignment.objects.filter(
                    asset_id=asset, return_date__isnull=True
                ).count()
                if asset.quantity == 0:
                    asset.asset_status = "Not-Available"
                elif active_count < asset.quantity:
                    asset.asset_status = "Available"
                else:
                    asset.asset_status = "In use"
            else:
                asset.asset_status = "Not-Available"
            asset.save()
            messages.info(request, _("Asset Return Successful!."))
            return HorillaRedirect(request)
    context = {
        "asset_return_form": asset_return_form,
        "assignment_id": assignment_id,
        "asset_id": asset_allocation.asset_id_id,
    }
    context["asset_alocation"] = asset_allocation
    return render(request, "asset/asset_return_form.html", context)


def filter_pagination_asset_request_allocation(request):
    """
    Filter and paginate asset request and allocation data based on search criteria and sort options.

    This function handles the retrieval, filtering, and pagination of asset request and allocation
    data.It processes GET parameters to search, sort, and filter asset requests and allocations,
    and returns a context dictionary with the filtered data and associated forms for rendering in
    a template.
    """
    asset_request_allocation_search = request.GET.get("search")
    request_field = request.GET.get("request_field")
    allocation_field = request.GET.get("allocation_field")
    if asset_request_allocation_search is None:
        asset_request_allocation_search = ""
    employee = request.user.employee_get
    asset_assignment = filtersubordinates(
        request,
        AssetAssignment.objects.all(),
        "asset.view_assetassignment",
        field="assigned_to_employee_id",
    )
    asset_request = filtersubordinates(
        request=request,
        perm="asset.view_assetrequest",
        queryset=AssetRequest.objects.all(),
        field="requested_employee_id",
    ) | AssetRequest.objects.filter(requested_employee_id=request.user.employee_get)
    asset_request = asset_request.distinct()
    if request.GET.get("assign_sortby"):
        asset_assignment = sortby(request, asset_assignment, "assign_sortby")
    if request.GET.get("request_sortby"):
        asset_request = sortby(request, asset_request, "request_sortby")

    assets = (
        asset_assignment.filter(assigned_to_employee_id=employee)
        .exclude(return_status__isnull=False)
        .filter(asset_id__asset_name__icontains=asset_request_allocation_search)
    )

    previous_data = request.GET.urlencode()
    assets_filtered = CustomAssetFilter(request.GET, queryset=assets)
    asset_request_filtered = AssetRequestFilter(request.GET, queryset=asset_request).qs
    asset_request_count = asset_request_filtered.count()
    if request_field != "" and request_field is not None:
        asset_request_filtered = group_by_queryset(
            asset_request_filtered, request_field, request.GET.get("page"), "page"
        )
        list_values = [entry["list"] for entry in asset_request_filtered]
        id_list = []
        for value in list_values:
            for instance in value.object_list:
                id_list.append(instance.id)

        requests_ids = json.dumps(list(id_list))

    else:
        asset_request_filtered = paginator_qry(
            asset_request_filtered, request.GET.get("page")
        )
        requests_ids = json.dumps(
            [instance.id for instance in asset_request_filtered.object_list]
        )

    asset_allocation_filtered = AssetAllocationFilter(
        request.GET, queryset=asset_assignment
    ).qs
    asset_allocation_count = asset_allocation_filtered.count()

    if allocation_field != "" and allocation_field is not None:
        asset_allocation_filtered = group_by_queryset(
            asset_allocation_filtered, allocation_field, request.GET.get("page"), "page"
        )
        list_values = [entry["list"] for entry in asset_allocation_filtered]
        id_list = []
        for value in list_values:
            for instance in value.object_list:
                id_list.append(instance.id)

        allocations_ids = json.dumps(list(id_list))

    else:
        asset_allocation_filtered = paginator_qry(
            asset_allocation_filtered, request.GET.get("page")
        )
        allocations_ids = json.dumps(
            [instance.id for instance in asset_allocation_filtered.object_list]
        )

    assets_ids = paginator_qry(assets, request.GET.get("page"))
    assets_id = json.dumps([instance.id for instance in assets_ids.object_list])
    asset_paginator = Paginator(assets_filtered.qs, get_pagination())
    page_number = request.GET.get("page")
    assets = asset_paginator.get_page(page_number)
    data_dict = parse_qs(previous_data)
    get_key_instances(AssetRequest, data_dict)
    get_key_instances(AssetAssignment, data_dict)
    get_key_instances(Asset, data_dict)
    return {
        "assets": assets,
        "asset_requests": asset_request_filtered,
        "asset_allocations": asset_allocation_filtered,
        "assets_count": assets_filtered.qs.count(),
        "asset_requests_count": asset_request_count,
        "asset_allocations_count": asset_allocation_count,
        "assets_filter_form": assets_filtered.form,
        "asset_request_filter_form": AssetRequestFilter().form,
        "asset_allocation_filter_form": AssetAllocationFilter().form,
        "pg": previous_data,
        "filter_dict": data_dict,
        "gp_request_fields": AssetRequestReGroup.fields,
        "gp_Allocation_fields": AssetAllocationReGroup.fields,
        "request_field": request_field,
        "allocation_field": allocation_field,
        "requests_ids": requests_ids,
        "allocations_ids": allocations_ids,
        "asset_ids": assets_id,
    }


@login_required
def asset_request_allocation_view(request):
    """
    This view is used to display a paginated list of asset allocation requests.
    Args:
        request (HttpRequest): The HTTP request object.
    Returns:
        HttpResponse: The HTTP response object with the rendered HTML template.
    """
    context = filter_pagination_asset_request_allocation(request)
    template = "request_allocation/asset_request_allocation_view.html"

    if (
        request.GET.get("request_field") != ""
        and request.GET.get("request_field") is not None
        or request.GET.get("allocation_field") != ""
        and request.GET.get("allocation_field") is not None
    ):
        template = "request_allocation/group_by.html"

    return render(request, template, context)


@login_required
def asset_request_alloaction_view_search_filter(request):
    """
    This view handles the search and filter functionality for the asset request allocation list.
    Args:
        request: HTTP request object.
    Returns:
        Rendered HTTP response with the filtered and paginated asset request allocation list.
    """
    # This endpoint returns only the list/filter fragment; direct browser opens
    # (address bar navigation/reload) should land on the full request &
    # allocation page that loads this fragment via HTMX, instead of showing
    # the raw, unstyled fragment. Sec-Fetch-Mode is set by the browser itself
    # for a real top-level navigation and can't be spoofed by an htmx fetch()
    # call, unlike the HX-Request header alone.
    if request.headers.get("Sec-Fetch-Mode") == "navigate":
        redirect_url = reverse("asset-request-allocation-view")
        query_string = request.GET.urlencode()
        if query_string:
            redirect_url = f"{redirect_url}?{query_string}"
        return redirect(redirect_url)
    context = filter_pagination_asset_request_allocation(request)
    template = "request_allocation/asset_request_allocation_list.html"
    if (
        request.GET.get("request_field") != ""
        and request.GET.get("request_field") is not None
        or request.GET.get("allocation_field") != ""
        and request.GET.get("allocation_field") is not None
    ):
        template = "request_allocation/group_by.html"

    return render(request, template, context)


@login_required
@hx_request_required
@owner_can_enter(
    "asset.view_assetassignment",
    AssetAssignment,
    employee_field="assigned_to_employee_id",
)
def own_asset_individual_view(request, asset_id):
    """
    This function is responsible for view the individual own asset

    Args:
        request : HTTP request object
        id (int): Id of the asset assignment
    """
    asset_assignment = AssetAssignment.find(asset_id)
    if not asset_assignment:
        return HorillaRedirect(request, message=_("Asset assignment not found"))
    asset = asset_assignment.asset_id
    context = {
        "asset": asset,
        "asset_assignment": asset_assignment,
    }
    requests_ids_json = request.GET.get("assets_ids")
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, asset_id)
        context["assets_ids"] = requests_ids_json
        context["previous"] = previous_id
        context["next"] = next_id
    return render(request, "request_allocation/individual_own.html", context)


@login_required
@hx_request_required
@owner_can_enter(
    "asset.view_assetrequest", AssetRequest, employee_field="requested_employee_id"
)
def asset_request_individual_view(request, asset_request_id):
    """
    Display the details of an individual asset request.

    This view retrieves the asset request with the given ID and renders it in the
    'individual_request.html' template. If a JSON-encoded list of request IDs is
    provided in the GET parameters, the view also determines the previous and next
    request IDs for easy navigation.

    Args:
        request (HttpRequest): The HTTP request object containing metadata about the request.
        id (int): The ID of the asset request to be viewed.

    Returns:
        HttpResponse: The rendered 'individual_request.html' template with the context data.
    """
    dashboard = not request.META.get("HTTP_HX_CURRENT_URL", "").endswith(
        "asset-request-allocation-view/"
    )
    asset_request = AssetRequest.objects.filter(id=asset_request_id).first()
    if not asset_request:
        return HttpResponse()
    context = {
        "asset_request": asset_request,
        "dashboard": dashboard,
    }
    requests_ids_json = request.GET.get("requests_ids")
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, asset_request_id)
        context["requests_ids"] = requests_ids_json
        context["previous"] = previous_id
        context["next"] = next_id
    return render(request, "request_allocation/individual_request.html", context)


@login_required
@hx_request_required
@owner_can_enter(
    "asset.view_assetassignment",
    AssetAssignment,
    employee_field="assigned_to_employee_id",
)
def asset_allocation_individual_view(request, asset_allocation_id):
    """
    Display the details of an individual asset allocation.

    This view retrieves the asset allocation with the given ID and renders it in the
    'individual_allocation.html' template. If a JSON-encoded list of allocation IDs is
    provided in the GET parameters, the view also determines the previous and next
    allocation IDs for easy navigation.

    Args:
        request (HttpRequest): The HTTP request object containing metadata about the request.
        id (int): The ID of the asset allocation to be viewed.

    Returns:
        HttpResponse: The rendered 'individual_allocation.html' template with the context data.
    """
    asset_allocation = AssetAssignment.objects.filter(id=asset_allocation_id).first()
    if not asset_allocation:
        return HttpResponse()
    context = {"asset_allocation": asset_allocation}
    allocation_ids_json = request.GET.get("allocations_ids")
    if allocation_ids_json:
        allocation_ids = json.loads(allocation_ids_json)
        previous_id, next_id = closest_numbers(allocation_ids, asset_allocation_id)
        context["allocations_ids"] = allocation_ids_json
        context["previous"] = previous_id
        context["next"] = next_id
    return render(request, "request_allocation/individual_allocation.html", context)


def convert_nan(val):
    """
    Convert NaN values to None.
    """
    if pd.isna(val):
        return None
    return val


fs = FileSystemStorage(location="csv_tmp/")


ASSET_IMPORT_COLUMNS = [
    "Asset name",
    "Description",
    "Serial No.",
    "Purchase date",
    "Purchase cost",
    "Category",
    "Batch number",
    "Status",
]


def spreadsheetml_asset_import(dataframe, user):
    """
    Import assets row by row; returns (created_count, error_rows) where each
    error row is the original row data plus an "Error" column.
    """
    created_count = 0
    error_rows = []
    for _index, row in dataframe.iterrows():
        try:
            with transaction.atomic():
                _import_asset_row(row, user)
            created_count += 1
        except Exception as exception:
            error_row = {
                column: convert_nan(row.get(column)) for column in ASSET_IMPORT_COLUMNS
            }
            error_row["Error"] = _friendly_import_error(exception)
            error_rows.append(error_row)
    return created_count, error_rows


def _friendly_import_error(exception):
    """Turn raw database errors into messages users can act on."""
    message = str(exception)
    if "UNIQUE constraint failed" in message or "duplicate key" in message:
        if "asset_tracking_id" in message:
            return _("Serial No. already exists. Each asset needs a unique Serial No.")
        return _("This record already exists.")
    if "NOT NULL constraint failed" in message or "null value in column" in message:
        return _("A required value is missing in this row.")
    if "FOREIGN KEY constraint failed" in message:
        return _("A related Category or Batch number is invalid.")
    return message


def _refuse_new_record(user, model, column, name):
    """A sheet may name a new category or batch only for a user who may add one."""
    if not may_import(user, model) and not model.objects.filter(**{column: name}):
        raise PermissionDenied(refused_record_message(model, name))


def _give_company(record):
    """A category or batch a sheet adds belongs to the company it was imported in."""
    company_id = resolve_company_id_for_new_record()
    if company_id:
        record.company_id.add(company_id)


def _import_asset_row(row, user):
    asset_name = convert_nan(row["Asset name"])
    asset_description = convert_nan(row["Description"])
    asset_tracking_id = convert_nan(row["Serial No."])
    purchase_date = convert_nan(row["Purchase date"])
    purchase_cost = convert_nan(row["Purchase cost"])
    category_name = convert_nan(row["Category"])
    lot_number = convert_nan(row["Batch number"])
    status = convert_nan(row["Status"])

    _refuse_new_record(user, AssetCategory, "asset_category_name", category_name)
    _refuse_new_record(user, AssetLot, "lot_number", lot_number)
    asset_category, made = AssetCategory.objects.get_or_create(
        asset_category_name=category_name
    )
    if made:
        _give_company(asset_category)
    asset_lot_number, made = AssetLot.objects.get_or_create(lot_number=lot_number)
    if made:
        _give_company(asset_lot_number)
    asset = Asset(
        asset_name=asset_name,
        asset_description=asset_description,
        asset_tracking_id=asset_tracking_id,
        asset_purchase_date=purchase_date,
        asset_purchase_cost=purchase_cost,
        asset_category_id=asset_category,
        asset_status=status,
        asset_lot_number_id=asset_lot_number,
    )
    asset.save()


def handle_asset_import_errors(error_rows):
    """Build a downloadable error sheet and return its dynamic URL path."""
    from asset.urls import path, urlpatterns

    data_frame = pd.DataFrame(error_rows)
    response = HttpResponse(content_type="application/ms-excel")
    response["Content-Disposition"] = 'attachment; filename="ImportError.xlsx"'
    write_import_xlsx(data_frame, response)

    path_info = f"error-sheet-{uuid.uuid4()}"

    def get_error_sheet(request):
        # one-time download: drop the temporary route once it is served
        urlpatterns[:] = [p for p in urlpatterns if p.name != path_info]
        return response

    urlpatterns.append(path(path_info, get_error_sheet, name=path_info))
    return f"asset/{path_info}"


@login_required
@permission_required(perm="asset.add_asset")
def asset_import(request):
    """
    Handle the import of asset data from an uploaded Excel file.

    This view processes a POST request containing an Excel file, reads the data,
    creates Asset objects from the data, and saves them to the database. If the
    import is successful, a success message is displayed. Otherwise, appropriate
    error messages are shown.

    Args:
        request (HttpRequest): The HTTP request object containing metadata about the request.
    """
    if request.method != "POST":
        return render(request, "asset/asset_import.html")

    def error_response(message):
        response = render(
            request,
            "attendance/attendance/import_error_alert.html",
            {"error_message": message},
        )
        response["HX-Retarget"] = "#AssetImportResponse"
        response["HX-Reswap"] = "innerHTML"
        return response

    file = request.FILES.get("asset_import")
    if file is None:
        return error_response(_("Please select a file to upload."))
    try:
        return _asset_import_file(request, file, error_response)
    except Exception as exception:
        return error_response(str(exception))


def _asset_import_file(request, file, error_response):
    """Run the import for an uploaded file; returns the HTMX response."""
    name = file.name.lower()
    if name.endswith(".csv"):
        dataframe = pd.read_csv(file)
    elif name.endswith((".xlsx", ".xls")):
        dataframe = pd.read_excel(file)
    else:
        return error_response(
            _("Unsupported file type. Please upload a .csv or .xlsx file.")
        )
    missing = [c for c in ASSET_IMPORT_COLUMNS if c not in dataframe.columns]
    if missing:
        return error_response(
            _("These required headers are missing in the uploaded file: ")
            + ", ".join(missing)
        )
    created_count, error_rows = spreadsheetml_asset_import(dataframe, request.user)
    context = {
        "created_count": created_count,
        "error_count": len(error_rows),
        "model": _("Assets"),
        "path_info": handle_asset_import_errors(error_rows) if error_rows else None,
    }
    response = render(request, "import_popup.html", context)
    response["HX-Retarget"] = "#objectCreateModal"
    response["HX-Reswap"] = "innerHTML"
    return response


@login_required
def asset_excel(request):
    """asset excel download view"""
    if request.META.get("HTTP_SEC_FETCH_MODE") == "navigate":
        return render(request, "405.html", status=405)

    try:
        dataframe = import_template_frame("asset")
        # Write the DataFrame to an Excel file
        response = HttpResponse(content_type="application/ms-excel")
        response["Content-Disposition"] = 'attachment; filename="my_excel_file.xlsx"'
        write_import_xlsx(dataframe, response)
        return response
    except Exception as exception:
        return HttpResponse(exception)


# (field on Asset, column heading in the file) -- also the column picker in the
# export modal.
ASSET_EXPORT_COLUMNS = [
    ("asset_name", "Asset name"),
    ("asset_description", "Description"),
    ("asset_tracking_id", "Serial No."),
    ("asset_purchase_date", "Purchase date"),
    ("asset_purchase_cost", "Purchase cost"),
    ("asset_category_id", "Category"),
    ("asset_status", "Status"),
    ("asset_lot_number_id", "Batch number"),
]


@login_required
@permission_required("asset.view_assetcategory")
def asset_export_excel(request):
    """asset export view"""
    if not has_export_access(request, Asset):
        return HorillaRedirect(
            request, message=_("You don't have access to export this data")
        )

    if request.method == "POST":
        try:
            selected_ids = [
                int(pk) for pk in eval_validate(request.POST.get("ids", "[]"))
            ]
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            messages.error(request, _("Select valid asset records from the list"))
            return redirect("asset-category-view")

        queryset_all = Asset.objects.select_related(
            "asset_category_id", "asset_lot_number_id"
        )
        if selected_ids:
            queryset = queryset_all.filter(id__in=selected_ids)
        else:
            queryset = AssetExportFilter(request.POST, queryset=queryset_all).qs

        # Only the requested columns are built (all of them when none chosen).
        columns_map = dict(ASSET_EXPORT_COLUMNS)
        fields = [
            field
            for field in request.POST.getlist("selected_fields")
            if field in columns_map
        ] or [field for field, _heading in ASSET_EXPORT_COLUMNS]

        # The company date format is the same for every cell: resolve it once.
        info = EmployeeWorkInformation.objects.filter(
            employee_id=request.user.employee_get
        ).select_related("company_id")
        work_info = info.last()
        emp_company = (
            Company.objects.filter(company=work_info.company_id).first()
            if work_info
            else None
        )
        date_format = emp_company.date_format if emp_company else "MMM. D, YYYY"
        strftime_format = settings.HORILLA_DATE_FORMATS.get(date_format)

        rows = []
        for asset in queryset:
            row = []
            for field in fields:
                value = getattr(asset, field)
                if strftime_format and isinstance(value, date):
                    value = value.strftime(strftime_format)
                row.append(value)
            rows.append(row)

        if not rows:
            messages.warning(request, _("There are no assets to export."))
            return redirect("asset-category-view")

        dataframe = pd.DataFrame(rows, columns=[columns_map[f] for f in fields])

        # Write the DataFrame to an Excel file
        response = HttpResponse(content_type="application/vnd.ms-excel")
        response["Content-Disposition"] = 'attachment; filename="assets.xlsx"'
        safe_frame(dataframe).to_excel(response, index=False)
        return response
    asset_export_filter = AssetExportFilter(request.GET, queryset=Asset.objects.all())
    context = {
        "asset_export_filter": asset_export_filter,
        "export_columns": ASSET_EXPORT_COLUMNS,
    }
    return render(request, "category/asset_filter_export.html", context)


@login_required
@hx_request_required
@permission_required(perm="asset.add_assetlot")
def asset_batch_number_creation(request):
    """asset batch number creation view"""
    hx_vals = (
        request.GET.get("data") if request.GET.get("data") else request.GET.urlencode()
    )
    asset_batch_form = AssetBatchForm()
    context = {
        "asset_batch_form": asset_batch_form,
        "hx_vals": hx_vals,
        "hx_get": None,
        "hx_target": None,
    }
    if request.method == "POST":
        asset_batch_form = AssetBatchForm(request.POST)
        if asset_batch_form.is_valid():
            asset_batch_form.save()
            asset_batch_form = AssetBatchForm()
            messages.success(request, _("Batch number created successfully."))
            if AssetLot.objects.filter().count() == 1 and not hx_vals:
                return HttpResponse(status=204, headers={"HX-Refresh": "true"})
            if hx_vals:
                category_id = request.GET.get("asset_category_id")
                url = reverse("asset-creation", args=[category_id])
                instance = AssetLot.objects.all().order_by("-id").first()
                mutable_get = request.GET.copy()
                mutable_get["asset_lot_number_id"] = str(instance.id)
                context["hx_get"] = f"{url}?{mutable_get.urlencode()}"
                context["hx_target"] = "#objectCreateModalTarget"
        context["asset_batch_form"] = asset_batch_form
    return render(request, "batch/asset_batch_number_creation.html", context)


@login_required
@permission_required(perm="asset.view_assetlot")
def asset_batch_view(request):
    """
    View function to display details of all batch numbers.

    Returns:
    -  all asset batch numbers based on page
    """

    asset_batches = AssetLot.objects.all()
    previous_data = request.GET.urlencode()
    asset_batch_numbers_search_paginator = Paginator(asset_batches, get_pagination())
    page_number = request.GET.get("page")
    asset_batch_numbers = asset_batch_numbers_search_paginator.get_page(page_number)
    asset_batch_form = AssetBatchForm()
    if asset_batches.exists():
        template = "batch/asset_batch_number_view.html"
    else:
        template = "batch/asset_batch_empty.html"
    context = {
        "batch_numbers": asset_batch_numbers,
        "asset_batch_form": asset_batch_form,
        "pg": previous_data,
    }
    return render(request, template, context)


@login_required
@permission_required(perm="asset.change_assetlot")
def asset_batch_update(request, batch_id):
    """
    View function to return asset.
    Args:
    - batch_id: integer value representing the ID of the asset
    Returns:
    - message of the return
    """
    asset_batch_number = AssetLot.objects.get(id=batch_id)
    asset_batch = AssetLot.objects.get(id=batch_id)
    asset_batch_form = AssetBatchForm(instance=asset_batch)
    context = {
        "asset_batch_update_form": asset_batch_form,
    }
    assigned_batch_number = Asset.objects.filter(asset_lot_number_id=asset_batch_number)
    if assigned_batch_number:
        asset_batch_form = AssetBatchForm(instance=asset_batch)
        asset_batch_form["lot_number"].field.widget.attrs.update(
            {"readonly": "readonly"}
        )
        context["asset_batch_update_form"] = asset_batch_form
        context["in_use_message"] = (
            _("This batch number is already in-use")
            if request.method == "GET"
            else None
        )
    if request.method == "POST":
        asset_batch_form = AssetBatchForm(request.POST, instance=asset_batch_number)
        if asset_batch_form.is_valid():
            asset_batch_form.save()
            messages.success(request, _("Batch updated successfully."))
        context["asset_batch_update_form"] = asset_batch_form
    return render(request, "batch/asset_batch_number_update.html", context)


@login_required
@require_http_methods(["POST"])
@hx_request_required
@permission_required(perm="asset.delete_assetlot")
def asset_batch_number_delete(request, batch_id):
    """
    View function to return asset.
    Args:
    - batch_id: integer value representing the ID of the asset
    Returns:
    - message of the return
    """
    request_copy = request.GET.copy()
    request_copy.pop("requests_ids", None)
    previous_data = request_copy.urlencode()
    previous_data = request.GET.urlencode()
    try:
        asset_batch_number = AssetLot.objects.get(id=batch_id)
        assigned_batch_number = Asset.objects.filter(
            asset_lot_number_id=asset_batch_number
        )
        if assigned_batch_number:
            messages.error(request, _("Batch number in-use"))
            return redirect(f"/asset/asset-batch-list?{previous_data}")
        asset_batch_number.delete()
        messages.success(request, _("Batch number deleted"))
    except AssetLot.DoesNotExist:
        messages.error(request, _("Batch number not found"))
    except ProtectedError:
        messages.error(request, _("You cannot delete this Batch number."))
    if not AssetLot.objects.filter():
        return HttpResponse(status=204, headers={"HX-Refresh": "true"})
    return redirect(f"/asset/asset-batch-number-search?{previous_data}")


@login_required
@hx_request_required
def asset_batch_number_search(request):
    """
    View function to return search  data of asset batch number.

    Args:
    - id: integer value representing the ID of the asset

    Returns:
    - message of the return
    """
    search_query = request.GET.get("search")
    if search_query is None:
        search_query = ""

    asset_batches = AssetLot.objects.all().filter(lot_number__icontains=search_query)
    previous_data = request.GET.urlencode()
    asset_batch_numbers_search_paginator = Paginator(asset_batches, get_pagination())
    page_number = request.GET.get("page")
    asset_batch_numbers = asset_batch_numbers_search_paginator.get_page(page_number)

    context = {
        "batch_numbers": asset_batch_numbers,
        "pg": previous_data,
    }

    return render(request, "batch/asset_batch_number_list.html", context)


@login_required
@permission_required("asset.view_assetcategory")
@hx_request_required
def asset_count_update(request):
    """
    View function to return update asset count at asset category.
    Args:
    - id: integer value representing the ID of the asset category
    Returns:
    - count of asset inside the category
    """
    if request.method == "POST":
        category_id = request.POST.get("asset_category_id")
        if category_id is not None:
            category = AssetCategory.objects.get(id=category_id)
            asset_count = category.asset_set.count()
            return HttpResponse(asset_count)
    return HttpResponse("error")


@login_required
@permission_required(perm="asset.view_assetcategory")
def asset_dashboard(request):
    """
    This method is used to render the dashboard of the asset module.
    """
    assets = Asset.objects.all()
    asset_in_use = Asset.objects.filter(asset_status="In use")
    asset_requests = AssetRequest.objects.filter(
        asset_request_status="Requested", requested_employee_id__is_active=True
    )

    context = {
        "assets": assets,
        "asset_in_use": asset_in_use,
        "asset_requests": asset_requests,
    }
    return render(request, "asset/dashboard.html", context)


@login_required
@hx_request_required
@permission_required(perm="asset.view_assetrequest")
def asset_dashboard_requests(request):
    """
    Handles the asset request approval dashboard view.

    This view fetches and filters asset requests that are currently in the
    "Requested" status and belong to employees who are active.

    The filtered asset requests are then passed to the template for rendering,
    along with a JSON-encoded list of the request IDs.
    """
    asset_requests = AssetRequest.objects.filter(
        asset_request_status="Requested", requested_employee_id__is_active=True
    )
    requests_ids = json.dumps([instance.id for instance in asset_requests])
    context = {
        "asset_requests": asset_requests,
        "requests_ids": requests_ids,
    }
    return render(request, "asset/dashboard_asset_requests.html", context)


@login_required
@hx_request_required
@permission_required(perm="asset.view_assetassignment")
def asset_dashboard_allocates(request):
    """
    List currently allocated assets held by active employees, for the
    asset dashboard's allocated-assets panel.
    """
    asset_allocations = AssetAssignment.objects.filter(
        asset_id__asset_status="In use", assigned_to_employee_id__is_active=True
    )
    context = {
        "asset_allocations": asset_allocations,
    }
    return render(request, "asset/dashboard_allocated_assets.html", context)


@login_required
@permission_required(perm="asset.view_assetcategory")
def asset_available_chart(_request):
    """
    This function returns the response for the available asset chart in the asset dashboard.
    """
    asset_available = Asset.objects.filter(asset_status="Available")
    asset_unavailable = Asset.objects.filter(asset_status="Not-Available")
    asset_in_use = Asset.objects.filter(asset_status="In use")

    labels = ["In use", "Available", "Not-Available"]
    dataset = [
        {
            "label": _("asset"),
            "data": [len(asset_in_use), len(asset_available), len(asset_unavailable)],
        },
    ]

    response = {
        "labels": labels,
        "dataset": dataset,
        "message": _("Oops!! No Asset found..."),
        "emptyImageSrc": f"/{settings.STATIC_URL}images/ui/asset.png",
    }
    return JsonResponse(response)


@login_required
@permission_required(perm="asset.view_assetcategory")
def asset_category_chart(_request):
    """
    This function returns the response for the asset category chart in the asset dashboard.
    """
    asset_categories = AssetCategory.objects.all()
    data = []
    for asset_category in asset_categories:
        category_count = 0
        category_count = len(asset_category.asset_set.filter(asset_status="In use"))
        data.append(category_count)

    labels = [category.asset_category_name for category in asset_categories]
    dataset = [
        {
            "label": _("assets in use"),
            "data": data,
        },
    ]

    response = {
        "labels": labels,
        "dataset": dataset,
        "message": _("Oops!! No Asset found..."),
        "emptyImageSrc": f"/{settings.STATIC_URL}images/ui/asset.png",
    }
    return JsonResponse(response)


@login_required
@permission_required(perm="asset.view_assetassignment")
def asset_history(request):
    """
    This function is responsible for loading the asset history view

    Args:


    Returns:
        returns asset history view template
    """
    previous_data = request.GET.urlencode() + "&returned_assets=True"
    asset_assignments = AssetHistoryFilter({"returned_assets": "True"}).qs.order_by(
        "-id"
    )
    data_dict = parse_qs(previous_data)
    get_key_instances(AssetAssignment, data_dict)
    asset_assignments = paginator_qry(asset_assignments, request.GET.get("page"))
    requests_ids = json.dumps(
        [instance.id for instance in asset_assignments.object_list]
    )
    context = {
        "asset_assignments": asset_assignments,
        "f": AssetHistoryFilter(),
        "filter_dict": data_dict,
        "gp_fields": AssetHistoryReGroup().fields,
        "pd": previous_data,
        "requests_ids": requests_ids,
    }
    return render(request, "asset_history/asset_history_view.html", context)


@login_required
@permission_required(perm="asset.view_assetassignment")
def asset_history_single_view(request, asset_id):
    """
    this method is used to view details of individual asset assignments

    Args:
        request (HTTPrequest): http request
        asset_id (int): ID of the asset assignment

    Returns:
        html: Returns asset history single view template
    """
    try:
        asset_assignment = AssetAssignment.objects.get(id=asset_id)
    except AssetAssignment.DoesNotExist:
        messages.error(request, _("Asset assignment not found."))
        return HorillaRedirect(request)

    context = {"asset_assignment": asset_assignment}
    requests_ids_json = request.GET.get("requests_ids")
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, asset_id)
        context["requests_ids"] = requests_ids_json
        context["previous"] = previous_id
        context["next"] = next_id
    return render(
        request,
        "asset_history/asset_history_single_view.html",
        context,
    )


@login_required
@hx_request_required
@permission_required(perm="asset.view_assetassignment")
def asset_history_search(request):
    """
    This method is used to filter the asset history view or to group by the datas.

    Args:
        request (HTTPrequest):http request

    Returns:
        returns asset history list or group by
    """
    previous_data = request.GET.urlencode()
    asset_assignments = AssetHistoryFilter(request.GET).qs.order_by("-id")
    asset_assignments = sortby(request, asset_assignments, "sortby")
    template = "asset_history/asset_history_list.html"
    field = request.GET.get("field")
    if field != "" and field is not None:
        asset_assignments = group_by_queryset(
            asset_assignments, field, request.GET.get("page"), "page"
        )
        template = "asset_history/group_by.html"
        list_values = [entry["list"] for entry in asset_assignments]
        id_list = []
        for value in list_values:
            for instance in value.object_list:
                id_list.append(instance.id)

        requests_ids = json.dumps(list(id_list))
    else:
        asset_assignments = paginator_qry(asset_assignments, request.GET.get("page"))

        requests_ids = json.dumps(
            [instance.id for instance in asset_assignments.object_list]
        )
    data_dict = parse_qs(previous_data)
    get_key_instances(AssetAssignment, data_dict)

    return render(
        request,
        template,
        {
            "asset_assignments": asset_assignments,
            "filter_dict": data_dict,
            "field": field,
            "pd": previous_data,
            "requests_ids": requests_ids,
        },
    )


@login_required
@owner_can_enter("asset.view_assetassignment", Employee)
@owner_can_enter("asset.view_assetrequest", Employee)
def asset_tab(request, pk):
    """
    This function is used to view asset tab of an employee in employee individual view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return asset-tab template

    """
    try:
        employee = Employee.objects.get(id=pk)
    except Employee.DoesNotExist:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)

    assets_requests = employee.requested_employee.all()
    assets = employee.allocated_employee.all()
    assets_ids = (
        json.dumps([instance.id for instance in assets]) if assets else json.dumps([])
    )
    context = {
        "assets": assets,
        "requests": assets_requests,
        "assets_ids": assets_ids,
        "employee": pk,
    }
    return render(request, "tabs/main_asset_tab.html", context=context)


@login_required
@hx_request_required
@owner_can_enter("asset.view_assetassignment", Employee)
def profile_asset_tab(request, emp_id):
    """
    This function is used to view asset tab of an employee in employee profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return profile-asset-tab template

    """
    employee = Employee.objects.filter(id=emp_id).first()
    if not employee:
        return HttpResponse()
    assets = employee.allocated_employee.all()
    assets_ids = json.dumps([instance.id for instance in assets])
    context = {
        "assets": assets,
        "assets_ids": assets_ids,
    }
    return render(request, "tabs/profile-asset-tab.html", context=context)


@login_required
@hx_request_required
@owner_can_enter("asset.view_assetrequest", Employee)
def asset_request_tab(request, emp_id):
    """
    This function is used to view asset request tab of an employee in employee individual view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return asset-request-tab template

    """
    employee = Employee.objects.filter(id=emp_id).first()
    if not employee:
        return HttpResponse()
    assets_requests = employee.requested_employee.all()
    requests_ids = json.dumps([instance.id for instance in assets_requests])
    context = {
        "asset_requests": assets_requests,
        "emp_id": emp_id,
        "requests_ids": requests_ids,
    }
    return render(request, "tabs/asset_request_tab.html", context=context)


@login_required
@any_permission_required(
    perms=["asset.view_assetgeneralsetting", "asset.change_assetgeneralsetting"]
)
def asset_rule_settings_view(request):
    """
    "Asset Rule" settings page, gathering company-scoped asset settings.
    """
    company = get_session_company(request)
    setting, _created = AssetGeneralSetting.objects.get_or_create(company_id=company)
    return render(
        request,
        "asset/settings/asset_rule.html",
        {"asset_general_setting": setting},
    )


@login_required
@hx_request_required
@permission_required("asset.change_assetgeneralsetting")
def enable_disable_asset_fine(request):
    """
    Enables or disables the asset fine feature for the active company.
    """
    if request.method == "POST":
        is_checked = request.POST.get("isChecked")
        setting_id = request.POST.get("setting_Id")
        enable = bool(is_checked)

        setting = AssetGeneralSetting.objects.filter(id=setting_id).first()
        updated = setting is not None and may_write_record(request.user, setting)
        if updated:
            AssetGeneralSetting.objects.filter(pk=setting.pk).update(
                enable_asset_fine=enable
            )
        else:
            messages.error(request, _("Select a company to change this setting."))

        if updated:
            message = _("Asset fine has been successfully {}.").format(
                _("enabled") if enable else _("disabled")
            )
            messages.success(request, message)

    return HttpResponse("")


@login_required
@hx_request_required
@permission_required(perm="asset.change_assetassignment")
def asset_service_request_add_note(request, pk):
    """
    Standalone modal to add a note on a service request, launched from
    the Service Request list row.
    """
    instance = AssetServiceRequest.objects.filter(pk=pk).first()
    if not instance:
        messages.error(request, _("Service request not found."))
        return HorillaRedirect(request)
    if request.method == "POST":
        note_text = request.POST.get("note", "").strip()
        if note_text:
            AssetServiceRequestNote.objects.create(
                request_id=instance,
                employee_id=request.user.employee_get,
                note=note_text,
            )
            messages.success(request, _("Note added."))
        return render(
            request,
            "cbv/request_and_allocation/forms/service_request_add_note_success.html",
            {"instance": instance},
        )
    context = {"service_request": instance}
    return render(
        request,
        "cbv/request_and_allocation/forms/service_request_add_note_form.html",
        context,
    )
