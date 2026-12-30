"""Pages load their scripts and stylesheets from this installation.

A script from another server runs with the rights of the person who has the page open,
needs a connection to the internet, and tells that server who uses the application. The
files are in ``static/`` already; a page names them with ``{% static %}``.

``KEPT`` lists the few that have no copy here. An address in it carries a full version
number, so the file behind it cannot be replaced by a newer one unnoticed.
"""

import re
import unittest
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.template import engines

SKIP_DIRS = {".git", "node_modules", "staticfiles", "venv", ".venv", "env", "media"}

# The player of the small animation shown while a test mail is sent.
KEPT = {
    "https://unpkg.com/@dotlottie/player-component@2.7.12/dist/dotlottie-player.mjs",
}

COMMENT = re.compile(
    r"{%\s*comment.*?%}.*?{%\s*endcomment\s*%}|<!--.*?-->|{#[^\n]*?#}", re.DOTALL
)
SCRIPT = re.compile(
    r"<script\b[^>]*?\bsrc\s*=\s*[\"']?((?:https?:)?//[^\"'\s>]+)", re.IGNORECASE
)
LINK = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
STYLESHEET = re.compile(r"\brel\s*=\s*[\"']?[^\"'>]*stylesheet", re.IGNORECASE)
HREF = re.compile(r"\bhref\s*=\s*[\"']?((?:https?:)?//[^\"'\s>]+)", re.IGNORECASE)
VERSION = re.compile(r"@\d+\.\d+\.\d+/|/\d+\.\d+\.\d+/")
STATIC_SCRIPT = re.compile(
    r"<(?:script|link)\b[^>]*?{%\s*static\s+[\"']([^\"']+)[\"']\s*%}", re.IGNORECASE
)

# The files that many pages load by themselves, outside the common page frame.
SHARED_FILE = re.compile(
    r"{% static '(images/ionicons|jquery/|build/js/sweetAlert|cdn/chartJs|cdn/font)"
)

# A script that sets the address of a picture, a sound, a frame or another script to
# another server, or loads one from there.
OUTSIDE = r"((?:https?:)?//[^\"'`\\\s>?]+)"
LOADED_BY_SCRIPT = (
    re.compile(r"\.src\s*=\s*[\"'`]" + OUTSIDE),
    re.compile(r"setAttribute\(\s*[\"']src[\"']\s*,\s*[\"'`]" + OUTSIDE),
    re.compile(
        r"(?:new\s+Audio|importScripts|getScript|\bimport)\(\s*[\"'`]" + OUTSIDE
    ),
    re.compile(
        r"<(?:script|audio|video|source|iframe|img)\b[^>]{0,200}?\bsrc=\\?[\"']?"
        + OUTSIDE,
        re.IGNORECASE,
    ),
)
# Pictures only: the initials of a person without a photo, and the logo of the maker
# of the organisation chart.
KEPT_IN_SCRIPTS = {
    "https://ui-avatars.com/api/",
    "https://orgchartjs.balkan.app/logo.svg",
}
# Part of a library that acted on the page by the language of the browser.
REMOVED = ("swal-initiation", "flag-gimn")


def loaded_by_script(source):
    """The addresses on other servers that a script loads something from."""
    return [found for pattern in LOADED_BY_SCRIPT for found in pattern.findall(source)]


def outside_files(source):
    """The scripts and stylesheets of a page that come from another server."""
    source = COMMENT.sub("", source)
    found = SCRIPT.findall(source)
    for tag in LINK.findall(source):
        if STYLESHEET.search(tag):
            found += HREF.findall(tag)
    return found


def files(ending):
    root = Path(settings.BASE_DIR)
    for path in root.rglob(f"*{ending}"):
        parts = path.relative_to(root).parts
        if not SKIP_DIRS.intersection(parts):
            yield path.relative_to(root), path.read_text(errors="replace")


def pages():
    return files(".html")


