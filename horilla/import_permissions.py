"""Which records a user may write through an import.

One sheet can fill several kinds of record: a person, their work information,
their bank account, their contract. The permission that opens the import page is
about one of them only, so each group of columns is held to the add or change
permission of the model it is written to, the same as on the normal screens.
"""

from functools import wraps

from django.apps import apps
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _

from base.auth_backends import company_scoped_active
from base.methods import get_session_company

# What an import may do to the records of a model, by the import's mode.
MODE_ACTIONS = {
    "create": ("add",),
    "update": ("change",),
    "both": ("add", "change"),
}


def may_import(user, model, mode="create"):
    """May ``user`` write ``model`` ("app.model" or a class) in this import mode?"""
    if isinstance(model, str):
        model = apps.get_model(model)
    opts = model._meta
    return user is not None and all(
        user.has_perm(f"{opts.app_label}.{action}_{opts.model_name}")
        for action in MODE_ACTIONS[mode]
    )


def require_import(user, model, mode="create"):
    """Asked again where an import writes, for rows that were not checked before."""
    if not may_import(user, model, mode):
        raise PermissionDenied(
            _("You don't have permission to import %(records)s.")
            % {"records": model._meta.verbose_name_plural}
        )


def must_select_company(request):
    """
    Whether ``request.user`` has to select one company before importing people.

    With "All my companies" selected a permission held in any of them counts, and
    an import reaches every company. Only a superuser may do that.
    """
    return (
        company_scoped_active()
        and not request.user.is_superuser
        and get_session_company(request) is None
    )


def select_company_message():
    return _("Select one company at the top of the page before you import.")


def one_company_required(url_name):
    """Send an import that needs one selected company back to ``url_name``."""

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not (request.user.is_authenticated and must_select_company(request)):
                return view(request, *args, **kwargs)
            message = select_company_message()
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                answer = {"ok": False, "error": message, "url": reverse(url_name)}
                return JsonResponse(answer, status=400)
            messages.error(request, message)
            return redirect(url_name)

        return wrapped

    return decorator


def refused_columns_message(columns):
    """What the person importing is told, with the columns by name."""
    return _("You don't have permission to import these columns: %(columns)s.") % {
        "columns": ", ".join(str(column) for column in columns)
    }


def refused_record_message(model, name):
    """A cell names a record that does not exist, and the user may not add it."""
    return _(
        "%(kind)s '%(name)s' does not exist, and you don't have permission to add it."
    ) % {"kind": str(model._meta.verbose_name).capitalize(), "name": name}
