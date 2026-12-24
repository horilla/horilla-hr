"""
Fill the placeholders of a mail text: a body, a subject, a stored template.

A mail text is written by a user, so it is data and never a Django template.
``render_mail_text`` replaces the placeholders listed in this file with plain
values and drops every other ``{{ }}`` and ``{% %}``. A text can therefore show
only what is listed here, whatever it contains.

What a text may contain:

* ``{{ instance.get_full_name }}``, with the filters ``title``, ``safe`` and
  ``default:"text"``
* ``{% if model_instance.description %} {% elif %} {% else %} {% endif %}``,
  one placeholder per condition, optionally after ``not``
* ``{% for reason in <a list placeholder> %} {{ reason }} {% endfor %}``

The first word is a name the caller passes in: ``instance`` (the receiver),
``self`` (the sender), ``model_instance`` (the record that triggered an
automation), ``employee`` (bulk feedback). The rest must be listed for the model
of that object. To offer a new placeholder, add its path below.
"""

import logging
import re

from django.core.exceptions import ObjectDoesNotExist
from django.template import Context
from django.template.base import render_value_in_context
from django.template.defaultfilters import title as title_filter
from django.utils.html import escape

from base.templatetags.basefilters import sanitize_html

logger = logging.getLogger(__name__)


def _under(prefix, *paths):
    """The placeholders of a related record: ``prefix`` itself and its paths."""
    return {prefix, *(f"{prefix}.{path}" for path in paths)}


# The employee a record belongs to, as the default templates address them.
_RECORD_EMPLOYEE = _under(
    "employee_id",
    "id",
    "get_full_name",
    "get_company",
    "get_reporting_manager",
    "employee_work_info.company_id",
)

_TICKET = {
    "id",
    "title",
    "ticket_type.title",
    "priority",
    "status",
    "deadline",
    "description",
    "get_raised_on",
    *_RECORD_EMPLOYEE,
}

# Model label -> the paths a mail text may show. An empty path is the record
# itself, as in {{ model_instance }}. MailTemplateForm offers a part of these in
# the editor; the others are used by the default templates and automations.
MAIL_PLACEHOLDERS = {
    "employee.Employee": {
        "",
        "email",
        "phone",
        "get_full_name",
        "get_mail",
        "get_email",
        "get_company",
        "get_department",
        "get_job_position",
        "get_job_position.department_id",
        "get_employee_type",
        "get_work_type",
        "get_reporting_manager",
        "recruitment_id",
    },
    "recruitment.Candidate": {
        "",
        "name",
        "email",
        "phone",
        "mobile",
        "get_full_name",
        "get_mail",
        "get_email",
        "get_company",
        "get_job_position",
        "get_job_position.department_id",
        "get_employee_type",
        "get_work_type",
        "get_interview",
        "job_position_id",
        "recruitment_id",
        "recruitment_id.company_id",
        "rejected_candidate.description",
    },
    "recruitment.Recruitment": {""},
    "recruitment.Stage": {""},
    "recruitment.InterviewSchedule": {
        "candidate_id",
        "interview_date",
        "interview_time",
    },
    "leave.LeaveRequest": {
        "id",
        "leave_type_id",
        "start_date",
        "end_date",
        "get_start_date_breakdown_display",
        "get_end_date_breakdown_display",
        "requested_days",
        "description",
        *_RECORD_EMPLOYEE,
    },
    "leave.LeaveAllocationRequest": {
        "id",
        "leave_type_id",
        "requested_date",
        "requested_days",
        "description",
        *_RECORD_EMPLOYEE,
    },
    "base.WorkTypeRequest": {
        "id",
        "work_type_id",
        "previous_work_type_id",
        "requested_date",
        "requested_till",
        "description",
        *_RECORD_EMPLOYEE,
    },
    "base.ShiftRequest": {
        "id",
        "shift_id",
        "previous_shift_id",
        "requested_date",
        "requested_till",
        "is_permanent_shift",
        "reallocate_to",
        "description",
        *_RECORD_EMPLOYEE,
    },
    "attendance.AttendanceLateComeEarlyOut": {
        "get_type_display",
        "attendance_id.attendance_date",
        "attendance_id.attendance_clock_in",
        "attendance_id.attendance_clock_out",
        "attendance_id.shift_id",
        "attendance_id.work_type_id",
        *_RECORD_EMPLOYEE,
    },
    "helpdesk.Ticket": _TICKET,
    "helpdesk.Comment": {
        "comment",
        "date",
        *_RECORD_EMPLOYEE,
        *(f"ticket.{path}" for path in _TICKET),
    },
    "payroll.Reimbursement": {
        "title",
        "get_type_display",
        "get_status_display",
        "amount",
        "allowance_on",
        "approved_by",
        "approved_by.get_full_name",
        "description",
        *_RECORD_EMPLOYEE,
    },
}

# Paths that lead to several records: for {% if %} and {% for %} only.
MAIL_LIST_PLACEHOLDERS = {
    "recruitment.Candidate": {
        "rejected_candidate.reject_reason_id",
        "rejected_candidate.reject_reason_id.all",
    },
}