class NoOutsideScriptsTests(unittest.TestCase):
    def test_pages_load_their_files_from_here(self):
        found = [
            f"{name}: {address}"
            for name, source in pages()
            for address in outside_files(source)
            if address not in KEPT
        ]
        self.assertEqual(found, [])

    def test_what_is_kept_names_a_full_version_and_is_still_used(self):
        used = {a for _name, source in pages() for a in outside_files(source)}
        for address in KEPT:
            self.assertRegex(address, VERSION)
            self.assertIn(address, used)

    def test_the_pages_can_be_read_by_the_template_engine(self):
        """``{% static %}`` without ``{% load static %}`` would be a server error."""
        engine = engines["django"].engine
        for name, source in pages():
            if "templates" in name.parts and SHARED_FILE.search(source):
                with self.subTest(page=str(name)):
                    engine.from_string(source)

    def test_the_texts_of_the_dialogs_are_there_before_the_dialog_library(self):
        """Our copy of SweetAlert reads ``i18nMessages`` while it loads."""
        checked = 0
        for name, source in pages():
            if "build/js/sweetAlert.js" in source:
                before = source[: source.index("build/js/sweetAlert.js")]
                self.assertRegex(before, r"i18nMessages\s*=|index/index\.js", str(name))
                checked += 1
        self.assertGreater(checked, 0)

    def test_the_search_finds_each_way_to_load_a_file(self):
        for source in (
            '<script src="https://example.com/a.js"></script>',
            "<script\n  type='module'\n  src='//example.com/a.js'></script>",
            '<link rel="stylesheet" href="https://example.com/a.css">',
            '<link href="https://example.com/a.css"\n rel="stylesheet">',
        ):
            self.assertEqual(len(outside_files(source)), 1, source)
        for source in (
            "<script src=\"{% static 'a.js' %}\"></script>",
            '<a href="https://example.com/a.js">text</a>',
            '<link rel="canonical" href="https://example.com/">',
            '{% comment %}<script src="https://example.com/a.js">{% endcomment %}',
        ):
            self.assertEqual(outside_files(source), [], source)

    def test_the_pages_before_the_login_name_files_that_exist(self):
        """A wrong name shows only in the browser, as a page without its buttons."""
        names = (
            "base/templates/base/auth/two_factor_auth.html",
            "horilla_theme/templates/initialize_database/horilla_user.html",
            "horilla_theme/templates/onboarding/user_creation.html",
            "horilla_theme/templates/onboarding/employee_creation.html",
            "horilla_theme/templates/onboarding/employee_bank_details.html",
            "horilla_theme/templates/onboarding/profile_view.html",
            "horilla_theme/templates/onboarding/welcome_aboard.html",
            "horilla_theme/templates/candidate/application_form.html",
            "horilla_theme/templates/recruitment/open_recruitments.html",
            "templates/403.html",
            "templates/404.html",
            "templates/405.html",
        )
        for name in names:
            source = (Path(settings.BASE_DIR) / name).read_text()
            for static_name in STATIC_SCRIPT.findall(COMMENT.sub("", source)):
                if static_name.endswith((".js", ".css")):
                    with self.subTest(page=name, file=static_name):
                        self.assertIsNotNone(finders.find(static_name.lstrip("/")))


class BundledScriptsTests(unittest.TestCase):
    def test_no_bundled_script_loads_from_another_server(self):
        found, used = [], set()
        for name, source in files(".js"):
            for address in loaded_by_script(source):
                used.add(address)
                if address not in KEPT_IN_SCRIPTS:
                    found.append(f"{name}: {address}")
        self.assertEqual(found, [])
        self.assertEqual(used, KEPT_IN_SCRIPTS)

    def test_no_bundled_script_has_the_removed_part(self):
        for ending in (".js", ".html"):
            for name, source in files(ending):
                for text in REMOVED:
                    self.assertNotIn(text, source, str(name))

    def test_the_search_finds_each_way_a_script_loads(self):
        for source in (
            'a.src =\n "https://example.com/a.mp3"',
            "e.setAttribute('src', '//example.com/a.js')",
            'new Audio("https://example.com/a.mp3")',
            '$.getScript("https://example.com/a.js")',
            '"<audio loop src=\\"https://example.com/a.mp3\\">"',
        ):
            self.assertEqual(len(loaded_by_script(source)), 1, source)
        self.assertEqual(loaded_by_script('a.src = "/static/a.js"'), [])
