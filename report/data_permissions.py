"""
The permission each report asks for.

One table for the standard reports and one for the explorers. A report or an
explorer dataset opens only for a user who holds every permission listed for
it: the view permission of each kind of record the report shows. A report
that is not listed here cannot be registered, and an explorer dataset that is
not listed here is refused.

A permission of an app that is not installed is left out of a standard
report, because the report then shows no record of that kind.
"""

from __future__ import annotations

from functools import wraps

from django.apps import apps

from horilla.company_scope import holds_everywhere, work_where_held
from horilla.methods import handle_no_permission

# The most rows one drill-down request returns, whatever the request asks for.
MAX_DRILLDOWN_ROWS = 1000
DEFAULT_DRILLDOWN_ROWS = 200

# People who left: the exit date comes from the offboarding records.
_EXITS = (
    "offboarding.view_offboardingemployee",
    "offboarding.view_resignationletter",
)

REPORT_PERMISSIONS: dict[str, tuple[str, ...]] = {
    # --- Workforce ---
    "workforce-composition": ("employee.view_employee",),
    "diversity-snapshot": ("employee.view_employee",),
    "tenure-longevity": ("employee.view_employee",),
    "span-of-control": ("employee.view_employee",),
    "turnover-attrition": ("employee.view_employee",) + _EXITS,
    "joiners-leavers": ("employee.view_employee",) + _EXITS,
    "headcount-bridge": ("employee.view_employee",) + _EXITS,
    "exit-analysis": ("employee.view_employee",) + _EXITS,
    "new-hire-90-day-attrition": ("employee.view_employee",) + _EXITS,
    # --- Time and leave ---
    "attendance-summary": (
        "attendance.view_attendance",
        "attendance.view_attendancelatecomeearlyout",
    ),
    "absenteeism-rate": ("attendance.view_attendance", "leave.view_leaverequest"),
    "unscheduled-absence": ("attendance.view_attendance", "leave.view_leaverequest"),
    "overtime-analysis": ("attendance.view_attendance",),
    "leave-utilization": ("leave.view_leaverequest", "leave.view_availableleave"),
    "leave-liability": ("leave.view_availableleave",),
    # --- Payroll ---
    "labor-cost-summary": ("payroll.view_payslip",),
    "cost-composition": ("payroll.view_payslip",),
    "payroll-headcount-cost": ("payroll.view_payslip",),
    "payslip-register": ("payroll.view_payslip",),
    "payroll-readiness": (
        "payroll.view_contract",
        "employee.view_employeebankdetails",
    ),
    "loan-advance-ledger": ("payroll.view_loanaccount",),
    "reimbursement-register": ("payroll.view_reimbursement",),
    # --- Talent ---
    "recruitment-funnel": (
        "recruitment.view_candidate",
        "recruitment.view_recruitment",
    ),
    "time-to-hire": ("recruitment.view_candidate", "recruitment.view_recruitment"),
    "offer-acceptance": ("recruitment.view_candidate",),
    "pipeline-aging": ("recruitment.view_candidate",),
    "source-quality": ("recruitment.view_candidate",),
    "onboarding-progress": (
        "recruitment.view_candidate",
        "onboarding.view_candidatestage",
        "onboarding.view_candidatetask",
    ),
    "quality-of-hire": ("recruitment.view_candidate", "employee.view_employee")
    + _EXITS,
    "performance-distribution": (
        "pms.view_employeeobjective",
        "pms.view_employeekeyresult",
    ),
    # --- Compliance ---
    # Counts of changes per kind of record: no names and no values.
    "audit-activity": ("horilla_audit.view_audittag",),
    "document-expiry-aging": ("horilla_documents.view_document",),
    # The rows of the pay contracts are added for a viewer who also holds
    # payroll.view_contract (report/metrics/compliance.py).
    "visa-contract-expiry": (
        "employee.view_employee",
        "horilla_documents.view_document",
    ),
    "asset-register": ("asset.view_asset", "asset.view_assetassignment"),
}

# Explorer -> dataset (the "model" parameter of its routes) -> permissions.
# The first dataset of an explorer is the one its routes use when the request
# names none.
EXPLORER_PERMISSIONS: dict[str, dict[str, tuple[str, ...]]] = {
    "employee": {"employee": ("employee.view_employee",)},
    "attendance": {"attendance": ("attendance.view_attendance",)},
    "leave": {
        "leave_request": ("leave.view_leaverequest",),
        "available_leave": ("leave.view_availableleave",),
    },
    "payroll": {
        "payslip": ("payroll.view_payslip",),
        # Allowance and deduction lines are read from the payslips.
        "allowance": ("payroll.view_payslip",),
    },
    "recruitment": {
        "candidate": ("recruitment.view_candidate",),
        "recruitment": ("recruitment.view_recruitment",),
        "onboarding": (
            "onboarding.view_onboardingstage",
            "onboarding.view_onboardingtask",
            "recruitment.view_candidate",
        ),
    },
    "asset": {"asset": ("asset.view_asset", "asset.view_assetassignment")},
    "pms": {
        "objective": ("pms.view_objective",),
        "employeeobjective": (
            "pms.view_employeeobjective",
            "pms.view_employeekeyresult",
        ),
        "feedback": ("pms.view_feedback", "pms.view_answer"),
    },
}


