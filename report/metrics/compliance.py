"""Compliance / audit standard reports (Phase 2 starter pack)."""

from __future__ import annotations

import logging

from django.apps import apps
from django.db.models import Count, Q
from django.utils.translation import gettext as _

from base.auth_backends import company_scoped_active
from horilla.horilla_middlewares import current_company_ids, get_selected_company
from horilla.privilege import permissions_by_company
from report.engine import ReportFilters, apply_org_filters, empty_report

logger = logging.getLogger(__name__)


def _viewer_company_ids(filters: ReportFilters, permission: str):
    """
    The companies in which the viewer holds ``permission``, narrowed to the
    selected one, for rows that no company manager limits. None means every
    company; an empty list means nothing may be shown. A company named in the
    request counts only when it is one of them.
    """
    viewer = filters.viewer
    if viewer is None:
        return []
    selected = filters.company_id or get_selected_company()
    try:
        selected = int(selected)
    except (TypeError, ValueError):  # nothing selected, or "all"
        selected = None
    if viewer.is_superuser or not company_scoped_active():
        return [selected] if selected else None
    held = {
        company_id
        for company_id, names in permissions_by_company(viewer).items()
        if company_id and permission in names
    }
    background = current_company_ids.get()
    if background is not None:
        held &= set(background)
    if selected:
        held &= {selected}
    return sorted(held)


def audit_activity(filters: ReportFilters) -> dict:
    """Recent audit log activity summary when horilla_audit / auditlog is available."""
    try:
        from auditlog.models import LogEntry
    except Exception:
        return empty_report(
            _("Audit Activity"),
            filters,
            _("Audit log is not available in this installation."),
        )

    qs = LogEntry.objects.filter(
        timestamp__date__gte=filters.from_date,
        timestamp__date__lte=filters.to_date,
    )

    # auditlog.LogEntry is third-party: it has no company column and no
    # HorillaCompanyManager, so unlike every other model this metrics layer
    # touches it was returning every tenant's activity to anyone who could
    # view the report. Scope through the acting user's employee record.
    #
    # Entries whose actor cannot be resolved to a company (system actions,
    # deleted users, anonymous) are only shown to superusers: attributing
    # them to whichever tenant happens to be selected would be worse than
    # omitting them.
    company_ids = _viewer_company_ids(filters, "horilla_audit.view_audittag")
    if company_ids is not None:
        actor_company = "actor__employee_get__employee_work_info__company_id"
        scope = Q(**{f"{actor_company}__in": list(company_ids)})
        if getattr(filters.viewer, "is_superuser", False):
            scope |= Q(**{f"{actor_company}__isnull": True})
        qs = qs.filter(scope).distinct()

    total = qs.count()
    by_action = list(qs.values("action").annotate(count=Count("id")).order_by("-count"))
    action_labels = {0: _("Create"), 1: _("Update"), 2: _("Delete"), 3: _("Access")}
    by_model = list(
        qs.values("content_type__app_label", "content_type__model")
        .annotate(count=Count("id"))
        .order_by("-count")[:20]
    )

    return {
        "title": _("Audit Activity"),
        "kpis": [
            {"label": _("Log entries"), "value": total, "hint": _("In period")},
            {
                "label": _("Models touched"),
                "value": len(by_model),
                "hint": _("Top 20 shown"),
            },
            {
                "label": _("Action types"),
                "value": len(by_action),
                "hint": "",
            },
            {
                "label": _("Deletes"),
                "value": next((r["count"] for r in by_action if r["action"] == 2), 0),
                "hint": _("Action=delete"),
            },
        ],
        "charts": [
            {
                "id": "audit_actions",
                "type": "donut",
                "title": _("Actions"),
                "categories": [
                    action_labels.get(r["action"], str(r["action"])) for r in by_action
                ],
                "series": [
                    {"name": _("Count"), "data": [r["count"] for r in by_action]}
                ],
            }
        ],
        "table": {
            "columns": [
                {"key": "app", "label": _("App")},
                {"key": "model", "label": _("Model")},
                {"key": "count", "label": _("Events")},
            ],
            "rows": [
                {
                    "app": r["content_type__app_label"],
                    "model": r["content_type__model"],
                    "count": r["count"],
                }
                for r in by_model
            ],
        },
    }


