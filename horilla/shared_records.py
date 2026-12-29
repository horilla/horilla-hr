"""
A record that other companies use is not deleted or taken over from one company.

Settings such as job roles, leave types and shifts belong to one company, to several,
or, without a company, to all of them. The delete permission somebody holds in one
company is not a permission to take such a record away from the others. Every page and
API route that deletes one of these records comes through ``refuse_shared_delete``, so
a new delete page needs no check of its own.

Saving such a record is allowed, but the other companies keep it: a form or an API call
that names only the caller's company adds or removes nothing for the others, and a
record of every company does not become the caller's own.

Outside a request (commands, scheduled jobs) and for superusers nothing changes. With
one company in the installation the caller may write for every company, so nothing
changes there either.
"""

from collections import defaultdict
from functools import wraps

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.db.models import Model, ProtectedError, QuerySet
from django.db.models.signals import m2m_changed, post_save, pre_save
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
        "helpdesk.departmentmanager",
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
# Records the system makes for certain people: the payout of a claim or a loan, an
# instalment, a payroll run. Without a company they go by these people. The mark
# ``only_show_under_employee`` is in no form and in no API call.
PEOPLE_FIELDS = {
    "payroll.allowance": (
        "specific_employees",
        "loanaccount__employee_id",
        "reimbursement__employee_id",
    ),
    "payroll.deduction": (
        "specific_employees",
        "loanaccount__employee_id",
        "payslip__employee_id",
    ),
    "payroll.payrollbatch": ("lines__employee_id", "payslips__employee_id"),
}
MADE_BY_THE_SYSTEM = "only_show_under_employee"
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
    if model._meta.auto_created:  # the links of a many-to-many field
        return False
    if hasattr(model, "instance_type"):  # the earlier versions of a record
        return False
    try:
        return model._meta.get_field("company_id").is_relation
    except FieldDoesNotExist:
        return False


def is_guarded(model):
    return has_own_company(model) or model._meta.label_lower in SHARED_THROUGH_PEOPLE


def _companies_for(user, model, action):
    """
    The companies whose rows of ``model`` this person may change or delete (``action``);
    None is all.

    With one company selected the page has asked for its rule there. A form then shows
    that company only, so saving counts for that one; deleting also counts for the
    others in which the permission is held. With all of them selected the page may have
    asked for all together, so only those count in which the permission is held; without
    the permission it was a role (a manager), and the page has asked for that.
    """
    held = companies_where_held(
        user, f"{model._meta.app_label}.{action}_{model._meta.model_name}"
    )
    working = writable_company_ids(user)
    if held is None or working is None:
        return None
    if all_my_companies(user):
        return held or working
    return working | held if action == "delete" else working


def _others_exist(companies):
    company = apps.get_model("base", "Company")
    return company._base_manager.exclude(pk__in=companies).exists()


def _companies_of(record):
    """The companies the record names itself, and those its manager reads it by (a job
    role goes by its job position)."""
    companies = record_company_ids(record)
    if has_own_company(type(record)):
        companies |= _named_companies(record)
    return companies


def _companies_of_its_people(record):
    """The companies of the people the system made this record for; empty when it is not
    such a record, or when that is not known for each of them."""
    label = record._meta.label_lower
    rows = type(record)._base_manager.filter(pk=record.pk).order_by()
    if hasattr(record, MADE_BY_THE_SYSTEM):
        rows = rows.filter(**{MADE_BY_THE_SYSTEM: True})
    companies = set()
    for path in PEOPLE_FIELDS.get(label, ()):
        companies |= set(
            rows.filter(**{f"{path}__isnull": False}).values_list(
                f"{path}__employee_work_info__company_id", flat=True
            )
        )
    return set() if None in companies else companies


def _named_companies(record):
    rows = type(record)._base_manager.filter(pk=record.pk).order_by()
    return set(rows.values_list("company_id", flat=True)) - {None}


def is_shared_with_others(user, record):
    """Would other companies lose ``record`` when this person deletes it?"""
    model = type(record)
    if user.is_superuser or not is_guarded(model):
        return False
    mine = _companies_for(user, model, "delete")
    if mine is None:
        return False
    companies = _companies_of(record)
    parent = PARENT_FIELDS.get(model._meta.label_lower)
    if not companies and parent:
        companies = _companies_of(getattr(record, parent))
    if not companies:
        companies = _companies_of_its_people(record)
    if companies:
        return not companies <= mine
    if model._meta.label_lower in NOT_SHARED_WITHOUT_COMPANY | SHARED_THROUGH_PEOPLE:
        return False
    # A record that went with another one is gone already, for every company.
    return _others_exist(mine) and model._base_manager.filter(pk=record.pk).exists()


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
        mine = _companies_for(user, model, "delete")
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