# Rich text. With the ``safe`` filter these keep their formatting, cleaned to the
# rich-text allow-list; every other value is escaped, with or without the filter.
MAIL_HTML_PLACEHOLDERS = {
    "recruitment.Candidate": {"get_interview"},
    "helpdesk.Ticket": {"description"},
    "helpdesk.Comment": {"comment", "ticket.description"},
    "payroll.Reimbursement": {"description"},
}

_OPENING = re.compile(r"\{[{%#]")
_CLOSING = {"{{": "}}", "{%": "%}", "{#": "#}"}
# Longer ones are ordinary text. The limit keeps reading a text linear in time.
_MAX_CONSTRUCT = 500

_PATH = re.compile(r"[A-Za-z_]\w*(?:\.\w+)*")
_FILTER = re.compile(
    r"\s*\|\s*(?:(title|safe)|(default)\s*:\s*(?:\"([^\"\\]*)\"|'([^'\\]*)'))"
)

_NOT_LISTED = object()


def _split(text):
    """
    ``text`` as a list of ``(kind, contents)``: kind is "" for plain text and
    otherwise the opening mark, ``{{``, ``{%`` or ``{#``.
    """
    tokens = []
    plain_from = position = 0
    while match := _OPENING.search(text, position):
        start = match.start()
        window = text[start + 2 : start + 2 + _MAX_CONSTRUCT]
        contents, closed, _rest = window.partition(_CLOSING[match.group()])
        if not closed or "\n" in contents:
            position = start + 1
            continue
        if start > plain_from:
            tokens.append(("", text[plain_from:start]))
        tokens.append((match.group(), contents.strip()))
        plain_from = position = start + len(contents) + 4
    if plain_from < len(text):
        tokens.append(("", text[plain_from:]))
    return tokens


def drop_template_syntax(text):
    """``text`` without its ``{{ }}``, ``{% %}`` and ``{# #}``."""
    return "".join(contents for kind, contents in _split(text) if not kind)


def _parse_placeholder(contents):
    """``(path, [(filter, argument), ...])``, or None for anything else."""
    match = _PATH.match(contents)
    if not match:
        return None
    path, position, filters = match.group(), match.end(), []
    while position < len(contents):
        found = _FILTER.match(contents, position)
        if not found:
            return None
        name = found.group(1) or found.group(2)
        filters.append((name, found.group(3) or found.group(4) or ""))
        position = found.end()
    return path, filters


def _parse_condition(words):
    """``(path, negated)`` of ``if path`` / ``if not path``, or None."""
    negated = len(words) == 2 and words[0] == "not"
    if len(words) != 1 + negated or not _PATH.fullmatch(words[-1]):
        return None
    return words[-1], negated


def _parse_loop(words):
    """``(name, path)`` of ``for name in path``, or None."""
    if len(words) == 3 and words[1] == "in" and words[0].isidentifier():
        return words[0], words[2]
    return None


def _loop_ends(tokens):
    """Position of each ``{% for %}`` -> position of its ``{% endfor %}``."""
    ends, open_loops = {}, []
    for index, (kind, contents) in enumerate(tokens):
        if kind != "{%":
            continue
        tag = contents.split(None, 1)[0] if contents else ""
        if tag == "for":
            open_loops.append(index)
        elif tag == "endfor" and open_loops:
            ends[open_loops.pop()] = index
    return ends


def _follow(record, path):
    """The value at a listed ``path``; "" when a step of it is missing."""
    value = record
    try:
        for part in path.split(".") if path else ():
            value = getattr(value, part)
            if callable(value) and not getattr(
                value, "do_not_call_in_templates", False
            ):
                value = value()
    except (AttributeError, ObjectDoesNotExist):
        return ""
    except Exception:
        logger.exception("The mail placeholder %s could not be filled", path)
        return ""
    return value


