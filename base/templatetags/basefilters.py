import json
import re
from urllib.parse import unquote, urlsplit

import bleach
from bleach.css_sanitizer import CSSSanitizer
from django import template
from django.conf import settings
from django.core.paginator import Page, Paginator
from django.utils.html import escapejs
from django.utils.safestring import mark_safe

from base.methods import get_pagination
from base.models import MultipleApprovalManagers
from employee.models import Employee, EmployeeWorkInformation
from horilla.menu.settings_menu import get_settings_menu
from horilla.settings.security import is_local_host

register = template.Library()

# Tags and attributes the rich-text editors in this app legitimately produce.
# Deliberately excludes script/style/iframe/object/embed and every event
# handler, so stored markup cannot execute.
_ALLOWED_HTML_TAGS = {
    # "img" is here because these fields are written in a rich-text editor and
    # people paste screenshots into them -- a helpdesk ticket whose screenshot
    # silently vanished on upgrade is a support problem, not a security win.
    # _allow_image_attribute below says which sources an image may have.
    "a",
    "b",
    "blockquote",
    "br",
    "code",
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
    "li",
    "ol",
    "p",
    "pre",
    "s",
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
_SAFE_FONT_COLOR = re.compile(
    r"^(#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}|rgba?\(\s*\d{1,3}\s*(?:,\s*\d{1,3}\s*){2}(?:,\s*[\d.]+\s*)?\))$"
)


def _allow_font_attribute(tag, name, value):
    """
    Allow only a plain colour value on a font tag's color attribute

    Parameters:
        tag (str): tag name being sanitised
        name (str): attribute name
        value (str): attribute value

    Returns:
        bool: True if the attribute is color and its value is a plain colour
    """
    return name == "color" and bool(_SAFE_FONT_COLOR.match(value))


def _own_host(host):
    """
    Whether ``host`` is a name of this installation, as far as it is configured:
    HORILLA_BASE_URL, CSRF_TRUSTED_ORIGINS, ALLOWED_HOSTS and the local names.
    """
    host = host.lower()
    if is_local_host(host):
        return True
    names = [name.lower() for name in settings.ALLOWED_HOSTS]
    for url in (settings.HORILLA_BASE_URL, *settings.CSRF_TRUSTED_ORIGINS):
        name = urlsplit(url).hostname if url else None
        if name:
            names.append(name.lower())
    for name in names:
        if name.startswith("*."):
            name = name[1:]
        if name.startswith("."):
            if host == name[1:] or host.endswith(name):
                return True
        elif host == name:
            return True
    return False


def _under_media(path):
    """Whether ``path`` is a file below the media address (a path on this site)."""
    media = settings.MEDIA_URL
    if not media.startswith("/") or media.startswith("//"):
        return False
    plain = unquote(path)
    return (
        path.startswith(media)
        and len(path) > len(media)
        and ".." not in plain.split("/")
        and "\\" not in plain
    )


def image_source_allowed(value):
    """
    An image in rich text is loaded by the browser of everybody who reads the
    text, with their session when it comes from this site. So its source is a
    file under the media address of this installation, or an https address on
    another host; never another address of the application itself.
    """
    value = str(value).strip()
    if not value or re.search(r"[\x00-\x1f\\]", value):
        return False
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        return False
    if not parts.scheme and not parts.netloc:
        return _under_media(parts.path)
    if parts.scheme.lower() != "https" or not host:
        return False
    media = settings.MEDIA_URL
    if media.lower().startswith("https://") and value.startswith(media):
        # media kept on a file store of its own
        return ".." not in unquote(parts.path).split("/")
    if _own_host(host):
        return _under_media(parts.path)
    return True


def _allow_image_attribute(tag, name, value):
    """The attributes of an image, and its source only where it may come from."""
    if name == "src":
        return image_source_allowed(value)
    return name in ("alt", "title", "width", "height")


_ALLOWED_HTML_ATTRS = {
    "font": _allow_font_attribute,
    "a": ["href", "title", "target", "rel"],
    "img": _allow_image_attribute,
    "td": ["colspan", "rowspan"],
    "th": ["colspan", "rowspan"],
    # "style" so that colour and emphasis applied in the editor survive.
    "*": ["class", "style"],
}

# Only properties a rich-text editor actually emits, and only ones whose values
# are plain keywords or literals. Nothing here needs a CSS function, which is
# what _StrictCSSSanitizer relies on.
_ALLOWED_CSS_PROPERTIES = [
    "color",
    "background-color",
    "font-size",
    "font-weight",
    "font-style",
    "text-align",
    "text-decoration",
]


class _StrictCSSSanitizer(CSSSanitizer):
    """Reject declarations whose value contains a CSS function call, except
    the handful of numeric-only colour functions a rich-text editor's own
    colour picker actually emits.

    bleach validates the property NAME against the allow-list but does not
    look at the VALUE, so `color: expression(alert(1))` passes its filter
    untouched -- verified against bleach 6.4.0. That is a legacy IE vector
    rather than a live one in current browsers, but a sanitiser that emits it
    is not doing its job, and restricting the property list does not help
    because the payload rides on whichever property is allowed.

    Dropping any declaration containing a function call closes that whole
    class -- expression(), url(), image-set() and anything added later --
    but Summernote's colour picker writes `color`/`background-color` as
    rgb()/rgba() (not hex), so the blanket rule was silently discarding
    every colour a user picked while leaving bold/underline/etc. untouched.
    _SAFE_COLOR_FUNCTION carves out exactly rgb()/rgba()/hsl()/hsla() with
    purely numeric/percentage arguments -- nothing nested, no url()/var(),
    so it can't smuggle the thing this class exists to block.
    """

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


_CSS_SANITIZER = _StrictCSSSanitizer(allowed_css_properties=_ALLOWED_CSS_PROPERTIES)


def clean_rich_text(value):
    """
    The allow-listed HTML of ``value`` as plain text, for a place that escapes
    it again, such as the text area a rich-text editor starts from.
    """
    if not value:
        return ""
    return bleach.clean(
        str(value),
        tags=_ALLOWED_HTML_TAGS,
        attributes=_ALLOWED_HTML_ATTRS,
        # No "data": a data: URI on an <img> can carry text/html, which is
        # a script delivery vector. Pasted screenshots that were inlined as
        # base64 are dropped; hosted ones survive.
        protocols=["http", "https", "mailto"],
        css_sanitizer=_CSS_SANITIZER,
        strip=True,
    )


@register.filter(name="sanitize_html")
def sanitize_html(value):
    """
    Render user-authored rich text without trusting it.

    These fields (ticket descriptions and comments, recruitment
    descriptions, policy bodies, OKR comments) were previously rendered
    with ``|safe``. The only thing standing between a user and stored XSS
    was the ``has_xss`` regex applied at write time, which is a blocklist
    and not a parser -- anything it fails to match became executable HTML
    in every viewer's session. This strips to an allow-list instead, so a
    gap in that regex is no longer exploitable.
    """
    return mark_safe(clean_rich_text(value))


@register.filter
def equals(value, arg):
    """Check if value equals arg"""
    return value == arg


def _get_employee_of_user(user):
    """
    Resolve the Employee for a user once per request and cache it on the
    user object - this tag/filter is called once per row in list views, and
    without this cache each call re-issues the same lookup query.
    """
    if not hasattr(user, "_horilla_employee_cache"):
        user._horilla_employee_cache = Employee.objects.filter(
            employee_user_id=user
        ).first()
    return user._horilla_employee_cache


@register.simple_tag
def is_manager_of(user, instance, field_name="employee_id"):
    employee = _get_employee_of_user(user)

    target_employee = getattr(instance, field_name, None)

    if not hasattr(user, "_horilla_is_manager_of_cache"):
        user._horilla_is_manager_of_cache = {}
    cache = user._horilla_is_manager_of_cache
    manager_id = getattr(employee, "id", None)
    if manager_id not in cache:
        cache[manager_id] = set(
            EmployeeWorkInformation.objects.filter(
                reporting_manager_id=employee
            ).values_list("employee_id", flat=True)
        )
    return getattr(target_employee, "id", None) in cache[manager_id]


@register.filter(name="decides_on_document")
def decides_on_document(user, document):
    """Are the approve and reject buttons of ``document`` for ``user``?"""
    from horilla_documents.decisions import decides_on_documents_of

    return decides_on_documents_of(user, document.employee_id)


@register.filter(name="may_decide")
def may_decide(user, record):
    """
    Is the approve button of ``record`` for ``user``? Not on an own request, see
    ``horilla.own_request``; the view decides.
    """
    from horilla.own_request import may_decide as rule

    return rule(user, record)


@register.filter(name="is_reportingmanager")
def is_reportingmanager(user):
    """

    This method will return true if the user employee profile is reporting manager to any employee
    """
    employee = _get_employee_of_user(user)
    return EmployeeWorkInformation.objects.filter(
        reporting_manager_id=employee
    ).exists()


@register.filter(name="is_leave_approval_manager")
def is_leave_approval_manager(user):
    """
    This method will return true if the user is comes in MultipleApprovalCondition model as approving manager
    """
    if hasattr(user, "_horilla_is_leave_approval_manager_cache"):
        return user._horilla_is_leave_approval_manager_cache
    employee = _get_employee_of_user(user)
    manager = (
        MultipleApprovalManagers.objects.entire()
        .filter(employee_id=employee.id)
        .exists()
        if employee
        else False
    )
    user._horilla_is_leave_approval_manager_cache = manager
    return manager


@register.filter(name="check_manager")
def check_manager(user, instance):
    try:
        if isinstance(instance, Employee):
            return instance.employee_work_info.reporting_manager_id == user.employee_get
        return (
            user.employee_get
            == instance.employee_id.employee_work_info.reporting_manager_id
        )
    except:
        return False


@register.filter(name="filtersubordinates")
def filtersubordinates(user):
    """
    This method returns true if the user employee has corresponding related reporting manager object in EmployeeWorkInformation model
    args:
        user    : request.user
    """

    employee = user.employee_get
    employee_manages = employee.reporting_manager.all()
    return employee_manages.exists()


@register.filter(name="tag_label")
def tag_label(field, labels):
    """Filter-tag label: the display-ready one from humanize_filter_tags if
    it has one, else the generic key-derived label."""
    if labels and field in labels:
        return labels[field]
    return filter_field(field)


@register.filter(name="tag_value")
def tag_value(value):
    """Filter-tag value: leave display-ready text (FriendlyTagText) as is."""
    from base.methods import FriendlyTagText

    if isinstance(value, FriendlyTagText):
        return str(value)
    return filter_field(value)


@register.filter(name="tag_extra")
def tag_extra(field, extras):
    """Extra query key(s) a merged tag's clear (x) must also clear."""
    return (extras or {}).get(field, "")


@register.filter(name="filter_field")
def filter_field(value):
    if value.endswith("_id"):
        value = value[:-3]
    if value.endswith("_ids"):
        value = value[:-4]
    splitted = value.split("__")
    if splitted[-1] == "is_active":
        # Filter tags read "Active: True", also for related lookups such as
        # employee_id__is_active.
        return "Active"
    if splitted[-1] in ("gte", "lte", "gt", "lt") and len(splitted) > 1:
        # never surface the lookup operator itself as the label
        suffix = {"gte": "From", "gt": "From", "lte": "To", "lt": "To"}[splitted[-1]]
        return f"{splitted[-2].replace('_', ' ').capitalize()} ({suffix})"

    return splitted[-1].replace("_", " ").capitalize()


@register.filter(name="user_perms")
def user_perms(perms):
    """
    permission names return method
    """
    return json.dumps(list(perms.values_list("codename", flat="True")))


@register.filter(name="all_user_perms")
def all_user_perms(user):
    """
    Return JSON list of effective permission codenames for a user for the
    currently selected company (group assignments + direct user permissions).
    """
    if not user:
        return json.dumps([])
    from base.auth_backends import get_effective_permission_codenames

    return json.dumps(get_effective_permission_codenames(user))


@register.filter(name="company_user_groups")
def company_user_groups(user):
    """
    Groups assigned to the user in the currently selected company.
    """
    from base.auth_backends import get_user_groups_for_company

    if not user:
        return []
    return list(get_user_groups_for_company(user))


@register.filter(name="abs_value")
def abs_value(value):
    """
    permission names return method
    """
    return abs(value)


@register.filter(name="startswith")
def startswith(value, arg):
    """Checks if the value starts with the provided argument."""
    return value.startswith(arg)


@register.filter(name="has_content")
def has_content(value):
    """Returns True if the input string has non-whitespace content."""
    if isinstance(value, str):
        return bool(value.strip())
    return True


_RAW_CRUMB = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)+")


