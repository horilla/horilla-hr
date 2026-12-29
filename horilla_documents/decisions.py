"""
Approving and rejecting employee documents: one rule for the pages, the bulk actions
and the API.

A document waits (``requested``) and is approved or rejected, also one that nobody asked
for. Only what a person who may decide uploads for somebody else is approved at once.
The decision can be changed into the other one, as the buttons offer it; the same
decision is not taken twice. A new upload waits again.
"""

from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from horilla.company_scope import holds_permission_on
from horilla.own_request import (
    OWN_REQUEST,
    decide,
    employee_of,
    is_own_request,
    may_decide,
)
from horilla_documents.models import Document

DECISIONS = ("approved", "rejected")


class DocumentDecisionRefused(Exception):
    """The decision was not taken; ``message`` says why."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def decide_document(user, document, status, reason=None):
    """
    Store ``status`` (one of ``DECISIONS``) on the document and return it.

    The caller has checked that the user may decide on documents of this employee; here
    the own document, the file and the present status are checked on the locked row.
    """
    if status not in DECISIONS:
        raise DocumentDecisionRefused(_("Invalid status"))
    with transaction.atomic():
        # _base_manager: the company manager joins other tables, which cannot be locked.
        document = (
            Document._base_manager.select_for_update().filter(pk=document.pk).first()
        )
        if document is None:
            raise DocumentDecisionRefused(_("No Document found matching the query."))
        if not may_decide(user, document):
            raise DocumentDecisionRefused(OWN_REQUEST)
        if not document.document:
            raise DocumentDecisionRefused(_("No document uploaded"))
        if document.status == status:
            raise DocumentDecisionRefused(_("This request has already been decided."))
        decide(user, document, status)
        document.status = status
        if status == "rejected" and reason is not None:
            document.reject_reason = reason
        document.save()
    return document


def decides_on_documents_of(user, employee):
    """
    May ``user`` decide on the documents of ``employee``? With one of the document
    permissions or as the reporting manager, and only a superuser on the own ones.
    """
    from base.methods import check_manager

    document = Document(employee_id=employee)
    if not may_decide(user, document):
        return False
    if any(
        holds_permission_on(user, f"horilla_documents.{action}_document", document)
        for action in ("change", "add")
    ):
        return True
    manager = employee_of(user)
    return manager is not None and check_manager(manager, employee)


def reviews_documents_of(user, employee):
    """
    Is a document that ``user`` stores for ``employee`` approved without a second
    person? Not an own one, also not for a superuser, who can approve it afterwards.
    """
    return not is_own_request(
        user, Document(employee_id=employee)
    ) and decides_on_documents_of(user, employee)


def status_of_upload(user, employee):
    """The status of a new document that nobody asked for."""
    return "approved" if reviews_documents_of(user, employee) else "requested"


# What a reviewer looks at. A change of one of these needs a new decision.
REVIEWED_FIELDS = (
    "document",
    "document_request_id",
    "employee_id",
    "issue_date",
    "expiry_date",
)


def locked_document(document):
    """The stored row, locked until the transaction ends."""
    return Document._base_manager.select_for_update().get(pk=document.pk)


def is_reviewer(user, permission, *employees):
    """Holds ``permission`` and the document belongs to none of the own ones."""
    return permission and not any(
        is_own_request(user, Document(employee_id=employee)) for employee in employees
    )


def _changed(before, name, value):
    if isinstance(value, UploadedFile):
        return True
    return (getattr(before, name) or None) != (value or None)


def status_after_edit(before, values, reviewer=False):
    """
    The status to store when ``values`` (field name: new value) are saved.

    ``before`` is the stored document, or a new ``Document`` without a number. A
    reviewer sets the status with the other values. For everybody else it stays as it
    is, or the document waits again when one of ``REVIEWED_FIELDS`` changes, or the
    title when no request says what the document is.
    """
    if reviewer:
        return values.get("status", before.status)
    reviewed = REVIEWED_FIELDS
    if not before.document_request_id_id:
        reviewed += ("title",)
    if before.pk is None or any(
        name in values and _changed(before, name, values[name]) for name in reviewed
    ):
        return "requested"
    return before.status


def check_request_of_employee(request_row, employee):
    """
    Refuse a new document for a request that was not made to ``employee`` or that
    another document of theirs answers already.
    """
    if request_row is None:
        return
    if not request_row.employee_id.filter(pk=getattr(employee, "pk", None)).exists():
        raise DocumentDecisionRefused(
            _("This document was not requested from the employee.")
        )
    if (
        Document._base_manager.filter(
            document_request_id=request_row, employee_id=employee
        )
        .exclude(document="")
        .exclude(document=None)
        .exists()
    ):
        raise DocumentDecisionRefused(
            _("A document has already been uploaded for this request.")
        )