def visa_contract_expiry(filters: ReportFilters) -> dict:
    """
    Contracts ending + documents with expiry in/near period.

    Labeled carefully: document rows are not assumed to be visas unless the
    title/request suggests visa/passport/work-permit.
    """
    from datetime import timedelta

    from django.apps import apps

    today = filters.to_date
    horizon_end = max(filters.to_date, today + timedelta(days=90))
    rows = []
    contracts_ending = 0
    # The names of pay contracts are for those who may see contracts, company
    # by company.
    contract_companies = _viewer_company_ids(filters, "payroll.view_contract")
    contracts_shown = contract_companies != []
    visa_like = 0
    other_docs = 0

    try:
        from payroll.models.models import Contract

        qs = Contract.objects.filter(
            contract_end_date__gte=filters.from_date,
            contract_end_date__lte=horizon_end,
            contract_status__in=["active", "expired", "draft"],
        ).select_related("employee_id")
        qs = apply_org_filters(
            qs,
            filters,
            prefix="employee_id__employee_work_info",
            employee_prefix="employee_id",
            apply_employment_status=False,
        )
        if contract_companies is not None:
            qs = qs.filter(
                employee_id__employee_work_info__company_id__in=contract_companies
            )
        contracts_ending = qs.count()
        for c in qs.order_by("contract_end_date")[:100]:
            emp = c.employee_id
            rows.append(
                {
                    "kind": _("Employment contract"),
                    "title": c.contract_name or str(c),
                    "employee": emp.get_full_name() if emp else "",
                    "expiry": (
                        c.contract_end_date.isoformat() if c.contract_end_date else ""
                    ),
                    "status": c.contract_status or "",
                }
            )
    except Exception:
        # A source that fails silently shrinks the report into a
        # smaller, apparently valid number. Log it.
        logger.exception("Report metric source unavailable")

    # Also surface work_info.contract_end_date when payroll Contract is absent
    try:
        from employee.models import EmployeeWorkInformation

        wi_qs = EmployeeWorkInformation.objects.filter(
            contract_end_date__gte=filters.from_date,
            contract_end_date__lte=horizon_end,
        )
        wi_qs = apply_org_filters(
            wi_qs, filters, prefix="", employee_prefix="employee_id"
        )
        for wi in wi_qs.select_related("employee_id")[:50]:
            emp = wi.employee_id
            rows.append(
                {
                    "kind": _("Work-info contract end"),
                    "title": _("contract_end_date"),
                    "employee": emp.get_full_name() if emp else "",
                    "expiry": wi.contract_end_date.isoformat(),
                    "status": "",
                }
            )
    except Exception:
        # A source that fails silently shrinks the report into a
        # smaller, apparently valid number. Log it.
        logger.exception("Report metric source unavailable")

    visa_tokens = (
        "visa",
        "passport",
        "work permit",
        "work-permit",
        "i-9",
        "immigration",
    )
    if apps.is_installed("horilla_documents"):
        try:
            Document = apps.get_model("horilla_documents", "Document")
            docs = Document.objects.filter(
                expiry_date__gte=filters.from_date,
                expiry_date__lte=horizon_end,
                expiry_date__isnull=False,
            )
            docs = apply_org_filters(
                docs,
                filters,
                prefix="employee_id__employee_work_info",
                employee_prefix="employee_id",
            )
            for obj in docs.select_related("employee_id", "document_request_id")[:100]:
                emp = getattr(obj, "employee_id", None)
                title = str(getattr(obj, "title", "") or "")
                req = getattr(obj, "document_request_id", None)
                req_title = str(getattr(req, "title", "") or "") if req else ""
                blob = f"{title} {req_title}".lower()
                is_visa_like = any(t in blob for t in visa_tokens)
                if is_visa_like:
                    visa_like += 1
                    kind = _("Document (visa-like title)")
                else:
                    other_docs += 1
                    kind = _("Document (other)")
                rows.append(
                    {
                        "kind": kind,
                        "title": title,
                        "employee": emp.get_full_name() if emp else "",
                        "expiry": str(obj.expiry_date),
                        "status": "",
                    }
                )
        except Exception:
            # A source that fails silently shrinks the report into a
            # smaller, apparently valid number. Log it.
            logger.exception("Report metric source unavailable")

    if not rows:
        return empty_report(
            _("Contracts & Document Expiry"),
            filters,
            _("No contracts or documents with expiry in the selected window."),
        )

    rows.sort(key=lambda r: r.get("expiry") or "")
    return {
        "title": _("Contracts & Document Expiry"),
        "kpis": [
            {
                "label": _("Contracts ending"),
                "value": contracts_ending if contracts_shown else "–",
                "hint": _("Payroll Contract rows in window"),
            },
            {
                "label": _("Visa-like documents"),
                "value": visa_like,
                "hint": _("Title/request contains visa/passport/permit"),
            },
            {
                "label": _("Other expiring documents"),
                "value": other_docs,
                "hint": _("Not classified as visa-like"),
            },
            {"label": _("Rows listed"), "value": len(rows), "hint": _("Capped")},
        ],
        "charts": [
            {
                "id": "expiry_mix",
                "type": "donut",
                "title": _("Expiry mix"),
                "categories": [
                    _("Contracts"),
                    _("Visa-like docs"),
                    _("Other docs"),
                ],
                "series": [
                    {
                        "name": _("Count"),
                        "data": [contracts_ending, visa_like, other_docs],
                    }
                ],
            }
        ],
        "table": {
            "columns": [
                {"key": "kind", "label": _("Kind")},
                {"key": "title", "label": _("Item")},
                {"key": "employee", "label": _("Employee")},
                {"key": "expiry", "label": _("Expiry")},
                {"key": "status", "label": _("Status")},
            ],
            "rows": rows[:150],
        },
    }


