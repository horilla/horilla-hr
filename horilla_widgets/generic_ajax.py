"""
generic_ajax.py

Generic, reusable building block for AJAX-backed select widgets (see
horilla_widgets.widgets.select_widgets.HorillaAjaxSelectWidget). An app view
scopes/permission-checks its own queryset as usual, then hands it to
build_ajax_choices_response() to get back a Select2-format JSON response --
so every field's search endpoint stays a few lines of app-specific code
(the scoping/permission part, which genuinely differs per field) without
re-implementing search/pagination/response-shape each time.
"""

from django.core import signing
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse

DEFAULT_PAGE_SIZE = 20
QUERYSET_TOKEN_SALT = "horilla_widgets.picker.queryset"
QUERYSET_TOKEN_MAX_AGE = 60 * 60 * 24
# Above this many id runs a picker token is rebuilt as a plain id list.
MAX_RANGE_CONDITIONS = 50

# Populated only from FilterSet class bodies at import time (see
# horilla.filters.HorillaFilterSet.ajax_fields / __init_subclass__), never
# from client input -- horilla_widgets.views.ajax_select_choices looks up
# a client-supplied "key" here, so a key that was never registered here
# simply can't resolve to a queryset, regardless of what a client sends.
_AJAX_FIELD_REGISTRY = {}


def register_ajax_field(key, queryset_fn, display_fn, search_fields, permission=None):
    """
    Registers one AJAX-searchable field for the generic ajax_select_choices
    endpoint to serve.

    - key: unique across the whole app; what the client's ajax_url embeds
      and the endpoint looks this registry up by.
    - queryset_fn: callable(request) -> queryset, called per-request (not
      cached) so it can apply request-time scoping (company, permission-
      filtered subordinates, etc.) the same way any other view would.
    - display_fn / search_fields: forwarded to build_ajax_choices_response.
    - permission: an "app_label.codename" string checked via
      request.user.has_perm before the search runs; None means any
      authenticated user (the endpoint itself still requires login).
    """
    _AJAX_FIELD_REGISTRY[key] = {
        "queryset_fn": queryset_fn,
        "display_fn": display_fn,
        "search_fields": search_fields,
        "permission": permission,
    }


def get_ajax_field_config(key):
    """Returns the registered config dict for `key`, or None if unregistered."""
    return _AJAX_FIELD_REGISTRY.get(key)


def build_ajax_choices_response(
    request, queryset, display_fn, search_fields=None, page_size=DEFAULT_PAGE_SIZE
):
    """
    Build a Select2-format JSON response for an AJAX-backed select field.

    - queryset: already permission/company scoped by the caller.
    - display_fn: callable(instance) -> str, the label shown to the user.
    - search_fields: ORM lookup paths (e.g. "department") to icontains
      against the "q" query param. Skipped (no filtering) if falsy.
    - page_size: results per page; "page" query param drives pagination.
    """
    query = request.GET.get("q", "").strip()
    try:
        page_number = int(request.GET.get("page") or 1)
    except ValueError:
        page_number = 1

    if query and search_fields:
        term_filter = Q()
        for field in search_fields:
            term_filter |= Q(**{f"{field}__icontains": query})
        queryset = queryset.filter(term_filter)

    if not queryset.query.order_by:
        queryset = queryset.order_by("pk")
    paginator = Paginator(queryset.distinct(), page_size)
    page = paginator.get_page(page_number)

    return JsonResponse(
        {
            "results": [{"id": obj.pk, "text": display_fn(obj)} for obj in page],
            "pagination": {"more": page.has_next()},
        }
    )


def _id_runs(ids):
    """Sorted integer ids as ``[first, last]`` runs, so a long id list stays small."""
    runs = []
    for value in sorted(set(ids)):
        if runs and value == runs[-1][1] + 1:
            runs[-1][1] = value
        else:
            runs.append([value, value])
    return runs


def _current_user_pk():
    from horilla.horilla_middlewares import _thread_locals

    request = getattr(_thread_locals, "request", None)
    user = getattr(request, "user", None)
    return user.pk if user is not None and user.is_authenticated else None


def dump_queryset(queryset, user_pk=None):
    """
    Return a signed token naming the rows of ``queryset``.

    The token is plain JSON (model label, the rows' ids as runs, and the user the
    page was drawn for), never a serialized query object: loading it must not be
    able to run code even for someone who can sign tokens.
    """
    model = queryset.model
    pks = list(queryset.values_list("pk", flat=True))
    if all(isinstance(pk, int) for pk in pks):
        rows = {"r": _id_runs(pks)}
    else:
        rows = {"i": [str(pk) for pk in pks]}
    payload = {
        "v": 2,
        "m": model._meta.label_lower,
        "u": user_pk if user_pk is not None else _current_user_pk(),
        **rows,
    }
    return signing.dumps(payload, salt=QUERYSET_TOKEN_SALT, compress=True)


def load_queryset(token, user=None):
    """
    Rebuild the queryset from ``token``; raise ValueError when it is unusable.

    A token drawn for one user is refused for another. Tokens in the older
    format are refused: the page only has to be reloaded.
    """
    from django.apps import apps

    try:
        payload = signing.loads(
            token, salt=QUERYSET_TOKEN_SALT, max_age=QUERYSET_TOKEN_MAX_AGE
        )
        if not isinstance(payload, dict) or payload.get("v") != 2:
            raise ValueError("Unsupported token.")
        owner = payload.get("u")
        if owner is not None and (user is None or owner != user.pk):
            raise ValueError("Token issued for another user.")
        model = apps.get_model(payload["m"])
        manager = model._default_manager
        if "r" in payload:
            runs = [(int(first), int(last)) for first, last in payload["r"]]
            if len(runs) > MAX_RANGE_CONDITIONS:
                # many scattered ids: a plain id list keeps the SQL shallow
                return manager.filter(
                    pk__in=[pk for first, last in runs for pk in range(first, last + 1)]
                )
            condition = Q(pk__in=[])
            for first, last in runs:
                condition |= Q(pk__gte=first, pk__lte=last)
            return manager.filter(condition)
        return manager.filter(pk__in=[str(pk) for pk in payload["i"]])
    except Exception as error:
        raise ValueError("Invalid or expired queryset token.") from error
