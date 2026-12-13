"""
horilla_views/html_safety.py

Output-side protection for values the generic views print into HTML.

The generic list, group-by, card and detail templates used to print every
cell with ``|safe``. A cell is either a model field (user-entered text) or the
return value of a model method, and some of those methods build HTML (badges,
links, avatars, action buttons). ``|safe`` trusted both alike, so any text a
user could store in a field became markup in the viewer's page -- including
htmx and hyperscript attributes that run code without a <script> tag.

``safe_cell`` keeps the two apart:

* A value already marked safe (``SafeString`` from ``format_html``,
  ``mark_safe`` or ``render_template``) is trusted code output and passes
  through unchanged.
* Any other value is text. Without markup it is escaped, so ``<``, ``&`` and
  quotes display as typed.
* A plain string that does contain markup comes from a method that built HTML
  by string formatting, or is text a user typed with "<" in it. It is cleaned
  against an allow-list of display tags and attributes: badges, links and
  layout survive; other tags are shown as text; event handlers, ``hx-*``,
  ``_`` and every other attribute that can run code are dropped.
  Methods that need interactive markup must return a SafeString
  (``format_html`` / ``render_template``) instead.
"""

import re

import bleach
from bleach.css_sanitizer import ALLOWED_CSS_PROPERTIES, CSSSanitizer
from django.utils.html import conditional_escape
from django.utils.safestring import SafeData, mark_safe

_CELL_TAGS = frozenset(
    {
        "a",
        "abbr",
        "b",
        "blockquote",
        "br",
        "code",
        "del",
        "div",
        "em",
        "font",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "i",
        "img",
        "ion-icon",
        "ins",
        "label",
        "li",
        "mark",
        "ol",
        "p",
        "pre",
        "s",
        "small",
        "span",
        "strong",
        "sub",
        "sup",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "tr",
        "u",
        "ul",
    }
)

_CELL_GLOBAL_ATTRS = frozenset(
    {
        "class",
        "style",
        "title",
        "aria-hidden",
        "aria-label",
        "role",
        # Plain data markers the list templates read; no library acts on them.
        "data-value",
        "data-no-tooltip",
    }
)

_CELL_TAG_ATTRS = {
    "a": {"href", "target", "rel"},
    "img": {"src", "alt", "width", "height", "loading"},
    "ion-icon": {"name"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
    "font": {"color", "size", "face"},
}


def _allow_cell_attribute(tag, name, value):
    name = name.lower()
    return name in _CELL_GLOBAL_ATTRS or name in _CELL_TAG_ATTRS.get(tag, ())


class _CellCSSSanitizer(CSSSanitizer):
    """Allow the layout properties a badge or chip uses, but no CSS function
    other than a numeric colour (no url(), expression(), var())."""

    _FUNCTION_CALL = re.compile(r"[a-z-]+\s*\(", re.IGNORECASE)
    _SAFE_COLOR_FUNCTION = re.compile(
        r"^(rgb|rgba|hsl|hsla)\(\s*[\d.]+%?\s*(?:[,\s/]\s*[\d.]+%?\s*){1,3}\)$",
        re.IGNORECASE,
    )

    def sanitize_css(self, style):
        declarations = []
        for declaration in super().sanitize_css(style).split(";"):
            if not declaration.strip():
                continue
            _, _, value = declaration.partition(":")
            value = value.strip()
            if self._FUNCTION_CALL.search(
                value
            ) and not self._SAFE_COLOR_FUNCTION.match(value):
                continue
            declarations.append(declaration.strip())
        return "; ".join(declarations) + (";" if declarations else "")


_CELL_CSS_SANITIZER = _CellCSSSanitizer(
    allowed_css_properties=frozenset(ALLOWED_CSS_PROPERTIES)
    | {
        "align-items",
        "border",
        "border-radius",
        "flex",
        "flex-wrap",
        "gap",
        "justify-content",
        "margin",
        "margin-bottom",
        "margin-left",
        "margin-right",
        "margin-top",
        "max-height",
        "max-width",
        "min-height",
        "min-width",
        "opacity",
        "overflow-wrap",
        "padding",
        "padding-bottom",
        "padding-left",
        "padding-right",
        "padding-top",
        "text-overflow",
        "text-transform",
        "word-break",
    }
)


def sanitize_cell_html(value) -> str:
    """Clean a plain string of markup to the display allow-list."""
    return mark_safe(
        bleach.clean(
            str(value),
            tags=_CELL_TAGS,
            attributes=_allow_cell_attribute,
            protocols=["http", "https", "mailto"],
            css_sanitizer=_CELL_CSS_SANITIZER,
            # Disallowed tags are escaped, not removed: "R&D <Ops> team"
            # typed into a name must display as typed.
            strip=False,
        )
    )


def safe_cell(value):
    """
    Make a value safe to print into an HTML element body.

    SafeData passes through; plain text is escaped; a plain string with markup
    is cleaned to the display allow-list (see the module docstring).
    """
    if isinstance(value, SafeData) or hasattr(value, "__html__"):
        return value
    text = str(value)
    if "<" not in text:
        return conditional_escape(text)
    return sanitize_cell_html(text)
