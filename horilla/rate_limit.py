"""
Counters for attempts: wrong sign-in codes, password reset requests and the
like.

They live in Django's cache, so that every worker process sees one number.
That holds with a shared cache (Redis, set with REDIS_URL). With Django's
default cache each process keeps its own numbers and forgets them at a
restart: a limit of five is then five per process. Horilla still starts, and
says so in the log.
"""

import logging

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

PER_PROCESS_CACHES = (
    "django.core.cache.backends.locmem.LocMemCache",
    "django.core.cache.backends.dummy.DummyCache",
)


def within_limit(key, limit, seconds):
    """Count one attempt under `key`; False once more than `limit` were made
    within `seconds`."""
    cache.add(key, 0, seconds)
    try:
        count = cache.incr(key)
    except ValueError:  # expired between the two calls
        cache.set(key, 1, seconds)
        count = 1
    return count <= limit


def per_process_cache_warning():
    """What to tell the administrator, or None when there is nothing to tell."""
    if not getattr(settings, "IS_PRODUCTION", False):
        return None
    backend = settings.CACHES.get("default", {}).get("BACKEND", "")
    if backend not in PER_PROCESS_CACHES:
        return None
    return (
        "No shared cache is configured (REDIS_URL is not set). The limits on "
        "wrong sign-in codes, candidate sign-in, password reset requests, "
        "survey links and API calls are counted by each worker process on its "
        "own and are forgotten at a restart, so they are weaker than their "
        "numbers say. Set REDIS_URL to count them in one place."
    )


def warn_about_per_process_cache():
    message = per_process_cache_warning()
    if message:
        logger.warning(message)
