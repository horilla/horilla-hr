"""
The permission for the action, not for the page.

A signed-in user who sends a form needs ``add_<model>`` to create a record
and ``change_<model>`` to edit one. That is the default for every form built
on the shared form classes and for every ``HorillaFormView``.

A view may declare another rule, and a declared rule wins:

* a permission of another kind or of another model
  (``permission_required("payroll.change_contract")``),
* a role rule (the reporting manager, the owner of the record, a stage or
  project manager): the decorators named in ``ROLE_RULES`` and the mixins
  ``AddOrChangePermissionMixin``, ``RecordAccessMixin``, ``EmployeeScopeMixin``,
* a rule the view applies in its own code: ``write_rule = "..."`` on a class,
  ``@own_write_rule("...")`` on a function, or ``declare_write_rule(request,
  "...")`` after the check.

Two declarations never count, so the default applies with them:

* a ``view_`` permission. Reading a record is not a reason to write it.
* ``add_<model>`` of the form's own model on an edit. Adding is not changing.
  A role rule that names it (``manager_can_enter("pms.add_period")``) counts on
  an edit when the role lets the caller in without that permission.

The rule covers people signed in to the web pages. A page that is open
without a login (a job application) and the REST API, which declares its
permissions on its own classes, are outside it.
"""

import copy
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _

from horilla.company_scope import holds_permission_on, other_companies, work_where_held

WRITE_METHODS = ("POST", "PUT", "PATCH")

# Decorators that test permissions and nothing else.
PERMISSION_RULES = frozenset(
    {
        "permission_required",
        "any_permission_required",
    }
)

# Decorators that also let a role in: a manager, an owner, a member.
# A decorator that is not named here is not a write rule. Add a new one here.
ROLE_RULES = frozenset(
    {
        "all_manager_can_enter",
        "allocation_manager_can_enter",
        "any_manager_can_enter",
        "delete_permission",
        "duplicate_permission",
        "enter_if_accessible",
        "is_projectmanager_or_member_or_perms",
        "is_recruitment_manager",
        "leave_allocation_change_permission",
        "leave_allocation_delete_permission",
        "leave_allocation_reject_permission",
        "manager_can_enter",
        "meeting_manager_can_enter",
        "offboarding_manager_can_enter",
        "offboarding_or_stage_manager_can_enter",
        "owner_can_enter",
        "pms_manager_can_enter",
        "pms_owner_and_manager_can_enter",
        "project_delete_permission",
        "project_stage_delete_permission",
        "project_stage_update_permission",
        "project_update_permission",
        "recruitment_manager_can_enter",
        "report_manager_can_enter",
        "scoped_manager_can_enter",
        "shift_request_change_permission",
        "stage_manager_can_enter",
        "superuser_required",
        "task_delete_permission",
        "task_update_permission",
        "ticket_owner_can_enter",
        "work_type_request_change_permission",
    }
)

_RULES_ATTR = "_declared_write_rules"


def _current_request():
    from horilla.horilla_middlewares import _thread_locals

    return getattr(_thread_locals, "request", None)


def _named_permissions(args, kwargs):
    """The permission names a decorator was given: 'app.codename' strings."""
    found = []
    candidates = list(args) + [kwargs.get("perm"), kwargs.get("perms")]
    for value in candidates:
        values = value if isinstance(value, (list, tuple, set)) else [value]
        for item in values:
            if isinstance(item, str) and item.count(".") == 1 and " " not in item:
                found.append(item)
    return tuple(found)


def declare_write_rule(request, name, perms=(), passes_without=None):
    """
    Note on the request that the rule ``name`` let the caller in.
    ``passes_without(permission)`` asks a role rule again for a caller who does
    not hold that permission.
    """
    if request is None:
        return
    rules = getattr(request, _RULES_ATTR, None)
    if rules is None:
        rules = []
        setattr(request, _RULES_ATTR, rules)
    rules.append((name, tuple(perms), passes_without))


def declared_write_rules(request):
    return list(getattr(request, _RULES_ATTR, None) or [])


class _NoMessages:
    def add(self, *args, **kwargs):
        pass


def _asks_again(request, decorator, args, kwargs, view_args, view_kwargs):
    """
    A function of a permission name: does ``decorator`` let the caller of
    ``request`` in when that permission is taken away?
    """

    def passes_without(permission):
        reached = []

        def view(*_args, **_kwargs):
            reached.append(True)

        user = request.user
        stand_in = copy.copy(getattr(user, "_wrapped", user))
        stand_in.has_perm = lambda perm, obj=None: (
            perm != permission and user.has_perm(perm, obj)
        )
        shown = getattr(request, "_messages", None)
        request.user, request._messages = stand_in, _NoMessages()
        try:
            decorator(view, *args, **(kwargs or {}))(*view_args, **view_kwargs)
        finally:
            request.user, request._messages = user, shown
        return bool(reached)

    return passes_without