def readable_crumb_name(name):
    """A crumb that is still a raw URL word ("face-detection-settings") reads as words ("Face Detection Settings")."""
    name = str(name or "")
    if _RAW_CRUMB.fullmatch(name):
        return " ".join(word.capitalize() for word in re.split(r"[-_]", name))
    return name


@register.filter(name="unique_breadcrumbs")
def unique_breadcrumbs(breadcrumbs):
    """Show every crumb by a readable name, and drop later crumbs that share a name with an earlier one."""
    seen = set()
    unique = []
    for crumb in breadcrumbs:
        name = readable_crumb_name(crumb.get("name"))
        if name not in seen:
            seen.add(name)
            unique.append({**crumb, "name": name})
    return unique


@register.filter(name="crumb_url")
def crumb_url(url):
    """
    A crumb's link, marked as a crumb click (``breadcrumb_nav=true``) so the
    trail steps back to it instead of adding the page as a new step.
    """
    url = str(url or "")
    if not url or "breadcrumb_nav=" in url:
        return url
    return f"{url}{'&' if '?' in url else '?'}breadcrumb_nav=true"


@register.filter(name="collapse_breadcrumbs")
def collapse_breadcrumbs(crumbs, threshold=4):
    """
    Group a long trail for display: the first crumb, the steps in between folded into a "+N"
    list, and the last two (the parent and the page itself). A trail of ``threshold`` or fewer
    is left whole.
    """
    crumbs = list(crumbs)
    if len(crumbs) <= int(threshold):
        return {
            "collapsed": False,
            "all": crumbs,
            "first": None,
            "hidden": [],
            "tail": [],
        }
    return {
        "collapsed": True,
        "all": crumbs,
        "first": crumbs[0],
        "hidden": crumbs[1:-2],
        "tail": crumbs[-2:],
    }


