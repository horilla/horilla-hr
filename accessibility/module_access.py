"""Opt-in module gates, in addition to normal view and object permissions."""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponseForbidden, JsonResponse
from django.utils.translation import gettext_lazy as _

MODULE_PERMISSIONS = (
    ("access_asset", _("Can access Assets")),
    ("access_directory", _("Can access Employee directory")),
    ("access_helpdesk", _("Can access Helpdesk")),
    ("access_offboarding", _("Can access Offboarding")),
    ("access_onboarding", _("Can access Onboarding")),
    ("access_pms", _("Can access Performance")),
    ("access_project", _("Can access Projects")),
    ("access_recruitment", _("Can access Recruitment")),
    ("access_report", _("Can access Reports")),
    ("access_surveys", _("Can access Surveys")),
)
MODULES = {code.removeprefix("access_") for code, _label in MODULE_PERMISSIONS}

# Directory browsing shares a URL prefix with employee self-service.
DIRECTORY_VIEWS = {
    "employee-view",
    "employees-list",
    "employees-nav",
    "employees-card",
    "employees-export",
    "employee-export",
    "employee-filter-view",
    "employee-view-card",
    "employee-view-list",
    "search-employee",
    "organisation-chart",
    "employee-select",
    "employee-select-filter",
    "api-employee-list-detailed",
    "api-employee-selector",
    "api-employee-work-information-list",
    "api-employee-work-info-export",
}
PROFILE_VIEWS = {
    "employee-view-individual",
    "employee-profile",
    "employee-history-sidebar",
    "profile-new",
    "employee-related-detail-view",
    "api-employee-detail",
}
INVITE_VIEWS = {
    "user-creation",
    "profile-view",
    "employee-creation",
    "employee-bank-details",
    "welcome-aboard",
}


def can_enter(user, module):
    return (
        module not in settings.HORILLA_RESTRICTED_MODULES
        or user.is_superuser
        or user.has_perm(f"base.access_{module}")
    )


def can_open(user, request):
    """Use the same policy after session authentication or JWT resolution."""
    if not settings.HORILLA_RESTRICTED_MODULES or not user.is_authenticated:
        return True
    path = request.path_info.lstrip("/")
    if path.startswith("api/"):
        path = path[4:].removeprefix("v1/")
    module = path.partition("/")[0]
    match = getattr(request, "resolver_match", None)
    name = getattr(match, "url_name", None) or ""
    if module == "onboarding" and name in INVITE_VIEWS:
        return True
    if module == "employee":
        if name in PROFILE_VIEWS:
            target = match.kwargs.get("pk", match.kwargs.get("obj_id"))
            employee = getattr(user, "employee_get", None)
            if target is None or target == getattr(employee, "pk", None):
                return True
        elif name not in DIRECTORY_VIEWS and not name.startswith("employee-dashboard"):
            return True
        module = "directory"
    return can_enter(user, module)


class ModuleAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        if set(settings.HORILLA_RESTRICTED_MODULES) - MODULES:
            raise ImproperlyConfigured(
                "Unknown HORILLA_RESTRICTED_MODULES entry. Choose from "
                + ", ".join(sorted(MODULES))
            )

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if can_open(request.user, request):
            return None
        message = _("You do not have access to this module.")
        if request.path_info.startswith("/api/"):
            return JsonResponse({"detail": message}, status=403)
        return HttpResponseForbidden(message, content_type="text/plain")
