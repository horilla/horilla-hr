"""
Shared cache for the settings the context processors read on every render.

Used only with Redis (REDIS_URL). The default LocMem cache is private to each
gunicorn worker, so a change saved in one worker would stay invisible in the
others; without Redis every value is read from the database as before.
"""

import uuid
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.db import transaction

from horilla.horilla_middlewares import _thread_locals, get_selected_company

GENERATION_KEY = "context-settings-generation"
# Signals clear the cache; this only bounds writes that send none (raw SQL, bulk_create).
TIMEOUT = 300

CACHED_MODELS = frozenset(
    {
        "attendance.attendancegeneralsetting",
        "base.biometricattendance",
        "base.company",
        "base.companylanguagesetting",
        "base.defaultexportpermission",
        "base.tracklatecomeearlyout",
        "employee.employeegeneralsetting",
        "employee.profileeditfeature",
        "offboarding.offboardinggeneralsetting",
        "payroll.payrollgeneralsetting",
    }
)


def _entry(request):
    """This request's (cache key, values) for the company scope it is reading."""
    # Everything the company manager filters on, so no company sees another's values.
    scope = repr(
        (
            request.session.get("selected_company"),
            get_selected_company(),
            getattr(request, "all_my_company_ids", None),
            getattr(request, "allowed_company_ids", None),
        )
    )
    entries = request.__dict__.setdefault("_settings_cache", {})
    if scope not in entries:
        generation = cache.get(GENERATION_KEY)
        if generation is None:
            generation = cache.get_or_set(GENERATION_KEY, uuid.uuid4().hex, None)
        digest = uuid.uuid5(uuid.NAMESPACE_OID, scope).hex
        key = f"context-settings:{generation}:{digest}"
        entries[scope] = (key, cache.get(key) or {})
    return entries[scope]


def cached_setting(request, name, resolve):
    """
    ``resolve()``, remembered across requests until one of CACHED_MODELS changes.

    ``resolve`` must return plain values that depend only on the company scope,
    never on the user.
    """
    if (
        not settings.REDIS_URL
        or getattr(request, "session", None) is None
        or getattr(request, "_settings_changed", False)
    ):
        return resolve()
    key, values = _entry(request)
    if name not in values:
        values[name] = resolve()
        cache.set(key, values, TIMEOUT)
    return values[name]


def cached_context(processor):
    """Cache a context processor whose whole result depends only on the company scope."""

    @wraps(processor)
    def wrapper(request):
        return cached_setting(
            request, processor.__qualname__, lambda: processor(request)
        )

    return wrapper


def _new_generation():
    cache.set(GENERATION_KEY, uuid.uuid4().hex, None)


def forget_cached_settings(sender, **kwargs):
    """Drop every cached value when a model behind them is written."""
    if not settings.REDIS_URL or sender._meta.label_lower not in CACHED_MODELS:
        return
    # The writing request reads the database from here on: its change may not be
    # committed yet, so it must neither see old values nor share new ones.
    request = _thread_locals.request
    if request is not None:
        request._settings_changed = True
    transaction.on_commit(_new_generation)
