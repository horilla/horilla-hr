"""
Which companies a permission counts in while "All my companies" is selected.

A role is given for one company. With one company selected that is all there is to it:
``has_perm`` answers for that company, and the managers return its rows. With "All my
companies" selected the rows of several companies are in reach, and ``has_perm``
answers for all of them together. These functions bring the two back together:

* a page that needs a permission works in the companies the caller holds it in
  (``work_where_held``, called by the permission decorators),
* a page about one record works in the company of that record (``work_in_company_of``,
  called by the decorators and mixins that load the record),
* a rule that mixes "everything with the permission, else the own people" asks for the
  record (``holds_permission_on``) or for the rows (``rows_with_permission``).

Nothing changes with one company selected, for superusers, for API requests (they work
in one company) and where roles are not kept per company.
"""

from contextlib import contextmanager

from django.core.exceptions import (
    FieldDoesNotExist,
    ObjectDoesNotExist,
    ValidationError,
)
from django.db.models import Model, Q
from django.utils.translation import gettext_lazy as _

from horilla.horilla_middlewares import (
    _thread_locals,
    current_company_id,
    current_company_ids,
    get_selected_company,
    set_selected_company,
)

_HELD_ATTR = "_permissions_by_company"


def all_my_companies(user):
    """Does ``user`` work with several companies at once in this request?"""
    from base.auth_backends import company_scoped_active

    return bool(
        user is not None
        and user.is_authenticated
        and not user.is_superuser
        and get_selected_company() == "all"
        and company_scoped_active()
    )


def companies_in_scope(user):
    """The ids of the companies whose rows this request reads, with "All my companies"."""
    from base.auth_backends import get_allowed_company_ids

    ids = current_company_ids.get()
    if ids is None:
        request = getattr(_thread_locals, "request", None)
        ids = getattr(request, "all_my_company_ids", None)
    return set(get_allowed_company_ids(user) if ids is None else ids)


def _held(user):
    from horilla.privilege import permissions_by_company

    request = getattr(_thread_locals, "request", None)
    known = getattr(request, _HELD_ATTR, None)
    if known is not None and known[0] == user.pk:
        return known[1]
    held = permissions_by_company(user)
    if request is not None:
        setattr(request, _HELD_ATTR, (user.pk, held))
    return held


def _holds_in(held, permission, company_id):
    return permission in held.get(company_id, held.get(None, ()))


def companies_with_permission(user, *permissions):
    """The companies in reach in which ``user`` holds at least one of ``permissions``."""
    held = _held(user)
    return {
        company_id
        for company_id in companies_in_scope(user)
        if any(_holds_in(held, permission, company_id) for permission in permissions)
    }


def _forget_permissions(user):
    """``has_perm`` keeps its answers on the user object; the companies changed."""
    user = getattr(user, "_wrapped", user)
    for name in ("_perm_cache", "_group_perm_cache"):
        user.__dict__.pop(name, None)


def work_where_held(user, *permissions):
    """
    For the rest of the request, leave out the companies in which the caller holds none
    of ``permissions``. Call it after ``has_perm`` said yes.
    """
    if not all_my_companies(user):
        return
    companies = companies_with_permission(user, *permissions)
    if companies != companies_in_scope(user):
        current_company_ids.set(sorted(companies))
        _forget_permissions(user)


def work_in_company_of(user, record):
    """
    For the rest of the request, work in the company ``record`` belongs to, as if it was
    the selected one. A record of no company or of several leaves the scope as it is.
    """
    if record is None or not all_my_companies(user):
        return
    companies = record_company_ids(record)
    if len(companies) == 1:
        set_selected_company(companies.pop())
        _forget_permissions(user)


@contextmanager
def scope_kept(user):
    """Go back to the companies of before when the block ends: for a page that puts
    several parts together, each with its own permission."""
    company, companies = current_company_id.get(), current_company_ids.get()
    try:
        yield
    finally:
        current_company_id.set(company)
        current_company_ids.set(companies)
        _forget_permissions(user)


def company_paths(model):
    """The ways from a row of ``model`` to its company; usually one, or none."""
    several = getattr(model._default_manager, "company_paths", None)
    if several:
        return tuple(several)
    path = company_path(model)
    return (path,) if path else ()