def _caller():
    """Whoever sent this request, when the rules of this module count for them."""
    user = getattr(getattr(_thread_locals, "request", None), "user", None)
    if user is None or not user.is_authenticated or user.is_superuser:
        return None
    return user


def refuse_shared_delete(model, records):
    """Raise when one of ``records``, about to be deleted in a request, is shared."""
    if not is_guarded(model):
        return
    user = _caller()
    if user is None:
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


def _with_company(record):
    """The records of this request that had a company, or were made in it: another
    company may be chosen for them."""
    request = _thread_locals.request
    if not hasattr(request, "_records_with_company"):
        request._records_with_company = set()
    return request._records_with_company, (record._meta.label_lower, record.pk)


def note_new_record(sender, instance, created, **kwargs):
    if created and _caller() is not None:
        known, key = _with_company(instance)
        known.add(key)


def keep_the_company(sender, instance, raw=False, update_fields=None, **kwargs):
    """For a record that names one company: it stays with a company that is not the
    caller's, and with all of them when it names none."""
    user = _caller()
    if user is None or raw or instance._state.adding or instance.pk is None:
        return
    if update_fields is not None and not {"company_id", "company_id_id"} & set(
        update_fields
    ):
        return
    stored = (
        sender._base_manager.filter(pk=instance.pk)
        .values_list("company_id", flat=True)
        .first()
    )
    if stored == instance.company_id_id:
        return
    mine = _companies_for(user, sender, "change")
    if mine is None or stored in mine:
        return
    if stored is None:
        known, key = _with_company(instance)
        people = _companies_of_its_people(instance)
        if (
            key in known
            or (people and people <= mine)
            or sender._meta.label_lower in NOT_SHARED_WITHOUT_COMPANY
            or not _others_exist(mine)
        ):
            return
    instance.company_id_id = stored


def keep_the_companies(sender, instance, action, reverse, pk_set, **kwargs):
    """The same for a record that names several companies."""
    user = _caller()
    if user is None or reverse or not action.startswith(("pre_", "post_")):
        return
    known, key = _with_company(instance)
    if action.startswith("pre_"):
        stored = _named_companies(instance)
        if stored:
            known.add(key)
        if action == "pre_clear":
            instance._cleared_companies = stored
        return
    mine = _companies_for(user, type(instance), "change")
    if mine is None:
        return
    if action == "post_add":
        if pk_set and key not in known and _others_exist(mine):
            instance.company_id.remove(*pk_set)
            known.discard(key)
        return
    lost = pk_set if action == "post_remove" else instance._cleared_companies
    if set(lost) - mine:
        instance.company_id.add(*set(lost) - mine)


def keep_the_people(sender, instance, action, reverse, pk_set, **kwargs):
    """A payout or an instalment stays with a person of another company, so that nobody
    makes it their own by changing the people."""
    user = _caller()
    if user is None or reverse or not getattr(instance, MADE_BY_THE_SYSTEM):
        return
    if action == "pre_clear":
        instance._cleared_people = set(
            instance.specific_employees.through._base_manager.filter(
                **{f"{instance._meta.model_name}_id": instance.pk}
            ).values_list("employee_id", flat=True)
        )
    if action not in ("post_remove", "post_clear"):
        return
    mine = _companies_for(user, type(instance), "change")
    if mine is None:
        return
    lost = pk_set if action == "post_remove" else instance._cleared_people
    people = apps.get_model("employee", "Employee")._base_manager.filter(pk__in=lost)
    stay = people.exclude(employee_work_info__company_id__in=mine)
    instance.specific_employees.add(*stay)


def connect():
    Model.delete = delete
    QuerySet.delete = queryset_delete
    for model in apps.get_models():
        if model._meta.proxy or not has_own_company(model):
            continue
        name = f"shared_records.{model._meta.label_lower}"
        field = model._meta.get_field("company_id")
        post_save.connect(note_new_record, sender=model, dispatch_uid=name)
        if field.many_to_many:
            m2m_changed.connect(
                keep_the_companies,
                sender=field.remote_field.through,
                dispatch_uid=name,
            )
        elif field.name == "company_id" and not field.primary_key:
            pre_save.connect(keep_the_company, sender=model, dispatch_uid=name)
        if model._meta.label_lower in PEOPLE_FIELDS and hasattr(
            model, "specific_employees"
        ):
            m2m_changed.connect(
                keep_the_people,
                sender=model.specific_employees.through,
                dispatch_uid=name,
            )
