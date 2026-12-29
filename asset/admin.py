"""
Module: admin.py
Description: This module is responsible for registering models
            to be managed through the Django admin interface.
Models Registered:
- Asset: Represents a physical asset with relevant details.
- AssetCategory: Categorizes assets for better organization.
- AssetRequest: Manages requests for acquiring assets.
- AssetAssignment: Tracks the assets assigned to employees.
- AssetLot: Represents a collection of assets under a lot number.
"""

from django.contrib import admin

from horilla.decision_admin import DecisionAdmin

from .models import (
    Asset,
    AssetAssignment,
    AssetCategory,
    AssetDocuments,
    AssetItem,
    AssetLot,
    AssetReport,
    AssetRequest,
)

# Register your models here.


admin.site.register(Asset)
admin.site.register(AssetItem)


@admin.register(AssetRequest)
class AssetRequestAdmin(DecisionAdmin):
    decision_fields = ("asset_request_status",)
    person_field = "requested_employee_id"


@admin.register(AssetAssignment)
class AssetAssignmentAdmin(DecisionAdmin):
    person_field = "assigned_to_employee_id"


admin.site.register(AssetCategory)
admin.site.register(AssetLot)
admin.site.register(AssetReport)
admin.site.register(AssetDocuments)