def rule_passed(function, decorator, args=(), kwargs=None):
    """
    Wrap the view a rule decorator guards, so that the rule is noted when the
    decorator lets the caller through. Decorators that are not rules get the
    view back unchanged. ``decorator`` is the decorator or only its name.
    """
    name = decorator if isinstance(decorator, str) else decorator.__name__
    if name not in PERMISSION_RULES and name not in ROLE_RULES:
        return function
    perms = _named_permissions(args, kwargs or {})

    @wraps(function)
    def passed(*view_args, **view_kwargs):
        request = next(
            (arg for arg in view_args[:2] if isinstance(arg, HttpRequest)),
            None,
        )
        request = request or _current_request()
        passes_without = None
        if name in ROLE_RULES and request is not None and callable(decorator):
            passes_without = _asks_again(
                request, decorator, args, kwargs, view_args, view_kwargs
            )
        declare_write_rule(request, name, perms, passes_without)
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            held = [perm for perm in perms if user.has_perm(perm)]
            if held:
                work_where_held(user, *held)
        return function(*view_args, **view_kwargs)

    return passed


def own_write_rule(reason):
    """
    For a function view that applies its own rule in its code (the owner of
    the record, a member of the project). ``reason`` names that rule.
    """

    def decorator(function):
        @wraps(function)
        def wrapped(request, *args, **kwargs):
            declare_write_rule(request, f"own rule: {reason}")
            return function(request, *args, **kwargs)

        return wrapped

    return decorator


def _is_api_request(request):
    match = getattr(request, "resolver_match", None)
    view_class = getattr(getattr(match, "func", None), "cls", None)
    if view_class is None:
        return False
    from rest_framework.views import APIView

    return isinstance(view_class, type) and issubclass(view_class, APIView)


def is_guarded_write(request):
    """A signed-in person sends data to a web page."""
    if request is None or request.method not in WRITE_METHODS:
        return False
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return False
    return not _is_api_request(request)


def default_permission(model, instance=None):
    action = "change" if instance is not None and instance.pk else "add"
    return f"{model._meta.app_label}.{action}_{model._meta.model_name}"


def _counts(user, rule, model, instance):
    """Whether a declared rule that let the caller in is a rule for this write."""
    name, perms, passes_without = rule
    editing = bool(instance is not None and instance.pk)
    own_add = f"{model._meta.app_label}.add_{model._meta.model_name}"
    if name in PERMISSION_RULES:
        for perm in perms:
            codename = perm.split(".", 1)[1]
            if codename.startswith("view_"):
                continue
            if editing and perm == own_add:
                continue
            if holds_permission_on(user, perm, instance):
                return True
        return False
    if perms and all(perm.split(".", 1)[1].startswith("view_") for perm in perms):
        return False
    if editing and own_add in perms and user.has_perm(own_add):
        return passes_without is not None and passes_without(own_add)
    return True


def form_write_allowed(request, model, instance=None):
    """
    May the caller of ``request`` save a form of ``model``? Call it only when
    ``is_guarded_write(request)``. The permission counts in the company of the
    record.
    """
    user = request.user
    if holds_permission_on(user, default_permission(model, instance), instance):
        return True
    return any(
        _counts(user, rule, model, instance) for rule in declared_write_rules(request)
    )


def refuse_unpermitted_write(form):
    """Called by the shared form classes before a sent form is checked or saved."""
    if not form.is_bound:
        return
    request = _current_request()
    if not is_guarded_write(request):
        return
    model = form._meta.model
    if model is None:
        return
    if not form_write_allowed(request, model, getattr(form, "instance", None)):
        raise PermissionDenied(_("You don't have permission."))


class WriteRuleFormMixin:
    """Put first in the bases of a shared model form class."""

    def is_valid(self):
        refuse_unpermitted_write(self)
        return super().is_valid()

    def save(self, *args, **kwargs):
        refuse_unpermitted_write(self)
        return super().save(*args, **kwargs)

    def _save_m2m(self):
        """A record of several companies stays with the ones the caller cannot see."""
        name = "company_id"
        several = (
            name in self.cleaned_data
            and self._meta.model._meta.get_field(name).many_to_many
        )
        kept = other_companies(self.instance) if several else ()
        super()._save_m2m()
        if kept:
            getattr(self.instance, name).add(*kept)