def company_path(model):
    """How to get from a row of ``model`` to its company, or None."""
    from base.horilla_company_manager import HorillaCompanyManager

    if model._meta.label_lower == "base.company":
        return "pk"
    for manager in model._meta.managers:
        if isinstance(manager, HorillaCompanyManager):
            return manager.get_company_filter_path()
    try:
        field = model._meta.get_field("company_id")
    except FieldDoesNotExist:
        return None
    return "company_id" if field.is_relation else None


def _follow(record, parts):
    """The companies at the end of a path, for a record that is not saved yet."""
    if record is None:
        return set()
    if not parts:
        return {record.pk} if isinstance(record, Model) else set()
    try:
        value = getattr(record, parts[0], None)
        if hasattr(value, "all"):
            found = set()
            for item in value.all():
                found |= _follow(item, parts[1:])
            return found
    except (ObjectDoesNotExist, ValueError):  # a many-to-many needs a saved record
        return set()
    return _follow(value, parts[1:])


def record_company_ids(record):
    """The ids of the companies ``record`` belongs to; empty when it has none."""
    found = set()
    for path in company_paths(type(record)):
        if path == "pk":
            found.add(record.pk)
        elif record.pk is None or record._state.adding:
            found |= _follow(record, path.split("__"))
        else:
            rows = type(record)._base_manager.filter(pk=record.pk)
            found |= set(rows.order_by().values_list(path, flat=True))
    return found - {None}


def holds_permission_on(user, permission, record):
    """
    ``has_perm``, asked for the company of ``record``. A record of several companies
    counts when the permission is held in one of them; a record of no company is shown
    in every company and handled from each.
    """
    if not user.has_perm(permission):
        return False
    if record is not None and record._meta.label_lower == "base.company":
        return _holds_on_company(user, permission, record)
    if record is None or not all_my_companies(user):
        return True
    companies = record_company_ids(record)
    held = _held(user)
    return not companies or any(
        _holds_in(held, permission, company_id) for company_id in companies
    )


def companies_where_held(user, permission):
    """
    The ids of the companies in which ``user`` holds ``permission``, whichever one is
    selected. None means every company: for a superuser, and where roles are not kept
    per company.
    """
    from base.auth_backends import company_scoped_active, get_allowed_company_ids

    if user.is_superuser or not company_scoped_active():
        return None
    held = _held(user)
    return {
        company_id
        for company_id in get_allowed_company_ids(user)
        if _holds_in(held, permission, company_id)
    }


def company_records(user, permission="base.view_company"):
    """The company records ``user`` may open with ``permission``."""
    from base.models import Company

    ids = companies_where_held(user, permission)
    return Company.objects.all() if ids is None else Company.objects.filter(pk__in=ids)


def _holds_on_company(user, permission, company):
    """
    The company record itself: who works in several companies changes the ones the
    permission is held in. Creating and deleting a company is for superusers.
    """
    if user.is_superuser:
        return True
    if not permission.startswith(("base.view_", "base.change_")):
        return False
    ids = companies_where_held(user, permission)
    return ids is None or company.pk in ids


def rows_of_companies(queryset, company_ids):
    """The rows of ``queryset`` that belong to one of the companies, or to none."""
    model = queryset.model
    for path in company_paths(model):
        rows = model._base_manager.filter(
            Q(**{f"{path}__in": list(company_ids)}) | Q(**{f"{path}__isnull": True})
        )
        queryset = queryset.filter(pk__in=rows.order_by().values("pk"))
    return queryset


def rows_with_permission(user, queryset, *permissions):
    """
    The rows of ``queryset`` the caller has through one of ``permissions``: all of them,
    none of them, or those of the companies it is held in.
    """
    if not any(user.has_perm(permission) for permission in permissions):
        return queryset.none()
    if not all_my_companies(user):
        return queryset
    companies = companies_with_permission(user, *permissions)
    if companies == companies_in_scope(user):
        return queryset
    return rows_of_companies(queryset, companies)


def joined_rows(queryset, *parts):
    """The rows of ``queryset`` that are in one of ``parts``."""
    wanted = Q(pk__in=[])
    for part in parts:
        wanted |= Q(pk__in=part.order_by().values("pk"))
    return queryset.filter(wanted)


def holds_everywhere(user, *permissions):
    """One of ``permissions`` is held in every company whose rows are in reach."""
    if not any(user.has_perm(permission) for permission in permissions):
        return False
    return not all_my_companies(user) or companies_with_permission(
        user, *permissions
    ) == companies_in_scope(user)


