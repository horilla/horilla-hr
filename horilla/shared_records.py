"""
A record that other companies use is not deleted from one company.

Settings such as job roles, leave types and shifts belong to one company, to several,
or, without a company, to all of them. The delete permission somebody holds in one
company is not a permission to take such a record away from the others. Every page and
API route that deletes one of these records comes through ``refuse_shared_delete``, so
a new delete page needs no check of its own.

Outside a request (commands, scheduled jobs) and for superusers nothing changes. With
one company in the installation the caller may write for every company, so nothing
changes there either.
"""

from collections import defaultdict
from functools import wraps

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.db.models import Model, ProtectedError, QuerySet
from django.utils.translation import gettext_lazy as _

from horilla.company_scope import (
    all_my_companies,
    companies_where_held,
    company_paths,
    record_company_ids,
    writable_company_ids,
)
from horilla.horilla_middlewares import _thread_locals

# Without a company these belong to a person or to nobody, not to every company.
NOT_SHARED_WITHOUT_COMPANY = frozenset(
    {
        "base.dynamicpagination",
        "base.emaillog",
        "base.setupchecklistdismissal",
        "employee.employeeworkinformation",
        "master_import.importjob",
        "report.reportfavorite",
        "report.reportfilterpreset",
        "report.reportrunlog",
        "report.reportsavedview",
        "report.reportsubscription",
        "report.reporttemplate",
    }
)
# Used by the people assigned to them, so they belong to the companies of these people.
SHARED_THROUGH_PEOPLE = frozenset({"base.rotatingshift", "base.rotatingworktype"})
# Without a company of its own, such a record goes by the record it belongs to.
PARENT_FIELDS = {"base.employeeshiftschedule": "shift_id"}
ROWS_PER_QUERY = 500


class SharedRecordError(ProtectedError):
    """The record stays: other companies use it. Pages that already handle a record in
    use handle this one the same way."""

    def __init__(self, record):
        self.message = refusal_message(record)
        super().__init__(self.message, {record})

    def __str__(self):
        return str(self.message)


def refusal_message(record):
    return _("%(record)s is used by other companies as well.") % {"record": record}


def has_own_company(model):
    """Does ``model`` name its company itself, not through a person or a parent?"""
    try:
        return model._meta.get_field("company_id").is_relation
    except FieldDoesNotExist:
        return False


def is_guarded(model):
    return has_own_company(model) or model._meta.label_lower in SHARED_THROUGH_PEOPLE


def _companies_to_delete_in(user, model):
    """
    The companies whose rows of ``model`` this person may delete; None is all. With one
    company selected the page has asked for its rule there. With all of them selected it
    may have asked for all together, so only those count in which the permission is held;
    without the permission it was a role (a manager), and the page has asked for that.
    """
    held = companies_where_held(
        user, f"{model._meta.app_label}.delete_{model._meta.model_name}"
    )
    working = writable_company_ids(user)
    if held is None or working is None:
        return None
    if all_my_companies(user):
        return held or working
    return working | held


def _companies_of(record):
    """The companies the record names itself, and those its manager reads it by (a job
    role goes by its job position)."""
    companies = record_company_ids(record)
    if has_own_company(type(record)):
        rows = type(record)._base_manager.filter(pk=record.pk).order_by()
        companies |= set(rows.values_list("company_id", flat=True))
    return companies - {None}


def is_shared_with_others(user, record):
    """Would other companies lose ``record`` when this person deletes it?"""
    model = type(record)
    if user.is_superuser or not is_guarded(model):
        return False
    mine = _companies_to_delete_in(user, model)
    if mine is None:
        return False
    companies = _companies_of(record)
    parent = PARENT_FIELDS.get(model._meta.label_lower)
    if not companies and parent:
        companies = _companies_of(getattr(record, parent))
    if companies:
        return not companies <= mine
    if model._meta.label_lower in NOT_SHARED_WITHOUT_COMPANY | SHARED_THROUGH_PEOPLE:
        return False
    company = apps.get_model("base", "Company")
    return company._base_manager.exclude(pk__in=mine).exists()


def row_of_another_company(user, records):
    """One of ``records`` that belongs to a company in which this person may not delete,
    or None. For the records that would go together with another one."""
    if user.is_superuser:
        return None
    by_model = defaultdict(dict)
    for record in records:
        if not record._meta.auto_created:  # the links of a many-to-many field
            by_model[type(record)][record.pk] = record
    for model, rows in by_model.items():
        mine = _companies_to_delete_in(user, model)
        if mine is None:
            return None
        keys = list(rows)
        for path in company_paths(model):
            for start in range(0, len(keys), ROWS_PER_QUERY):
                found = (
                    model._base_manager.filter(
                        pk__in=keys[start : start + ROWS_PER_QUERY]
                    )
                    .exclude(**{f"{path}__isnull": True})
                    .order_by()
                    .values_list("pk", path)
                )
                for pk, company_id in found:
                    if company_id not in mine:
                        return rows[pk]
    return None


def refuse_shared_delete(model, records):
    """Raise when one of ``records``, about to be deleted in a request, is shared."""
    if not is_guarded(model):
        return
    user = getattr(getattr(_thread_locals, "request", None), "user", None)
    if user is None or not user.is_authenticated or user.is_superuser:
        return
    for record in records:
        if is_shared_with_others(user, record):
            raise SharedRecordError(record)


_model_delete = Model.delete
_queryset_delete = QuerySet.delete


# Asked before Django starts to delete, like Django's own check for records in use, so
# that a page which handles the refusal can go on with its transaction.
@wraps(_model_delete)
def delete(self, *args, **kwargs):
    refuse_shared_delete(type(self), [self])
    return _model_delete(self, *args, **kwargs)


@wraps(_queryset_delete)
def queryset_delete(self):
    refuse_shared_delete(self.model, self._chain() if is_guarded(self.model) else ())
    return _queryset_delete(self)


def connect():
    Model.delete = delete
    QuerySet.delete = queryset_delete