@register.filter(name="readable")
def readable(value):
    try:
        value = value.replace("_", " ").replace("id", "").title()
    except:
        value = value
    return value


@register.simple_tag(takes_context=True)
def general_section_main(context):
    user = context["request"].user

    if not user.is_authenticated:
        return False

    return any(
        [
            user.has_perm("base.change_announcementexpire"),
            user.has_perm("base.view_dynamicpagination"),
            user.has_perm("horilla_audit.view_accountblockunblock"),
            user.has_perm("offboarding.change_offboardinggeneralsetting"),
            user.has_perm("attendance.change_attendancegeneralsetting"),
            user.has_perm("payroll.change_payrollgeneralsetting"),
            user.has_perm("employee.change_employeegeneralsetting"),
            user.has_perm("payroll.change_encashmentgeneralsettings"),
            user.has_perm("horilla_audit.view_historytrackingfields"),
            user.has_perm("payroll.view_payrollsettings"),
            user.has_perm("auth.view_permission"),
            user.has_perm("auth.view_group"),
            user.has_perm("base.view_company"),
            user.has_perm("base.view_tags"),
            user.has_perm("employee.view_employeetag"),
            user.has_perm("horilla_audit.view_audittag"),
            user.has_perm("base.view_dynamicemailconfiguration"),
            user.has_perm("horilla_backup.view_googledrivebackup"),
        ]
    )