def _company_id(value):
    value = getattr(value, "pk", value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def writable_company_ids(user):
    """
    The companies this person may write records for in this request: the selected one,
    or with "All my companies" each of them. None means every company, for a superuser
    who has not selected one.
    """
    from base.auth_backends import company_scoped_active, get_allowed_company_ids

    selected = get_selected_company()
    if selected and selected != "all":
        return {_company_id(selected)}
    if user.is_superuser:
        return None
    if selected == "all" and company_scoped_active():
        return companies_in_scope(user)
    if selected == "all":
        return None
    return set(get_allowed_company_ids(user))


def may_write_company(user, company):
    """May this person save a record for ``company``? No company at all means "for
    every company": for a superuser, and for whoever may write for each of them (with
    one company in the installation that is everybody who may write)."""
    from base.models import Company

    companies = writable_company_ids(user)
    if companies is None:
        return True
    if company is None:
        if user.is_superuser:
            return True
        return not Company._base_manager.exclude(pk__in=companies).exists()
    return _company_id(company) in companies


def may_write_record(user, record):
    """May this person change or delete ``record``, which can belong to several
    companies, or to none and so to all of them?"""
    companies = record_company_ids(record) or {None}
    return all(may_write_company(user, company) for company in companies)


def rows_in_company(queryset, company, path="company_id", shared=False):
    """The rows of ``company``, or without one those of every company the caller may
    write for: for a page that reads with the unscoped manager. ``shared`` adds the rows
    that belong to no company."""
    if company is not None:
        wanted = Q(**{path: company})
    else:
        user = getattr(getattr(_thread_locals, "request", None), "user", None)
        ids = writable_company_ids(user) if user is not None else None
        if ids is None:
            return queryset
        wanted = Q(**{f"{path}__in": ids})
    if shared:
        wanted |= Q(**{f"{path}__isnull": True})
    return queryset.filter(wanted)


def companies_to_choose(user=None):
    """The companies a form offers to the caller: the ones a record may be saved for."""
    from base.models import Company

    if user is None:
        user = getattr(getattr(_thread_locals, "request", None), "user", None)
    if user is None or not user.is_authenticated:
        return Company.objects.all()
    ids = writable_company_ids(user)
    return Company.objects.all() if ids is None else Company.objects.filter(pk__in=ids)


def own_companies(user, queryset):
    """The companies of ``queryset`` the caller works in or has a role in."""
    from base.auth_backends import company_scoped_active, get_allowed_company_ids

    if user.is_superuser or not company_scoped_active():
        return queryset
    return queryset.filter(pk__in=get_allowed_company_ids(user))


def other_companies(record, user=None):
    """The companies of a saved ``record`` that the caller may not write for. A form does
    not show them, so it must not take the record away from them either."""
    if user is None:
        user = getattr(getattr(_thread_locals, "request", None), "user", None)
    if user is None or not user.is_authenticated or record.pk is None:
        return set()
    return {c for c in record_company_ids(record) if not may_write_company(user, c)}


class CompanyChoiceMixin:
    """
    For the form of a record that counts for one company, for several, or without a
    company for all of them. Offers the companies the caller may save for; "all
    companies" only to whoever may save for each. Put it before the form class.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.limit_companies()

    def limit_companies(self):
        user = self._caller()
        if user is None or "company_id" not in self.fields:
            return
        field = self.fields["company_id"]
        field.queryset = companies_to_choose(user)
        if not may_write_company(user, None):
            field.required = True
            field.empty_label = None

    @staticmethod
    def _caller():
        user = getattr(getattr(_thread_locals, "request", None), "user", None)
        return user if user is not None and user.is_authenticated else None

    def clean(self):
        cleaned = super().clean()
        user = self._caller()
        if user is not None and self.instance.pk:
            if not may_write_record(user, self.instance):
                raise ValidationError(_("This is used by other companies as well."))
        return cleaned


def rows_or_own(user, queryset, own, *permissions):
    """
    For the rule "everything with the permission, else the own ones": all of
    ``queryset`` where one of ``permissions`` is held, and from the other companies the
    rows of ``own``.
    """
    if holds_everywhere(user, *permissions):
        return queryset
    if not any(user.has_perm(permission) for permission in permissions):
        return own
    return joined_rows(
        queryset, rows_with_permission(user, queryset, *permissions), own
    )
