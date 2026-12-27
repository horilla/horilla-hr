"""
Which documents and document requests a person may see.

Everybody sees their own documents and those of the people who report to them.
``view_document`` opens every document, ``view_documentrequest`` every request
and the documents that answer one.
"""

from django.db.models import Q

from base.methods import get_subordinate_employee_ids

VIEW_DOCUMENT = "horilla_documents.view_document"
VIEW_REQUEST = "horilla_documents.view_documentrequest"


def _own_people(request):
    """Ids of the caller and of the caller's reports; empty without an employee."""
    employee = getattr(request.user, "employee_get", None)
    if employee is None:
        return []
    return [employee.pk, *get_subordinate_employee_ids(request)]


def visible_documents(request, queryset):
    """Limit a queryset of Document to the rows the caller may see."""
    if request.user.has_perm(VIEW_DOCUMENT):
        return queryset
    allowed = Q(employee_id__in=_own_people(request))
    if request.user.has_perm(VIEW_REQUEST):
        allowed |= Q(document_request_id__isnull=False)
    return queryset.filter(allowed)


def visible_document_requests(request, queryset):
    """Limit a queryset of DocumentRequest to those the caller may see: a request
    is shown to the people it is addressed to and to their managers."""
    if request.user.has_perm(VIEW_REQUEST) or request.user.has_perm(VIEW_DOCUMENT):
        return queryset
    addressed = queryset.model.objects.filter(
        employee_id__in=_own_people(request)
    ).values("pk")
    return queryset.filter(pk__in=addressed)
