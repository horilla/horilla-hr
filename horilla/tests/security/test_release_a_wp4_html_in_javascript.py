"""Text that a person typed is shown as text, also when a script writes it into the page.

These tests read the templates and the first-party JavaScript; nothing is rendered. A value goes
into a string of HTML through ``escHtml()`` (``base/static/base/esc_html.js``), and a server value
goes into a script through ``|escapejs``, ``|escapejs_template`` (inside a template literal),
``|js_literal`` or ``json_script``.

When ``test_values_are_escaped_before_they_become_html`` fails, wrap the value it names in
``escHtml(...)``. Add to ``FINISHED_HTML`` only what is HTML on purpose, with the reason.
"""

import os
import re
import unittest
from pathlib import Path

from horilla.testkit.html_in_js import COMMENT_BLOCK, hide_django, lex, problems_in
from horilla.testkit.html_in_js import scripts as scripts_in

ROOT = Path(__file__).resolve().parents[3]
HELPER = "base/static/base/esc_html.js"

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", "staticfiles", "media", "venv", ".venv", "env",
    "cdn",
}  # fmt: skip
# Libraries, and the sources of the old web.frontend bundle: the elements its unescaped parts
# work on (demo kanban, work entry calendar, image select) are in no template.
SKIP_PATHS = re.compile(
    r"^static/(jquery|images|htmx|bootstrap|proper|src/js/modules)/"
    r"|^static/build/(?!js/(allowanceWidget|deductionWidget|clearFilter|tourController)\.js$)"
    r"|\.min\.js$|tailwind"
)

CLONED_FIELD = "a form field the server rendered, copied as it stands"
CARD_PART = "HTML the caller builds; every value in it is escaped there"
MOVED = "HTML that is already in this page, moved to another place"
# file -> (why, the exact expressions)
FINISHED_HTML = {
    "attendance/templates/cbv/attendance_activity/punch_resolve_form.html": (
        CARD_PART,
        ["out", "h"],
    ),
    "base/templates/base/ess_dashboard.html": (CARD_PART, ["icon", "sub"]),
    "templates/dashboard.html": (CARD_PART, ["svg", "extra", "sub"]),
    "payroll/templates/cbv/salary_structure/example_detail_col.html": (
        CARD_PART,
        ["value", 'rows.join("")', 'html.join("")'],
    ),
    "static/index/index.js": (CARD_PART, ["rows"]),
    "templates/filter_tags.html": (
        "the server value is escaped with force_escape; fieldLabel escapes its result",
        ["fieldLabel"],
    ),
    "payroll/templates/payroll/component/_formula_builder.html": (
        "NOTES is a list of fixed, translated sentences in the same script",
        ["NOTES[code]"],
    ),
    "horilla_theme/templates/cbv/mail_log_tab/iframe.html": (
        MOVED,
        ["subjectNode.innerHTML"],
    ),
    "horilla_views/templates/generic/pipeline/kanban.html": (
        MOVED,
        ["dropdown.innerHTML", "newAvatar.outerHTML"],
    ),
    "leave/templates/leave/leave_request/employee_available_leave_count.html": (
        MOVED,
        ["source.innerHTML"],
    ),
    "payroll/templates/payroll/batch/wizard_review.html": (MOVED, ["src.innerHTML"]),
    "static/build/js/allowanceWidget.js": (
        CLONED_FIELD,
        ["fieldLabel", "fieldInput", "condLabel", "condInput", "valLabel", "valInput"],
    ),
    "static/build/js/deductionWidget.js": (
        CLONED_FIELD,
        ["fieldLabel", "fieldInput", "condLabel", "condInput", "valLabel", "valInput"],
    ),
    "horilla_theme/static/horilla_theme/assets/js/htmxSelect2.js": (
        "part of the Select2 library",
        ["n()"],
    ),
}
# These clone whole form fields inside the literal: `${$("#id_field").clone()....prop("outerHTML")}`
CLONES_FIELDS = {
    "payroll/templates/one_time_deduction.html",
    "payroll/templates/payroll/common/form.html",
    "payroll/templates/payroll/common/form_fragment.html",
}
IS_CLONED_FIELD = re.compile(
    r"""^\$\(["'](\[for=id_\w+\]|\#id_\w+)["']\)\s*\.clone\(\).*\.prop\("outerHTML"\)$"""
)

