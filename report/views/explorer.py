"""Explorer domain picker — landing page linking to the per-module ad-hoc pivot explorers."""

from __future__ import annotations

from django.apps import apps
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _lazy

from horilla.decorators import login_required
from report.data_permissions import allowed_explorer_models

_DOMAINS = (
    (
        "employee",
        "employee-report",
        _lazy("Employee"),
        _lazy("Headcount, demographics, and workforce composition pivots."),
    ),
    (
        "attendance",
        "attendance-report",
        _lazy("Attendance"),
        _lazy("Clock-in/out, overtime, and attendance pattern pivots."),
    ),
    (
        "leave",
        "leave-report",
        _lazy("Leave"),
        _lazy("Leave balances, requests, and utilization pivots."),
    ),
    (
        "payroll",
        "payroll-report",
        _lazy("Payroll"),
        _lazy("Payslip, allowance, and deduction pivots."),
    ),
    (
        "recruitment",
        "recruitment-report",
        _lazy("Recruitment"),
        _lazy("Candidate pipeline and hiring funnel pivots."),
    ),
    (
        "asset",
        "asset-report",
        _lazy("Asset"),
        _lazy("Asset allocation and inventory pivots."),
    ),
    (
        "pms",
        "pms-report",
        _lazy("Performance"),
        _lazy("Objectives, KPIs, and performance pivots."),
    ),
)


def explorer_domain_entries(request) -> list[dict]:
    """Explorer modules the current user can open, in fixed display order."""
    user = request.user
    entries = []
    for app_label, url_name, name, description in _DOMAINS:
        if not apps.is_installed(app_label):
            continue
        if not allowed_explorer_models(user, app_label):
            continue
        entries.append(
            {
                "name": name,
                "description": description,
                "url": reverse(url_name),
            }
        )
    return entries


@login_required
def explorer_picker(request):
    return render(
        request,
        "report/explorer_picker.html",
        {"entries": explorer_domain_entries(request)},
    )
