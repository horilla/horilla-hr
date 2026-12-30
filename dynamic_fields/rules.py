"""Which models may get a dynamic field, and which forms show it."""

from django.conf import settings

from dynamic_fields.df_not_allowed_models import DF_NOT_ALLOWED_MODELS
from horilla.field_paths import DENIED_MODELS
from horilla.horilla_middlewares import _thread_locals


def may_have_fields(model):
    """
    A record model of the apps in DYNAMIC_FIELD_APPS. Never a login, a session
    or a model with the settings and secrets of a connection.
    """
    meta = model._meta
    return (
        meta.app_label in settings.DYNAMIC_FIELD_APPS
        and meta.managed
        and not meta.proxy
        and meta.label_lower not in DENIED_MODELS
        and model not in DF_NOT_ALLOWED_MODELS
    )


def form_shows_fields(form):
    """
    A form of the whole record shows the dynamic fields. A form that lists its
    fields shows only those, unless it says ``dynamic_fields = True``.
    """
    chosen = getattr(form, "dynamic_fields", None)
    return form._meta.fields is None if chosen is None else bool(chosen)


def is_own_personnel_record(form):
    """
    Whether somebody without the change permission has the own personnel record
    open: a dynamic field there is kept by HR and shown read-only.
    """
    request = getattr(_thread_locals, "request", None)
    user = getattr(request, "user", None)
    meta = form._meta.model._meta
    if user is None or meta.app_label != "employee" or not form.instance.pk:
        return False
    employee = getattr(form.instance, "employee_id", None) or form.instance
    if getattr(employee, "employee_user_id_id", None) != user.pk:
        return False
    return not user.has_perm(f"employee.change_{meta.model_name}")