# What the browser or another person decides about a request.
REQUEST_TEXT = re.compile(
    r"\brequest\.(GET|POST|META|path|path_info|get_full_path|headers|COOKIES)\b|get_full_name"
)
ENCODED = re.compile(
    r"\|\s*(escapejs|escapejs_template|js_literal|js_json_text)\b|\.urlencode$|\|\s*urlencode$"
)
# |safe in a script: lists of ids, permission code names, and attributes set by a developer.
SAFE_IS_FINE = re.compile(
    r"^(select_all_ids|header_attrs\.action|employee_perm_codenames)\b"
    r"|\|\s*(user_perms|all_user_perms)\s*\|\s*safe$"
)
VALUE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)


def first_party_files():
    for folder, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(
            d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")
        )
        for name in sorted(names):
            if name.endswith((".html", ".js")):
                path = (Path(folder) / name).relative_to(ROOT).as_posix()
                if not SKIP_PATHS.search(path):
                    yield path


def read(path):
    return (ROOT / path).read_text(encoding="utf-8", errors="replace")


def unescaped_values(path, text):
    allowed = FINISHED_HTML.get(path, ("", []))[1]
    for line, kind, code in problems_in(text, path.endswith(".html"), allowed):
        if kind.startswith("sink"):
            continue  # a whole variable given to innerHTML: what it holds is not known here
        if path in CLONES_FIELDS and IS_CLONED_FIELD.match(code):
            continue
        yield f"{path}:{line}: {code[:160]}"


def values_in_scripts(text):
    """(line, expression, inside a template literal) for each {{ value }} in a script."""
    for offset, code in scripts_in(text):
        literals = []

        def walk(tokens, literals=literals):
            for tok in tokens:
                if tok.kind == "group":
                    walk(tok.parts)
                elif tok.kind == "tpl":
                    literals.append((tok.start, tok.end))

        walk(lex(hide_django(code)))
        for match in VALUE.finditer(code):
            line = text.count("\n", 0, offset + match.start()) + 1
            inside = any(a < match.start() < b for a, b in literals)
            yield line, match.group(1).strip(), inside


class RepositoryTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.files = {path: read(path) for path in first_party_files()}

    def assertNothing(self, found, what_to_do):
        self.assertEqual(
            [], found, f"\n{what_to_do}\n" + "\n".join(found) + f"\n{len(found)} found"
        )

    def test_the_scan_sees_the_files(self):
        self.assertGreater(len(self.files), 1000)
        for path in ("templates/dashboard.html", "static/index/index.js", HELPER):
            self.assertIn(path, self.files)

    def test_values_are_escaped_before_they_become_html(self):
        found = [
            problem
            for path, text in self.files.items()
            for problem in unescaped_values(path, text)
        ]
        self.assertNothing(found, "Wrap the value in escHtml():")

    def test_the_allow_list_has_no_stale_entry(self):
        for path, (_, expressions) in FINISHED_HTML.items():
            for expression in expressions:
                rest = [e for e in expressions if e != expression]
                kinds = [
                    kind
                    for _, kind, _ in problems_in(
                        self.files[path], path.endswith(".html"), rest
                    )
                ]
                self.assertTrue(
                    any(not kind.startswith("sink") for kind in kinds),
                    f"{path}: {expression} is no longer needed",
                )

    def test_request_text_and_names_are_encoded_in_scripts(self):
        found = [
            f"{path}:{line}: {value}"
            for path, text in self.files.items()
            if path.endswith(".html")
            for line, value, _ in values_in_scripts(text)
            if REQUEST_TEXT.search(value) and not ENCODED.search(value)
        ]
        self.assertNothing(found, "Add |escapejs, or use |js_literal without quotes:")

    def test_template_literals_use_their_own_filter(self):
        """|escapejs leaves ``${`` alone, and a template literal would run what follows it."""
        found = [
            f"{path}:{line}: {value}"
            for path, text in self.files.items()
            if path.endswith(".html")
            for line, value, inside in values_in_scripts(text)
            if inside
            and re.search(r"\|\s*escapejs\b", value)
            and not re.match(r"_\(", value)
        ]
        self.assertNothing(found, "Use |escapejs_template inside `...`:")

    def test_safe_is_not_used_on_record_text_in_scripts(self):
        found = [
            f"{path}:{line}: {value}"
            for path, text in self.files.items()
            if path.endswith(".html")
            for line, value, _ in values_in_scripts(text)
            if re.search(r"\|\s*safe\s*$", value) and not SAFE_IS_FINE.search(value)
        ]
        self.assertNothing(found, "Use |js_literal or |js_json_text:")

    def test_there_is_one_helper(self):
        """A second copy is how one of them ends up forgetting the quotes."""
        second = re.compile(r"""["']&lt;["']""")
        found = [
            path
            for path, text in self.files.items()
            if path != HELPER
            and not path.endswith("htmxSelect2.js")
            and any(
                second.search(line) and len(line) < 5000 for line in text.splitlines()
            )
        ]
        self.assertNothing(found, f"Use escHtml() from {HELPER}:")

    def test_every_page_loads_the_helper_before_the_scripts_that_use_it(self):
        templates, statics = {}, {}
        for path in self.files:
            match = re.search(r"(?:^|/)templates/(.+)$", path)
            if match:
                templates.setdefault(match.group(1), []).append(path)
            match = re.search(r"(?:^|/)static/(.+\.js)$", path)
            if match:
                statics.setdefault(match.group(1), []).append(path)

        def uses_helper(path, seen):
            if path in seen or path == HELPER:
                return False
            seen.add(path)
            text = COMMENT_BLOCK.sub("", self.files[path])
            if "escHtml(" in text:
                return True
            names = re.findall(r"""{%\s*include\s+["']([^"']+)""", text)
            files = re.findall(r"""{%\s*static\s+["']/?([^"']+\.js)""", text)
            linked = [p for n in names for p in templates.get(n, [])]
            linked += [p for n in files for p in statics.get(n, [])]
            return any(uses_helper(p, seen) for p in linked)

        found = []
        for path, text in self.files.items():
            text = COMMENT_BLOCK.sub("", text)
            if not path.endswith(".html") or not re.search(r"<head\b", text):
                continue
            if not uses_helper(path, set()):
                continue
            helper = text.find("base/esc_html.js")
            first = re.search(r"<script\b(?![^>]*esc_html\.js)", text)
            if helper < 0 or (first and first.start() < helper):
                found.append(path)
        self.assertNothing(found, "Load base/esc_html.js before the first script:")


class ReaderTests(unittest.TestCase):
    """The reader reports what it should, and leaves harmless code alone."""

    def found(self, script):
        return [
            code
            for _, kind, code in problems_in(f"<script>{script}</script>")
            if not kind.startswith("sink")
        ]

    def test_reports(self):
        cases = {
            "el.innerHTML = `<b>${row.name}</b>`;": ["row.name"],
            "el.innerHTML = '<b>' + row.name + '</b>';": ["row.name"],
            'const h = rows.map(r => `<li title="${r.title}">${escHtml(r.name)}</li>`);': [
                "r.title"
            ],
            "let t = row.name; box.append(`<i>${t}</i>`);": ["t"],
            "x.html(`<b>${ok ? 'yes' : row.note}</b>`);": ["ok ? 'yes' : row.note"],
        }
        for script, expected in cases.items():
            with self.subTest(script):
                self.assertEqual(expected, self.found(script))

    def test_leaves_alone(self):
        for script in (
            "el.innerHTML = `<b>${escHtml(row.name)}</b>`;",
            "el.innerHTML = '<b>' + escHtml(row.name) + '</b>';",
            'const w = a / b * 100; el.innerHTML = `<i style="width:${w}%"></i>`;',
            "const cls = on ? 'x' : 'y'; el.innerHTML = `<i class=\"${cls}\"></i>`;",
            "el.innerHTML = rows.map(r => `<li>${escHtml(r.name)}</li>`).join('');",
            "const url = `/employee/${id}/`;",
            "el.textContent = 'Hello ' + row.name;",
        ):
            with self.subTest(script):
                self.assertEqual([], self.found(script))

    def test_reads_event_attributes(self):
        page = """<a onclick="$(this).html('<b>' + this.title + '</b>')">x</a>"""
        self.assertEqual(
            ["this.title"],
            [code for _, kind, code in problems_in(page) if kind == "sum"],
        )
