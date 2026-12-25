"""
Company scope for reports that are built outside a request: scheduled
deliveries and exports sent by mail.

On the screen the company middleware selects the company and, for "all my
companies", lists the companies of the user. A background run has no request,
so this module sets the same two values for the owner of the run, and checks
the owner's permissions company by company.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Optional

from django.test import RequestFactory

from base.auth_backends import (
    company_scoped_active,
    get_allowed_company_ids,
    get_assigned_company_ids,
)
from horilla.horilla_middlewares import current_company_id, current_company_ids

DENIED_VIEW = "denied_view"
DENIED_EXPORT = "denied_export"


@dataclass
class BackgroundScope:
    """Result of the checks; ``reason`` is set when the run is not allowed."""

    allowed: bool
    reason: str = ""
    # Companies of an "all my companies" run; None when one company is
    # selected, or when the owner may read every company.
    company_ids: Optional[list] = None
    # The one company of the run, when one is selected.
    company_id: Optional[int] = None

    def company_filter(self, requested):
        """
        The company filter a stored set of filters may use: a company of the
        scope, or else the company of the run.
        """
        if self.company_id:
            return self.company_id
        if requested is None:
            return None
        if self.company_ids is None or requested in self.company_ids:
            return requested
        return None


def _forget_permissions(user) -> None:
    """Drop the permissions cached on the user object for another company."""
    for name in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(user, name):
            delattr(user, name)


@contextmanager
def _selected(user, company, company_ids=None):
    """Select a company ("all" with a list of companies) for the block."""
    token = current_company_id.set(company)
    ids_token = current_company_ids.set(company_ids)
    _forget_permissions(user)
    try:
        yield
    finally:
        current_company_ids.reset(ids_token)
        current_company_id.reset(token)
        _forget_permissions(user)


def _owner_request(owner, company):
    """Minimal request for the export check (no real HTTP session)."""
    request = RequestFactory().get("/")
    request.user = owner
    request.session = {"selected_company": str(company)}
    return request


def _refusal(owner, definition, company, matrix_company_id, export) -> str:
    """Why the owner may not run this report in the selected company, or ""."""
    from report.access import user_can_export_report, user_can_view_report

    if not user_can_view_report(owner, definition, company_id=matrix_company_id):
        return DENIED_VIEW
    if export and not user_can_export_report(
        owner,
        definition,
        request=_owner_request(owner, company),
        company_id=matrix_company_id,
    ):
        return DENIED_EXPORT
    return ""


def _companies_of_all(owner) -> set:
    """The companies "all my companies" stands for, as on the screen."""
    assigned = get_assigned_company_ids(owner)
    return assigned if len(assigned) >= 2 else get_allowed_company_ids(owner)


@contextmanager
def owner_report_scope(owner, company_id, definition, *, export=True):
    """
    Run a block as a background report of ``owner``.

    With a company: that company only. Without one ("all my companies"): the
    companies in which the owner holds the permissions of the report now; a
    superuser keeps every company. The block must test ``scope.allowed``;
    inside it the company managers return only rows of the scope.
    """
    if owner is None or not owner.is_active:
        yield BackgroundScope(False, DENIED_VIEW)
        return

    if company_id:
        with _selected(owner, company_id):
            reason = _refusal(owner, definition, company_id, company_id, export)
            yield BackgroundScope(not reason, reason, company_id=company_id)
        return

    if owner.is_superuser or not company_scoped_active():
        with _selected(owner, "all"):
            reason = _refusal(owner, definition, "all", None, export)
            yield BackgroundScope(not reason, reason)
        return

    permitted, reason = [], DENIED_VIEW
    for candidate in sorted(_companies_of_all(owner)):
        with _selected(owner, candidate):
            refusal = _refusal(owner, definition, candidate, candidate, export)
        if not refusal:
            permitted.append(candidate)
        elif refusal == DENIED_EXPORT:
            reason = DENIED_EXPORT
    if not permitted:
        yield BackgroundScope(False, reason)
        return
    with _selected(owner, "all", permitted):
        yield BackgroundScope(True, company_ids=permitted)