def _app_installed(permission: str) -> bool:
    return apps.is_installed(permission.split(".", 1)[0])


def holds_all(user, permissions) -> bool:
    """True when the signed-in, active user holds every permission given."""
    if not user or not user.is_authenticated:
        return False
    if not getattr(user, "is_active", True):
        return False
    if user.is_superuser:
        return True
    return all(user.has_perm(perm) for perm in permissions)


def work_where_all_held(user, permissions) -> None:
    """For the rest of the request, only the companies where every permission is held."""
    for permission in permissions:
        work_where_held(user, permission)


def report_permissions(slug: str):
    """Permissions of a standard report, or None when the report is not listed."""
    permissions = REPORT_PERMISSIONS.get(slug)
    if permissions is None:
        return None
    return tuple(perm for perm in permissions if _app_installed(perm))


def explorer_models(explorer: str) -> tuple[str, ...]:
    return tuple(EXPLORER_PERMISSIONS.get(explorer, {}))


def explorer_permissions(explorer: str, model_type: str | None = None):
    """Permissions of one explorer dataset, or None when it is not listed."""
    datasets = EXPLORER_PERMISSIONS.get(explorer) or {}
    if not model_type:
        model_type = next(iter(datasets), None)
    permissions = datasets.get(model_type)
    if permissions is None:
        return None
    if not all(_app_installed(perm) for perm in permissions):
        # The dataset reads an app that is not installed.
        return None
    return permissions


def user_can_use_explorer(user, explorer: str, model_type: str | None = None) -> bool:
    permissions = explorer_permissions(explorer, model_type)
    if permissions is None:
        return False
    return holds_all(user, permissions)


def allowed_explorer_models(user, explorer: str) -> list[str]:
    """The datasets of an explorer this user may read, in display order."""
    return [
        model_type
        for model_type in explorer_models(explorer)
        if user_can_use_explorer(user, explorer, model_type)
    ]


def opens_any_report(user) -> bool:
    """Whether at least one report or explorer dataset opens for this user."""
    if getattr(user, "is_superuser", False):
        return True
    return any(
        permissions and holds_all(user, permissions)
        for permissions in map(report_permissions, REPORT_PERMISSIONS)
    ) or any(
        allowed_explorer_models(user, explorer) for explorer in EXPLORER_PERMISSIONS
    )


# Phone number and e-mail address of an employee: columns of the pivots and fields of
# the Filters panel.
CONTACT_COLUMNS = ("Email", "Phone")
CONTACT_FIELDS = ("email", "phone")


def shows_contacts(user) -> bool:
    """
    Whether the explorers of other records (attendance, leave, payroll, assets) may show
    the contact data of employees: for a user who may view employees, in every company
    the request reads.
    """
    return holds_everywhere(user, "employee.view_employee")


def without_contacts(user, rows: list[dict]) -> list[dict]:
    """The rows of a pivot, without the contact columns unless ``user`` may see them."""
    if not shows_contacts(user):
        for row in rows:
            for column in CONTACT_COLUMNS:
                row.pop(column, None)
    return rows


def may_filter_by(user, field) -> bool:
    """A filter on a column that is not shown would still tell its values."""
    return field not in CONTACT_FIELDS or shows_contacts(user)


def explorer_data_required(explorer: str):
    """
    For pivot and filter-option routes: the user must hold the permissions of
    the dataset named by the ``model`` parameter.
    """

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            model_type = request.GET.get("model") or None
            if not user_can_use_explorer(request.user, explorer, model_type):
                return handle_no_permission(request)
            # Only the companies where the permissions of the dataset are held.
            work_where_all_held(
                request.user, explorer_permissions(explorer, model_type) or ()
            )
            return view(request, *args, **kwargs)

        # Read by the breadcrumbs to decide whether the link is shown.
        wrapped._required_perms = list(explorer_permissions(explorer) or ())
        return wrapped

    return decorator


def explorer_page_required(explorer: str):
    """
    For the explorer page: the user must be able to read at least one of its
    datasets. The view finds the list in ``request.report_allowed_models``.
    """

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            allowed = allowed_explorer_models(request.user, explorer)
            if not allowed:
                return handle_no_permission(request)
            request.report_allowed_models = allowed
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


def drilldown_limit(params, filters) -> int:
    """Row limit of a drill-down: the requested number, within fixed bounds."""
    raw = (params or {}).get("limit") or filters.extra.get("row_limit")
    try:
        limit = int(raw) if raw not in (None, "") else DEFAULT_DRILLDOWN_ROWS
    except (TypeError, ValueError):
        limit = DEFAULT_DRILLDOWN_ROWS
    return max(1, min(limit, MAX_DRILLDOWN_ROWS))
