"""
A route that accepts only POST is not called with GET by the interface.

The templates and scripts name a route with ``{% url "name" %}``. Where that
name stands in a plain link, an ``hx-get``, ``htmx.ajax('GET', ...)`` or a form
without ``method="post"``, the view has to accept GET; a link to a POST-only view shows the 405 page.
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import URLPattern, URLResolver, get_resolver

ROOT = Path(settings.BASE_DIR)
URL_TAG = r"""\{%\s*url\s+["']([\w:.\-]+)["'][^%]*%\}"""
GET_CALLS = [
    re.compile(r"""\bhref\s*=\s*["']?\s*""" + URL_TAG),
    re.compile(r"""\b(?:data-)?hx-get\s*=\s*["']?\s*""" + URL_TAG),
    re.compile(r"""htmx\.ajax\(\s*["']GET["']\s*,\s*[`"']\s*""" + URL_TAG),
    re.compile(r"""location(?:\.href)?\s*=\s*[`"']\s*""" + URL_TAG),
    re.compile(r"""\$\.get\(\s*[`"']\s*""" + URL_TAG),
]
FORM = re.compile(r"<form\b(?:[^>%]|%\}|\{%[^%]*%\}|%)*>")
FORM_ACTION = re.compile(r"""\saction\s*=\s*["']?\s*""" + URL_TAG)
FORM_POST = re.compile(r"""\bmethod\s*=\s*["']?post""", re.I)
COMMENTS = re.compile(
    r"\{%\s*comment\b.*?\{%\s*endcomment\s*%\}|<!--.*?-->|\{#.*?#\}", re.S
)


def _allows_get(view):
    """False only when the view is known to refuse GET."""
    view_class = getattr(view, "view_class", None)
    if view_class is not None:
        names = {name.lower() for name in view_class.http_method_names}
        return "get" in names and (
            hasattr(view_class, "get") or not hasattr(view_class, "post")
        )
    while view is not None:
        for cell in getattr(view, "__closure__", None) or ():
            try:
                value = cell.cell_contents
            except ValueError:
                continue
            if (
                isinstance(value, (list, tuple))
                and value
                and all(isinstance(v, str) and v.isupper() for v in value)
                and set(value) <= {"GET", "POST", "HEAD", "PUT", "PATCH", "DELETE"}
            ):
                return "GET" in value
        view = getattr(view, "__wrapped__", None)
    return True


def _routes(patterns=None, found=None):
    found = {} if found is None else found
    for pattern in patterns or get_resolver().url_patterns:
        if isinstance(pattern, URLResolver):
            _routes(pattern.url_patterns, found)
        elif isinstance(pattern, URLPattern) and pattern.name:
            found.setdefault(pattern.name, []).append(pattern.callback)
    return found


class PostOnlyRoutesAreNotLinked(SimpleTestCase):
    def test_no_template_calls_a_post_only_route_with_get(self):
        post_only = {
            name
            for name, views in _routes().items()
            if not any(_allows_get(view) for view in views)
        }
        self.assertIn("delete-loan", post_only)  # the check sees the decorator
        problems = []
        for path in sorted(ROOT.rglob("*")):
            if path.suffix not in (".html", ".js") or "node_modules" in path.parts:
                continue
            if path.name.endswith(".min.js"):
                continue
            text = path.read_text(errors="ignore")
            text = COMMENTS.sub(lambda m: "\n" * m[0].count("\n"), text)
            for form in FORM.finditer(text):
                action = FORM_ACTION.search(form[0])
                if action and action[1] in post_only and not FORM_POST.search(form[0]):
                    line = text.count("\n", 0, form.start()) + 1
                    problems.append(f"{path.relative_to(ROOT)}:{line} {action[1]}")
            for pattern in GET_CALLS:
                for call in pattern.finditer(text):
                    # <a href="..." data-post> is sent as a POST form (index.js)
                    tag = text[
                        text.rfind("<", 0, call.start()) : text.find(">", call.end())
                    ]
                    if call[1] in post_only and "data-post" not in tag:
                        line = text.count("\n", 0, call.start()) + 1
                        problems.append(f"{path.relative_to(ROOT)}:{line} {call[1]}")
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def test_the_punch_editor_validates_with_post(self):
        """Its addresses reach the script as data, which the scan above cannot follow."""
        path = "attendance/templates/cbv/attendance_activity/punch_resolve_form.html"
        text = (ROOT / path).read_text()
        self.assertEqual(
            re.findall(r'htmx\.ajax\("(\w+)", D\.validate', text), ["POST"]
        )
