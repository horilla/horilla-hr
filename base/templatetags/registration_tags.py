import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

# A link in a message from Horilla becomes clickable only when it goes to one of Horilla's own places, and
# only with characters that cannot close an attribute. Everything else stays plain text.
_ALLOWED = (
    "https://docs.horilla.com",
    "https://github.com/horilla/",
    "https://hub.docker.com/r/horilla/",
)
_URL = re.compile(r"https://[A-Za-z0-9._~:/?#%=+\-]+")


def _allowed(url: str) -> bool:
    for base in _ALLOWED:
        if url == base or (
            url.startswith(base) and (base.endswith("/") or url[len(base)] in "/?#")
        ):
            return True
    return False


@register.filter(name="chat_links")
def chat_links(value):
    """Escape a message from Horilla, then make its Horilla links clickable (opening in a new tab)."""
    text = escape(str(value or ""))

    def link(match):
        url = match.group(0)
        trail = ""
        while url and url[-1] in ".,:;)":
            trail, url = url[-1] + trail, url[:-1]
        if not _allowed(url):
            return match.group(0)
        return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>{trail}'

    return mark_safe(_URL.sub(link, text))


@register.filter(name="picked_ids")
def picked_ids(value):
    """The ids chosen in a form field, as a set of strings: handles one value, a list, or model objects."""
    if value is None or value == "":
        return set()
    items = value if isinstance(value, (list, tuple, set)) else [value]
    return {str(getattr(item, "pk", item)) for item in items}


@register.simple_tag(name="registration_css")
def registration_css():
    """The stylesheet's address with a version taken from its content. Static files are served with a
    one-year immutable cache under a fixed name, so without this a browser keeps the old stylesheet
    after an upgrade and shows new pages with old styling."""
    return _css_url()


def _css_url():
    global _CSS
    if _CSS is None:
        import hashlib
        from pathlib import Path

        from django.templatetags.static import static

        base = static("base/registration/registration.css")
        path = (
            Path(__file__).resolve().parent.parent
            / "static"
            / "base"
            / "registration"
            / "registration.css"
        )
        try:
            version = hashlib.sha1(path.read_bytes()).hexdigest()[:10]
        except OSError:
            version = "0"
        _CSS = f"{base}?v={version}"
    return _CSS


_CSS = None


@register.simple_tag(name="registration_applies")
def registration_applies():
    """Whether the Register step is part of setup here (False when the operator switched it off)."""
    from base.registration import client

    return client.applies()


@register.simple_tag(name="privacy_policy_url")
def privacy_policy_url():
    """The address of the full privacy policy (https only; an operator may point it at their own)."""
    from django.conf import settings

    from base.registration.schema import PRIVACY_POLICY_URL

    url = getattr(settings, "HORILLA_REGISTRATION_NOTICE_URL", "") or ""
    return url if url.startswith("https://") else PRIVACY_POLICY_URL
