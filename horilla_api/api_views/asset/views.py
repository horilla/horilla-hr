from datetime import date

from django.db import transaction
from django.http import QueryDict
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from asset import decisions
from asset.filters import AssetFilter
from asset.models import *
from base.methods import employees_in_scope, filtersubordinates
from horilla_api.api_methods.base.methods import reject_reason_from
from horilla_api.api_methods.base.pagination import HorillaPageNumberPagination

from ...api_decorators.base.decorators import permission_required
from ...api_filters.asset.filters import AssetCategoryFilter
from ...api_serializers.asset.serializers import *


def _view_denied(request, *perms):
    """The refusal for a caller without any of the permissions, else None."""
    if any(request.user.has_perm(perm) for perm in perms):
        return None
    return Response({"error": _("You don't have permission")}, status=403)


def _refusal(refused):
    """The answer for a decision that was not saved."""
    return Response({"error": refused.message}, status=403 if refused.own else 400)


class AssetAPIView(APIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_class = AssetFilter
    queryset = Asset.objects.none()  # For drf-yasg schema generation

    def get_asset(self, pk):
        try:
            return Asset.objects.get(pk=pk)
        except Asset.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def get(self, request, pk=None):
        # The list has name and status only: whoever hands out assets picks from it.
        perms = ["asset.view_asset"] + ([] if pk else ["asset.add_assetassignment"])
        if denied := _view_denied(request, *perms):
            return denied
        if pk:
            asset = self.get_asset(pk)
            serializer = AssetSerializer(asset)
            return Response(serializer.data)
        paginator = HorillaPageNumberPagination()
        queryset = Asset.objects.all()
        filterset = self.filterset_class(request.GET, queryset=queryset)
        page = paginator.paginate_queryset(filterset.qs, request)
        serializer = AssetGetAllSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(permission_required("asset.add_asset"))
    def post(self, request):
        serializer = AssetSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.change_asset"))
    def put(self, request, pk):
        asset = self.get_asset(pk)
        serializer = AssetSerializer(asset, data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.delete_asset"))
    def delete(self, request, pk):
        asset = self.get_asset(pk)
        asset.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AssetCategoryAPIView(APIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_class = AssetCategoryFilter
    queryset = AssetCategory.objects.none()  # For drf-yasg schema generation

    def get_asset_category(self, pk):
        try:
            return AssetCategory.objects.get(pk=pk)
        except AssetCategory.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def get(self, request, pk=None):
        # Everybody picks a category for a request, so id and name are for all.
        category_serializer = (
            AssetCategorySerializer
            if request.user.has_perm("asset.view_assetcategory")
            else AssetCategoryMiniSerializer
        )
        if pk:
            asset_category = self.get_asset_category(pk)
            serializer = category_serializer(asset_category)
            return Response(serializer.data)
        paginator = HorillaPageNumberPagination()
        queryset = AssetCategory.objects.all()
        filterset = self.filterset_class(request.GET, queryset=queryset)
        page = paginator.paginate_queryset(filterset.qs, request)
        serializer = category_serializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(permission_required("asset.add_assetcategory"))
    def post(self, request):
        serializer = AssetCategorySerializer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.change_assetcategory"))
    def put(self, request, pk):
        asset_category = self.get_asset_category(pk)
        serializer = AssetCategorySerializer(asset_category, data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.delete_assetcategory"))
    def delete(self, request, pk):
        asset_category = self.get_asset_category(pk)
        asset_category.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AssetLotAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_asset_lot(self, pk):
        try:
            return AssetLot.objects.get(pk=pk)
        except AssetLot.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def get(self, request, pk=None):
        if denied := _view_denied(request, "asset.view_assetlot"):
            return denied
        if pk:
            asset_lot = self.get_asset_lot(pk)
            serializer = AssetLotSerializer(asset_lot)
            return Response(serializer.data)
        paginator = HorillaPageNumberPagination()
        assets = AssetLot.objects.all()
        page = paginator.paginate_queryset(assets, request)
        serializer = AssetLotSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(permission_required("asset.add_assetlot"))
    def post(self, request):
        serializer = AssetLotSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.change_assetlot"))
    def put(self, request, pk):
        asset_lot = self.get_asset_lot(pk)
        serializer = AssetLotSerializer(asset_lot, data=request.data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.delete_assetlot"))
    def delete(self, request, pk):
        asset_lot = self.get_asset_lot(pk)
        asset_lot.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AssetAllocationAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_asset_assignment(self, pk):
        try:
            return AssetAssignment.objects.get(pk=pk)
        except AssetAssignment.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def get(self, request, pk=None):
        # Everything with the view permission, else one's own and one's reports'.
        assets = filtersubordinates(
            request,
            AssetAssignment.objects.all(),
            "asset.view_assetassignment",
            field="assigned_to_employee_id",
        )
        if pk:
            asset_assignment = assets.filter(pk=pk).first()
            if asset_assignment is None:
                return Response({"error": _("Asset assignment not found.")}, status=404)
            serializer = AssetAssignmentGetSerializer(asset_assignment)
            return Response(serializer.data)
        paginator = HorillaPageNumberPagination()
        page = paginator.paginate_queryset(assets, request)
        serializer = AssetAssignmentGetSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @method_decorator(permission_required("asset.add_assetassignment"))
    def post(self, request):
        serializer = AssetAssignmentSerializer(data=request.data)
        if serializer.is_valid():
            try:
                assignment = decisions.allocate(
                    request.user, AssetAssignment(**serializer.validated_data)
                )
            except decisions.Refused as refused:
                return _refusal(refused)
            return Response(
                AssetAssignmentSerializer(assignment).data,
                status=status.HTTP_201_CREATED,
            )
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.change_assetassignment"))
    def put(self, request, pk):
        asset_assignment = self.get_asset_assignment(pk)
        serializer = AssetAssignmentSerializer(asset_assignment, data=request.data)
        if serializer.is_valid():
            asset = serializer.validated_data.pop("asset_id", asset_assignment.asset_id)
            item = serializer.validated_data.pop("asset_item_id", None)
            unit = item or asset_assignment.asset_item_id
            holder = serializer.validated_data.get("assigned_to_employee_id")
            try:
                with transaction.atomic():
                    if (asset, unit) != (
                        asset_assignment.asset_id,
                        asset_assignment.asset_item_id,
                    ):
                        serializer.instance = decisions.move_to_asset(
                            request.user, asset_assignment, asset, item, holder
                        )
                    else:
                        decisions.check_change(request.user, asset_assignment, holder)
                    serializer.save()
            except decisions.Refused as refused:
                return _refusal(refused)
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.delete_assetassignment"))
    def delete(self, request, pk):
        asset_assignment = self.get_asset_assignment(pk)
        try:
            decisions.remove(request.user, asset_assignment)
        except decisions.Refused as refused:
            return _refusal(refused)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AssetRequestAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_asset_request(self, pk):
        try:
            return AssetRequest.objects.get(pk=pk)
        except AssetRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def get(self, request, pk=None):
        # Every request to any authenticated user, regardless of role, used
        # to come back here -- a line manager's own team's requests are
        # exactly as visible as everyone else's. Scoped the same way
        # reimbursements are: full visibility for an asset.view_assetrequest
        # holder, own-and-subordinates' requests otherwise.
        if pk:
            asset_request = filtersubordinates(
                request,
                AssetRequest.objects.filter(pk=pk),
                "asset.view_assetrequest",
                field="requested_employee_id",
            ).first()
            if asset_request is None:
                return Response({"error": _("AssetRequest not found")}, status=404)
            serializer = AssetRequestGetSerializer(asset_request)
            return Response(serializer.data)
        paginator = HorillaPageNumberPagination()
        assets = filtersubordinates(
            request,
            AssetRequest.objects.all(),
            "asset.view_assetrequest",
            field="requested_employee_id",
        ).order_by("-id")
        page = paginator.paginate_queryset(assets, request)
        serializer = AssetRequestGetSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def post(self, request):
        data = request.data
        if isinstance(data, QueryDict):
            data = data.dict()
        if not request.user.has_perm("asset.add_assetrequest"):
            data["requested_employee_id"] = request.user.employee_get.id
        serializer = AssetRequestSerializer(data=data)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.change_assetrequest"))
    def put(self, request, pk):
        asset_request = self.get_asset_request(pk)
        if asset_request.asset_request_status == "Approved":
            return Response({"error": decisions.ALREADY_DECIDED}, status=400)
        serializer = AssetRequestSerializer(asset_request, data=request.data)
        if serializer.is_valid():
            with transaction.atomic():
                if not decisions.lock_unchanged(asset_request):
                    return Response({"error": decisions.ALREADY_DECIDED}, status=400)
                serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @method_decorator(permission_required("asset.delete_assetrequest"))
    def delete(self, request, pk):
        asset_request = self.get_asset_request(pk)
        asset_request.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


def _manages_requester(employee, asset_request):
    """
    Same idea as ``base.methods.check_manager``, which this codebase already
    has three same-named copies of -- none of them usable here without
    changing a widely shared signature, since ``AssetRequest`` names its
    employee field ``requested_employee_id``, not ``employee_id``. A small
    local helper is the safer diff than touching a function with 20+ callers.
    """
    try:
        return (
            asset_request.requested_employee_id.employee_work_info.reporting_manager_id
            == employee
        )
    except Exception:
        return False


class AssetRejectAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_asset_request(self, pk):
        try:
            return AssetRequest.objects.get(pk=pk)
        except AssetRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def put(self, request, pk):
        asset_request = self.get_asset_request(pk)
        employee = request.user.employee_get

        # A reporting manager may now reject their own report's asset
        # request -- but never their own, and picking a specific unit to
        # hand out stays with asset.add_assetassignment holders (see
        # AssetApproveAPIView, unchanged).
        if asset_request.requested_employee_id == employee:
            return Response(
                {"error": _("You cannot reject your own request.")}, status=403
            )
        if not (
            request.user.has_perm("asset.add_assetassignment")
            or _manages_requester(employee, asset_request)
        ):
            return Response({"error": _("You don't have permission")}, status=403)

        try:
            decisions.reject_request(
                request.user, asset_request, reject_reason_from(request)
            )
        except decisions.Refused as refused:
            return _refusal(refused)
        return Response(status=204)


class AssetApproveAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_asset_request(self, pk):
        try:
            return AssetRequest.objects.get(pk=pk)
        except AssetRequest.DoesNotExist as e:
            raise serializers.ValidationError(e)

    @method_decorator(permission_required("asset.add_assetassignment"))
    def put(self, request, pk):
        asset_request = self.get_asset_request(pk)
        data = request.data
        if isinstance(data, QueryDict):
            data = data.dict()
        data["assigned_to_employee_id"] = asset_request.requested_employee_id.id
        data["assigned_by_employee_id"] = request.user.employee_get.id
        serializer = AssetApproveSerializer(
            data=data, context={"asset_request": asset_request}
        )
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        try:
            decisions.approve_request(
                request.user, asset_request, serializer.validated_data["asset_id"]
            )
        except decisions.Refused as refused:
            return _refusal(refused)
        return Response(status=200)


class AssetReturnAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get_asset_assignment(self, pk):
        try:
            return AssetAssignment.objects.get(pk=pk)
        except AssetAssignment.DoesNotExist as e:
            raise serializers.ValidationError(e)

    def put(self, request, pk):
        asset_assignment = self.get_asset_assignment(pk)
        if request.user.has_perm("asset.change_assetassignment"):
            serializer = AssetReturnSerializer(
                instance=asset_assignment, data=request.data
            )
            if not serializer.is_valid():
                return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
            try:
                with transaction.atomic():
                    decisions.return_asset(
                        request.user,
                        asset_assignment,
                        serializer.validated_data["return_status"],
                        serializer.validated_data.get("return_condition"),
                        date.today(),
                        images=[
                            ReturnImages.objects.create(image=image)
                            for image in request.data.getlist("image")
                        ],
                    )
            except decisions.Refused as refused:
                return _refusal(refused)
            return Response(status=200)
        # Asking for the return is for the holder and their managers.
        if not employees_in_scope(
            request,
            [asset_assignment.assigned_to_employee_id_id],
            "asset.change_assetassignment",
            include_self=True,
        ):
            return Response({"error": _("You don't have permission")}, status=403)
        AssetAssignment.objects.filter(id=pk).update(return_request=True)
        return Response(status=200)