@register.simple_tag(takes_context=True)
def general_section(context):
    user = context["request"].user

    if not user.is_authenticated:
        return False

    return any(
        [
            user.has_perm("base.change_announcementexpire"),
            user.has_perm("base.view_dynamicpagination"),
            user.has_perm("horilla_audit.view_accountblockunblock"),
            user.has_perm("offboarding.change_offboardinggeneralsetting"),
            user.has_perm("attendance.change_attendancegeneralsetting"),
            user.has_perm("payroll.change_payrollgeneralsetting"),
            user.has_perm("employee.change_employeegeneralsetting"),
            user.has_perm("payroll.change_encashmentgeneralsettings"),
            user.has_perm("horilla_audit.view_historytrackingfields"),
            user.has_perm("payroll.view_payrollsettings"),
        ]
    )


@register.simple_tag(takes_context=True)
def employee_section(context):
    user = context["request"].user

    if not user.is_authenticated:
        return False

    return any(
        [
            user.has_perm("base.view_worktype"),
            user.has_perm("base.view_rotatingworktype"),
            user.has_perm("base.view_employeeshift"),
            user.has_perm("base.view_rotatingshift"),
            user.has_perm("base.view_employeeshiftschedule"),
            user.has_perm("base.view_employeetype"),
            user.has_perm("employee.view_actiontype"),
            user.has_perm("employee.view_employeetag"),
        ]
    )


