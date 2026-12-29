"""
Which documents and document requests a person may see.

Everybody sees their own documents and those of the people who report to them.
``view_document`` opens every document, ``view_documentrequest`` every request
and the documents that answer one.
"""

from django.db.models import Q

from base.methods import own_people_ids
from horilla.company_scope import holds_everywhere, rows_or_own, rows_with_permission

VIEW_DOCUMENT = "horilla_documents.view_document"
VIEW_REQUEST = "horilla_documents.view_documentrequest"


def asked_for_or_uploaded():
    """The documents of a request, and the uploads that nobody asked for."""
    return Q(document_request_id__isnull=False) | uploaded_unasked()


def uploaded_unasked():
    """An uploaded file that answers no request."""
    return Q(document_request_id__isnull=True, document__isnull=False) & ~Q(document="")


def waiting_uploads(queryset):
    """The uploads that nobody asked for and that wait for a decision."""
    return queryset.filter(uploaded_unasked(), status="requested")


def visible_documents(request, queryset):
    """Limit a queryset of Document to the rows the caller may see."""
    user = request.user
    if holds_everywhere(user, VIEW_DOCUMENT):
        return queryset
    asked_for = rows_with_permission(
        user, queryset.filter(document_request_id__isnull=False), VIEW_REQUEST
    )
    own = queryset.filter(
        Q(employee_id__in=own_people_ids(request)) | Q(pk__in=asked_for.values("pk"))
    )
    return rows_or_own(user, queryset, own, VIEW_DOCUMENT)


def visible_document_requests(request, queryset):
    """Limit a queryset of DocumentRequest to those the caller may see: a request
    is shown to the people it is addressed to and to their managers."""
    if holds_everywhere(request.user, VIEW_REQUEST, VIEW_DOCUMENT):
        return queryset
    addressed = queryset.model.objects.filter(
        employee_id__in=own_people_ids(request)
    ).values("pk")
    return rows_or_own(
        request.user,
        queryset,
        queryset.filter(pk__in=addressed),
        VIEW_REQUEST,
        VIEW_DOCUMENT,
    )
