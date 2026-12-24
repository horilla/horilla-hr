"""Filters that print the saved condition table of a mail automation."""

import ast

import bleach
from bleach.css_sanitizer import CSSSanitizer
from django.template import Library
from django.utils.safestring import mark_safe

register = Library()

_TAGS = {
    "table", "thead", "tbody", "tr", "th", "td", "div", "span", "label", "p", "br", "b",
    "select", "optgroup", "option", "input", "textarea", "button", "ion-icon",
}  # fmt: skip
_ATTRIBUTES = {
    "class", "id", "name", "value", "type", "title", "for", "role", "hidden", "selected",
    "checked", "disabled", "multiple", "tabindex", "maxlength", "placeholder", "min", "max",
    "step", "style", "rows", "cols", "colspan", "rowspan", "dir", "lang", "data-select2-id",
}  # fmt: skip
_CSS = CSSSanitizer(allowed_css_properties=["height", "width", "margin-top"])
# The table is edited after it is printed, by the handlers automation.js wrote into it. Those
# exact handlers are kept, spacing aside; any other one is dropped.
_HANDLERS = {
    "onchange": {
        "addSelectedAttr(event)",
        "updateValue($(this));addSelectedAttr(event)",
    },
    "onclick": {
        "$('[name=model]').change()",
        "event.preventDefault(); $(this).closest('tr').remove();",
        "event.preventDefault(); var clonedElement = $(this).closest('tr').clone(); "
        "totalRows ='C' +( $(this).closest('table').find('.dynamic-condition-row').length + 1); "
        "clonedElement.find('.sn').html(totalRows) "
        "clonedElement.find('select').parent().find('span').remove() "
        "clonedElement.find('select').attr('class','w-100') "
        "$(this).closest('tr').parent().append(clonedElement) "
        "$('#multipleConditionTable').find('select').select2()",
    },
}


def _allowed_attribute(tag, name, value):
    if name in _HANDLERS:
        return " ".join(value.split()) in _HANDLERS[name]
    return name in _ATTRIBUTES or name.startswith("aria-")


@register.filter
def condition_table_html(value):
    """The saved condition table, reduced to what automation.js builds."""
    if not value:
        return ""
    return mark_safe(
        bleach.clean(
            str(value),
            tags=_TAGS,
            attributes=_allowed_attribute,
            css_sanitizer=_CSS,
            strip=True,
        )
    )


@register.filter
def saved_list(value):
    """``mail_to`` is stored as the text of a Python list; give the list back."""
    try:
        parsed = ast.literal_eval(value or "[]")
    except (ValueError, SyntaxError):
        return []
    return [str(item) for item in parsed] if isinstance(parsed, (list, tuple)) else []
