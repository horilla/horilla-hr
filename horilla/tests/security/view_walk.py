"""Walks over the routes and the generic views behind them, for tests that check all of them."""

from __future__ import annotations

import inspect
import re

from django.urls import Resolver404, URLPattern, URLResolver, get_resolver, resolve


def routes(patterns=None, prefix=""):
    """Every (route text, pattern) of the installation."""
    for pattern in get_resolver().url_patterns if patterns is None else patterns:
        if isinstance(pattern, URLResolver):
            yield from routes(pattern.url_patterns, prefix + str(pattern.pattern))
        elif isinstance(pattern, URLPattern):
            yield prefix + str(pattern.pattern), pattern


def view_class_of(function, bases, depth=0):
    """The view class behind a url callback, also when decorators wrap it, or None."""
    if function is None or depth > 6:
        return None
    for cell in getattr(function, "__closure__", None) or ():
        try:
            value = cell.cell_contents
        except ValueError:
            continue
        if inspect.isclass(value):
            if issubclass(value, bases):
                return value
        elif callable(value):
            found = view_class_of(value, bases, depth + 1)
            if found:
                return found
    return view_class_of(getattr(function, "__wrapped__", None), bases, depth + 1)


def class_at(address, bases):
    """The view class that answers ``address``, or None."""
    try:
        return view_class_of(resolve(address.split("?")[0]).func, bases)
    except Resolver404:
        return None


def fill(route, value):
    """The address of ``route`` with ``value`` for each of its arguments."""
    return "/" + re.sub(r"<[^>]+>", str(value), route).replace("^", "").replace("$", "")


def arguments(route):
    """How many arguments the address of ``route`` takes."""
    return len(re.findall(r"<[^>]+>", route))


def view_routes(bases):
    """Every (route text, view class) whose view is one of ``bases`` and has a model."""
    seen = set()
    for route, pattern in routes():
        view_class = view_class_of(pattern.callback, bases)
        if view_class is None or not isinstance(
            getattr(view_class, "model", None), type
        ):
            continue
        if (route, view_class) not in seen:
            seen.add((route, view_class))
            yield route, view_class