class _MailText:
    """One text being filled for one set of records."""

    def __init__(self, text, records, html):
        self.tokens = _split(text)
        self.ends = _loop_ends(self.tokens)
        self.records = records
        self.html = html
        self.values = {}
        self.loop = None

    def _listed(self, placeholder, *lists):
        """The record and path of ``placeholder`` if one of ``lists`` has it."""
        name, _dot, path = placeholder.partition(".")
        record = self.records.get(name)
        meta = getattr(record, "_meta", None)
        if meta is None:
            return None
        label = meta.concrete_model._meta.label
        if any(path in listed.get(label, ()) for listed in lists):
            return record, label, path
        return None

    def value(self, placeholder, *lists):
        """The value of a listed placeholder, else ``_NOT_LISTED``."""
        if self.loop and placeholder == self.loop[0]:
            return self.loop[1]
        listed = self._listed(placeholder, *lists)
        if listed is None:
            return _NOT_LISTED
        if placeholder not in self.values:
            self.values[placeholder] = _follow(listed[0], listed[2])
        return self.values[placeholder]

    def placeholder(self, contents):
        """The text that takes the place of ``{{ contents }}``."""
        parsed = _parse_placeholder(contents)
        if parsed is None:
            return ""
        path, filters = parsed
        value = self.value(path, MAIL_PLACEHOLDERS)
        if value is _NOT_LISTED:
            return ""
        for name, argument in filters:
            if name == "title":
                value = title_filter(value)
            elif name == "default":
                value = value or argument
        text = render_value_in_context(value, Context(autoescape=False))
        if not self.html:
            return text
        if ("safe", "") in filters and self._listed(path, MAIL_HTML_PLACEHOLDERS):
            return sanitize_html(text)
        return escape(text)

    def condition(self, words):
        """Whether ``{% if words %}`` holds; one that is not supported does not."""
        parsed = _parse_condition(words)
        if parsed is None:
            return False
        path, negated = parsed
        value = self.value(path, MAIL_PLACEHOLDERS, MAIL_LIST_PLACEHOLDERS)
        if value is _NOT_LISTED:
            return False
        return bool(value) != negated

    def repeat(self, words, start, stop):
        """The part of a ``{% for %}``, once per item. Loops do not nest."""
        parsed = _parse_loop(words)
        if parsed is None or self.loop:
            return
        name, path = parsed
        items = self.value(path, MAIL_LIST_PLACEHOLDERS)
        if items is _NOT_LISTED or not hasattr(items, "__iter__"):
            return
        for item in items:
            self.loop = (name, item)
            yield from self.parts(start, stop)
        self.loop = None

    def parts(self, start, stop):
        """The filled pieces of the tokens from ``start`` up to ``stop``."""
        shown = True
        blocks = []  # [shown outside the block, a branch was taken]
        index = start
        while index < stop:
            kind, contents = self.tokens[index]
            if not kind:
                if shown:
                    yield contents
            elif kind == "{{":
                if shown:
                    yield self.placeholder(contents)
            elif kind == "{%":
                tag, *words = contents.split() or [""]
                if tag == "if":
                    holds = self.condition(words)
                    blocks.append([shown, holds])
                    shown = shown and holds
                elif tag == "comment":
                    blocks.append([shown, True])
                    shown = False
                elif tag in ("elif", "else") and blocks:
                    outside, taken = blocks[-1]
                    holds = not taken and (tag == "else" or self.condition(words))
                    blocks[-1][1] = taken or holds
                    shown = outside and holds
                elif tag in ("endif", "endcomment") and blocks:
                    shown = blocks.pop()[0]
                elif tag == "for" and index in self.ends:
                    if shown:
                        yield from self.repeat(words, index + 1, self.ends[index])
                    index = self.ends[index]
            index += 1

    def render(self):
        return "".join(self.parts(0, len(self.tokens)))


def render_mail_text(text, records):
    """
    Fill the listed placeholders of an HTML mail text.

    Args:
        text (str): the text as the user wrote it.
        records (dict): placeholder name -> model instance, for example
            ``{"instance": employee, "self": sender}``.

    Returns:
        str: the text with escaped values in place of the listed placeholders
        and without any other template syntax.
    """
    return _MailText(text or "", records, html=True).render()


def render_mail_subject(text, records):
    """``render_mail_text`` for a one-line plain text: a subject or a title."""
    return " ".join(_MailText(text or "", records, html=False).render().split())


def unsupported_placeholders(text, models):
    """
    What ``render_mail_text`` would leave empty in ``text``.

    Args:
        text (str): a stored text.
        models (dict): placeholder name -> labels of the models it can stand for.

    Returns:
        set[str]: the parts that are not supported. Only names are reported,
        never quoted values, which can hold personal data.
    """
    found = set()

    def check(path, *lists):
        name, _dot, rest = path.partition(".")
        if path not in loop_names and not any(
            rest in listed.get(label, ())
            for listed in lists
            for label in models.get(name, ())
        ):
            found.add("{{ %s }}" % path)

    tokens = _split(text or "")
    loop_names = {
        parsed[0]
        for kind, contents in tokens
        if kind == "{%" and contents.startswith("for ")
        if (parsed := _parse_loop(contents.split()[1:]))
    }
    for kind, contents in tokens:
        if kind == "{{":
            parsed = _parse_placeholder(contents)
            if parsed:
                check(parsed[0], MAIL_PLACEHOLDERS)
                continue
            path = _PATH.match(contents)
            found.add("{{ %s ... }}" % (path.group() if path else ""))
        elif kind == "{%":
            tag, *words = contents.split() or [""]
            if tag in ("else", "endif", "endfor", "comment", "endcomment"):
                continue
            if tag in ("if", "elif") and (parsed := _parse_condition(words)):
                check(parsed[0], MAIL_PLACEHOLDERS, MAIL_LIST_PLACEHOLDERS)
            elif tag == "for" and (parsed := _parse_loop(words)):
                check(parsed[1], MAIL_LIST_PLACEHOLDERS)
            else:
                name = _PATH.match(tag)
                found.add("{%% %s ... %%}" % (name.group() if name else ""))
    return found