def asset_register(filters: ReportFilters) -> dict:
    """Asset inventory and assignment ageing.

    Asset recovery at exit is a standard offboarding control, and this is the
    largest dataset in the product with no report coverage. Ageing is measured
    from assigned_date, which is auto_now_add -- fine for "how long has this
    been out", wrong for reconstructing backdated assignments.
    """
    from datetime import date

    if not apps.is_installed("asset"):
        return empty_report(
            _("Asset Register"), filters, _("Asset app is not installed.")
        )

    Asset = apps.get_model("asset", "Asset")
    AssetAssignment = apps.get_model("asset", "AssetAssignment")
    today = date.today()

    assets = Asset.objects.all()
    total_assets = assets.count()
    if not total_assets:
        return empty_report(_("Asset Register"), filters, _("No assets recorded."))

    by_status: dict[str, int] = {}
    for row in assets.values("asset_status").annotate(n=Count("id")):
        by_status[row["asset_status"] or str(_("Unknown"))] = row["n"]

    # Open assignments: handed out and not yet returned.
    open_qs = AssetAssignment.objects.filter(return_status__isnull=True)
    open_qs = apply_org_filters(
        open_qs,
        filters,
        prefix="assigned_to_employee_id__employee_work_info",
        employee_prefix="assigned_to_employee_id",
    )

    buckets = {"0–30": 0, "31–90": 0, "91–180": 0, "180+": 0}
    rows = []
    for assignment in open_qs.select_related(
        "asset_id", "assigned_to_employee_id"
    ).order_by("assigned_date")[:300]:
        assigned = assignment.assigned_date
        days = (today - assigned).days if assigned else 0
        if days <= 30:
            bucket = "0–30"
        elif days <= 90:
            bucket = "31–90"
        elif days <= 180:
            bucket = "91–180"
        else:
            bucket = "180+"
        buckets[bucket] += 1
        asset = getattr(assignment, "asset_id", None)
        emp = getattr(assignment, "assigned_to_employee_id", None)
        rows.append(
            {
                "asset": getattr(asset, "asset_name", "") or "",
                "tracking_id": getattr(asset, "asset_tracking_id", "") or "",
                "employee": emp.get_full_name() if emp else "",
                "assigned": assigned.isoformat() if assigned else "",
                "days_held": days,
                "bucket": bucket,
            }
        )

    status_labels = list(by_status.keys())
    return {
        "title": _("Asset Register"),
        "kpis": [
            {
                "label": _("Assets tracked"),
                "value": total_assets,
                "hint": _("All recorded assets"),
            },
            {
                "label": _("Currently assigned"),
                "value": open_qs.count(),
                "hint": _("Handed out, not yet returned"),
            },
            {
                "label": _("Held over 180 days"),
                "value": buckets["180+"],
                "hint": _("Longest-outstanding assignments"),
            },
            {
                "label": _("In use"),
                "value": by_status.get("In use", 0),
                "hint": _("By asset status"),
            },
        ],
        "charts": (
            [
                {
                    "id": "asset_status",
                    "type": "donut",
                    "title": _("Assets by Status"),
                    "categories": status_labels,
                    "series": [
                        {
                            "name": str(_("Assets")),
                            "data": [by_status[k] for k in status_labels],
                        }
                    ],
                },
                {
                    "id": "asset_ageing",
                    "type": "bar",
                    "title": _("Assignment Ageing (days held)"),
                    "categories": list(buckets.keys()),
                    "series": [
                        {"name": str(_("Assignments")), "data": list(buckets.values())}
                    ],
                },
            ]
            if status_labels
            else []
        ),
        "table": {
            "columns": [
                {"key": "asset", "label": _("Asset")},
                {"key": "tracking_id", "label": _("Serial No.")},
                {"key": "employee", "label": _("Assigned To")},
                {"key": "assigned", "label": _("Assigned On")},
                {"key": "days_held", "label": _("Days Held")},
                {"key": "bucket", "label": _("Ageing")},
            ],
            "rows": rows,
        },
    }
