"""The administration page of a model that keeps its earlier versions."""

from django.conf import settings
from django.core.exceptions import PermissionDenied
from simple_history.admin import SimpleHistoryAdmin


class HistoryAdmin(SimpleHistoryAdmin):
    """
    Earlier versions are read here. With ``SIMPLE_HISTORY_REVERT_DISABLED`` the library
    hides the button that puts one back; the request itself is refused here.
    """

    def history_form_view(self, request, object_id, version_id, extra_context=None):
        if request.method not in ("GET", "HEAD") and getattr(
            settings, "SIMPLE_HISTORY_REVERT_DISABLED", False
        ):
            raise PermissionDenied
        return super().history_form_view(request, object_id, version_id, extra_context)
