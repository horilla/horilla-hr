from django.contrib import admin

from horilla.secret_fields import HiddenFieldsAdminMixin
from horilla_auth.models import HorillaUser


@admin.register(HorillaUser)
class HorillaUserAdmin(HiddenFieldsAdminMixin, admin.ModelAdmin):
    """
    The stored password is not shown, and a value typed here would not be a
    usable password: passwords are set on the pages of the product. What an
    account may do is changed by a superuser only.
    """

    exclude = ("password",)
    superuser_only = ("is_superuser", "is_staff", "groups", "user_permissions")

    def get_readonly_fields(self, request, obj=None):
        readonly = tuple(super().get_readonly_fields(request, obj))
        if request.user.is_superuser:
            return readonly
        return readonly + self.superuser_only

    def has_change_permission(self, request, obj=None):
        allowed = super().has_change_permission(request, obj)
        if obj is not None and obj.is_superuser and not request.user.is_superuser:
            return False
        return allowed

    def has_delete_permission(self, request, obj=None):
        allowed = super().has_delete_permission(request, obj)
        if obj is not None and obj.is_superuser and not request.user.is_superuser:
            return False
        return allowed

    def get_actions(self, request):
        """Bulk delete does not ask per account."""
        actions = super().get_actions(request)
        if not request.user.is_superuser:
            actions.pop("delete_selected", None)
        return actions