@register.simple_tag(takes_context=True)
def attendance_section(context):
    user = context["request"].user

    if not user.is_authenticated:
        return False

    return any(
        [
            user.has_perm("attendance.view_attendancevalidationcondition"),
            user.has_perm("base.view_biometricattendance"),
            user.has_perm("attendance.add_attendance"),
            user.has_perm("geofencing.add_geofencing"),
            user.has_perm("facedetection.add_facedetection"),
        ]
    )


@register.simple_tag(takes_context=True)
def show_section(context):
    user = context["request"].user

    if not user.is_authenticated:
        return False

    return any(
        [
            user.has_perm("attendance.view_attendancevalidationcondition"),
            user.has_perm("helpdesk.view_departmentmanager"),
            user.has_perm("helpdesk.view_tickettype"),
            user.has_perm("employee.view_employeetag"),
            user.has_perm("pms.add_bonuspointsetting"),
            user.has_perm("payroll.view_payslipautogenerate"),
            user.has_perm("leave.add_restrictleave"),
            user.has_perm("base.view_biometricattendance"),
            user.has_perm("attendance.add_attendance"),
            user.has_perm("geofencing.add_geofencing"),
            user.has_perm("facedetection.add_facedetection"),
            user.has_perm("recruitment.view_recruitment"),
            user.has_perm("recruitment.view_rejectreason"),
            user.has_perm("recruitment.add_recruitment"),
            user.has_perm("recruitment.add_linkedinaccount"),
            user.has_perm("horilla_audit.view_accountblockunblock"),
            user.has_perm("offboarding.change_offboardinggeneralsetting"),
            user.has_perm("attendance.change_attendancegeneralsetting"),
            user.has_perm("payroll.change_payrollgeneralsetting"),
            user.has_perm("employee.change_employeegeneralsetting"),
            user.has_perm("payroll.change_encashmentgeneralsettings"),
            user.has_perm("payroll.view_payrollsettings"),
            user.has_perm("auth.view_permission"),
            user.has_perm("auth.view_group"),
            user.has_perm("horilla_audit.view_audittag"),
            user.has_perm("horilla_backup.view_googledrivebackup"),
            user.has_perm("horilla_ldap.add_ldapsettings"),
            user.has_perm("horilla_ldap.update_ldapsettings"),
            user.has_perm("employee.view_actiontype"),
            user.has_perm("base.view_tags"),
            user.has_perm("whatsapp.view_whatsappcredientials"),
            user.has_perm("base.view_company"),
            user.has_perm("base.view_tags"),
            user.has_perm("base.view_dynamicemailconfiguration"),
            user.has_perm("base.view_department"),
            user.has_perm("base.view_jobposition"),
            user.has_perm("base.view_jobrole"),
            user.has_perm("base.view_worktype"),
            user.has_perm("base.view_rotatingworktype"),
            user.has_perm("base.view_employeeshift"),
            user.has_perm("base.view_rotatingshift"),
            user.has_perm("base.view_employeeshiftschedule"),
            user.has_perm("base.view_employeetype"),
            user.has_perm("base.change_announcementexpire"),
            user.has_perm("base.view_dynamicpagination"),
            user.has_perm("horilla_backup.view_googledrivebackup"),
            user.has_perm("recruitment.view_linkedinaccount"),
            user.has_perm("horilla_ldap.add_ldapsettings"),
            user.has_perm("horilla_ldap.update_ldapsettings"),
            user.has_perm("horilla_meet.view_googlecloudcredential"),
            user.has_perm("whatsapp.add_whatsappcredientials"),
            user.has_perm("horilla_theme.view_horillacolortheme"),
        ]
    )


@register.simple_tag(takes_context=True)
def settings_menu(context):

    request = context.get("request")
    if request is None:
        return []
    return get_settings_menu(request)


@register.simple_tag(takes_context=True)
def settings_search_index(context):
    """
    Build the settings search index dynamically from the settings_registry.

    An item the person cannot see in the menu (its ``accessibility`` says no) is not searchable
    either, so a page that is hidden is not offered through search.

    Each item in a sidebar class can declare a ``search_entries`` list of
    ``{"text": ..., "description": ...}`` dicts for field-level search
    granularity.  Items without ``search_entries`` fall back to a single
    page-level entry using the item label.

    To add new searchable fields for a settings page, open the relevant
    ``<app>/sidebar.py``, find the item dict, and add/extend its
    ``search_entries`` list — no changes needed anywhere else.
    """
    import json

    from horilla.menu.settings_menu import settings_registry

    entries = []
    seen = set()  # (text_lower, url) pairs — prevents exact duplicates
    request = context.get("request")

    for cls in settings_registry._entries:
        obj = cls()
        section = str(getattr(obj, "title", ""))
        for item in getattr(obj, "items", []):
            if request is not None:
                try:
                    if not settings_registry._item_visible(item, request):
                        continue
                except Exception:
                    # An accessibility check that fails must not break the search box.
                    pass
            page = str(item.get("label", ""))
            try:
                url = str(item.get("url", ""))
            except Exception:
                continue
            if not page or not url:
                continue

            search_entries = item.get("search_entries", [])
            if search_entries:
                for entry in search_entries:
                    text = str(entry.get("text", ""))
                    description = str(entry.get("description", ""))
                    key = (text.lower(), url)
                    if not text or key in seen:
                        continue
                    seen.add(key)
                    anchor = str(entry.get("anchor", ""))
                    entries.append(
                        {
                            "text": text,
                            "description": description,
                            "section": section,
                            "page": page,
                            "url": f"{url}#{anchor}" if anchor else url,
                        }
                    )
            else:
                # Fallback: page label only (no field-level granularity yet)
                key = (page.lower(), url)
                if key not in seen:
                    seen.add(key)
                    entries.append(
                        {
                            "text": page,
                            "description": "",
                            "section": section,
                            "page": page,
                            "url": url,
                        }
                    )

    return json.dumps(entries, ensure_ascii=False)


@register.filter(name="config_perms")
def config_perms(user):
    from django.apps import apps

    app_permissions = {
        "leave": ["leave.view_restrictleave"],
        "base": [
            "base.add_holidays",
            "base.change_holidays",
            "base.add_companyleaves",
            "base.change_companyleaves",
            "base.add_horillamailtemplates",
            "base.view_horillamailtemplates",
        ],
    }
    for app, perms in app_permissions.items():
        if apps.is_installed(app):
            for perm in perms:
                if user.has_perm(perm):
                    return True
    return False


@register.filter
def escapejs_template(value):
    """
    ``escapejs`` for text written inside a JavaScript template literal: also
    escapes ``$``, which ``escapejs`` leaves alone and which starts ``${...}``.
    """
    return mark_safe(escapejs(value).replace("$", "\\u0024"))


@register.filter("may_write_record")
def may_write_record_filter(record):
    """May the signed-in user change or delete this record, which can count for several
    companies?"""
    from horilla.company_scope import may_write_record
    from horilla.horilla_middlewares import _thread_locals

    request = getattr(_thread_locals, "request", None)
    return request is None or may_write_record(request.user, record)
