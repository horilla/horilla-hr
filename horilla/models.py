"""
models.py
=========

This module defines the abstract base model `HorillaModel` for the Horilla HRMS project.
The `HorillaModel` provides common fields and functionalities for other models within
the application, such as tracking creation and modification timestamps and user
information, audit logging, and active/inactive status management.
"""

import html
import re
from uuid import uuid4

from auditlog.models import AuditlogHistoryField
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.fields.files import FieldFile
from django.urls import reverse
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from horilla.horilla_middlewares import _thread_locals
from horilla.inherit.model_inherit import EXTENSION_REGISTRY, HorillaModelBase
from horilla_auth.models import HorillaUser
from horilla_views.cbv_methods import render_template


@property
def url(self: FieldFile):
    """
    Custom url attribute/property
    """
    try:
        self._require_file()
    except Exception as e:
        return reverse("404")
    return self.storage.url(self.name)


setattr(FieldFile, "url", url)


# Characters a browser drops from inside a URL scheme ("java\tscript:"), and
# C0 controls generally. Removed from a third copy of the value before it is
# matched, so they cannot split a pattern.
_URL_IGNORED_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# Where an attribute name can begin inside a tag: after whitespace, a "/"
# (`<b/_=...>`), a quote that closed the previous value (`<b title="x"_=...>`),
# or the tag's own "<"/">" when the markup is fragmentary. Anchoring the
# attribute patterns here keeps ordinary words ("max-x-width", "snake_case=")
# from matching while every position a parser accepts is still covered.
_ATTR_START = r"(?:^|(?<=[\s/\"'`<>]))"

_XSS_PATTERNS = [
    r"<\s*script\b",  # <script, closed or not
    r"(?:java|vb)script\s*:",  # javascript: / vbscript: pseudo-protocols
    r"data\s*:\s*text/html",  # an HTML document smuggled in a data: URL
    r"on\w+\s*=",  # inline event handlers (onclick, onload, etc.)
    r"<\s*(embed|object|iframe|svg|math|link|meta|base|form)\b",  # active content
    r"on\w+\s*=\s*['\"]?\s*(eval|setTimeout|setInterval|new\s+Function|XMLHttpRequest|fetch|\$\s*\()[^>]*",  # JS API abuse
    # file:// anywhere is a local-file read once the document reaches
    # wkhtmltopdf, and has no legitimate use in user-authored content.
    r"file\s*:\s*/\s*/",
    # Attributes that run code through the libraries loaded on every page.
    # hyperscript reads `_`, `script` and `data-script`
    # (`<b _="on load call alert(1)">` needs no "on...=" handler at all).
    _ATTR_START + r"(?:data-)?(?:_+|script)\s*=",
    # htmx reads every hx-* attribute and its data-hx-* alias: hx-on::load,
    # hx-on:click, hx-trigger="load" with hx-get/hx-post, hx-vals="js:...".
    # No user-authored text has a reason to carry one.
    _ATTR_START + r"(?:data-)?hx-[\w:.\-]+\s*=",
    # Alpine / Vue style directives (x-data, x-on:click, v-html, @click).
    _ATTR_START + r"(?:x|v)-[a-z]+(?:[:.@][\w:.\-]*)?\s*=",
    _ATTR_START + r"@[a-z][\w:.\-]*\s*=",
]
_XSS_RE = re.compile("|".join(_XSS_PATTERNS), re.IGNORECASE | re.DOTALL)


def has_xss(value: str) -> bool:
    """Detect common XSS attempts (scripts, event handlers, js URLs, active
    content, and the attributes htmx / hyperscript execute).

    This is a write-time blocklist and defence in depth only: output that
    reaches a page must still be escaped or sanitised (see
    horilla_views.html_safety.safe_cell).
    """
    if not isinstance(value, str):
        return False

    # Decode HTML entities so obfuscated payloads (e.g. "jav&#x61;script:")
    # are matched after the browser would have decoded them. Decode twice to
    # catch double-encoded variants (e.g. "&amp;#x61;").
    decoded = html.unescape(html.unescape(value))
    compact = _URL_IGNORED_CHARS.sub("", decoded)

    # Every tag pattern matches the OPENING tag only. Requiring a closing tag,
    # or even a closing ">", is a bypass: `<script>fetch("file:///etc/passwd")`
    # with no `</script>` slipped through the previous
    # `<script.*?>.*?</script>` pattern, while an HTML parser runs an unclosed
    # script to end-of-document. That mattered most in generate_pdf, where the
    # body reaches wkhtmltopdf with --enable-local-file-access, turning it into
    # a local file read and exfiltration (GHSA-cjr4-rrp6-g72j).
    #
    # A word boundary after the tag name keeps `<scriptural>` and `<linked>`
    # from matching, so ordinary prose is unaffected.
    return any(_XSS_RE.search(candidate) for candidate in (value, decoded, compact))


def xss_field_errors(instance, exclude=None) -> dict:
    """
    Run has_xss over every CharField and TextField of a model instance and
    return {field_name: ValidationError} for the ones that fail. Fields listed
    in `exclude` or in the model's `xss_exempt_fields` are skipped.
    """
    errors = {}
    total_exclude = set(exclude or []).union(getattr(instance, "xss_exempt_fields", []))
    for field in instance._meta.get_fields():
        if (
            isinstance(field, (models.CharField, models.TextField))
            and field.name not in total_exclude
        ):
            value = getattr(instance, field.name, None)
            if value and has_xss(value):
                errors[field.name] = ValidationError(
                    _("Potential XSS content detected.")
                )
    return errors


class XssValidatedModelMixin:
    """
    The XSS check HorillaModel applies, for models that do not inherit it.

    Plain `models.Model` subclasses skipped has_xss entirely, so text from
    anonymous or low-privilege users (anonymous feedback, OKR comments, key
    result notes, work information) was stored as given. The check runs in
    clean_fields() (so a ModelForm reports it against the field) and again in
    save() (so a direct .save() or a serializer cannot skip it). Only the XSS
    check runs at save time; Django's other field validation is left to the
    callers that already ask for it, as in HorillaModel.save().

    List it before models.Model in the bases.
    """

    def clean_fields(self, exclude=None):
        errors = xss_field_errors(self, exclude)
        try:
            super().clean_fields(exclude=exclude)
        except ValidationError as e:
            errors = e.update_error_dict(errors)
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        errors = xss_field_errors(self)
        if errors:
            raise ValidationError(errors)
        super().save(*args, **kwargs)


def upload_path(instance, filename):
    """
    Generates a unique file path for uploads in the format:
    app_label/model_name/field_name/originalfilename-uuid.ext
    """
    ext = filename.split(".")[-1]
    base_name = ".".join(filename.split(".")[:-1]) or "file"
    unique_name = f"{slugify(base_name)}-{uuid4().hex[:8]}.{ext}"

    # Try to find which field is uploading this file
    field_name = next(
        (
            k
            for k, v in instance.__dict__.items()
            if hasattr(v, "name") and v.name == filename
        ),
        None,
    )

    app_label = instance._meta.app_label
    model_name = instance._meta.model_name

    if field_name:
        return f"{app_label}/{model_name}/{field_name}/{unique_name}"
    return f"{app_label}/{model_name}/{unique_name}"


class HorillaModel(models.Model, metaclass=HorillaModelBase):
    """
    An abstract base model that includes common fields and functionalities
    for models within the Horilla application.
    """

    created_at = models.DateTimeField(
        auto_now_add=True,
        null=True,
        blank=True,
        verbose_name=_("Created At"),
    )
    created_by = models.ForeignKey(
        HorillaUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("Created By"),
    )

    modified_by = models.ForeignKey(
        HorillaUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("Modified By"),
        related_name="%(class)s_modified_by",
    )
    horilla_history = AuditlogHistoryField()
    objects = models.Manager()
    is_active = models.BooleanField(default=True, verbose_name=_("Active"))

    @property
    def get_created_at_date(self):
        """
        get_created_at_date
        """
        return self.created_at.date()

    class Meta:
        """
        Meta class for HorillaModel
        """

        abstract = True

    def save(self, *args, **kwargs):
        """
        Override the save method to automatically set the created_by and
        modified_by fields based on the current request user.
        """
        # XSS validation runs on EVERY write, not only through a ModelForm.
        #
        # clean_fields() below is the only place has_xss() is applied, and it
        # reaches a save only via full_clean(). full_clean() used to be called
        # here, but was commented out during an unrelated CBV merge, which
        # silently reduced the check to ModelForm submissions alone. Every DRF
        # serializer.save() and every direct .save() then stored raw markup --
        # reported as GHSA-rf47-2qgf-qq4j, a bypass of CVE-2025-59525 that
        # re-opened the sink of CVE-2025-59832.
        #
        # clean_fields() is called directly rather than restoring full_clean().
        # full_clean() also runs clean(), validate_unique() and
        # validate_constraints() over every field, and code written in the
        # years it was disabled has come to rely on saves that would not pass
        # it -- turning it back on globally would reject writes that work
        # today. This is the narrow version: the security check, nothing else.
        self.clean_fields()

        request = getattr(_thread_locals, "request", None)

        if request:
            user = request.user

            # Asked of the class: on the instance it would load the user, and a
            # row prepared elsewhere (the sample data files) can name one that
            # does not exist here.
            if (
                hasattr(type(self), "created_by")
                and hasattr(self._meta.get_field("created_by"), "related_model")
                and self._meta.get_field("created_by").related_model == HorillaUser
            ):
                if request and not self.pk:
                    if user.is_authenticated:
                        self.created_by = user

            if request and not request.user.is_anonymous:
                self.modified_by = user

        super(HorillaModel, self).save(*args, **kwargs)

    def clean_fields(self, exclude=None):
        errors = xss_field_errors(self, exclude)

        # Get the list of fields to exclude from validation
        total_exclude = set(exclude or []).union(getattr(self, "xss_exempt_fields", []))

        # Run each field's own validators too (validators=[...]); skipping them
        # left every model-level validator inert.
        #
        # Only validators, and only on values that were given. Whether a field
        # is required is for a form to say, and the allowed values of a field
        # are not always its model `choices`: code creates incomplete rows on
        # purpose (the global attendance setting and the default payroll
        # settings have no company, `Company(company=...)` is saved without an
        # icon in nearly every test), and `resolution` takes values such as
        # "split:P+UL" that are not in its choices. Django's full pass reported
        # all of these, which made the login page of a fresh install answer 500
        # and left the demo seed without a company.
        for field in self._meta.concrete_fields:
            if field.name in total_exclude or not field.validators:
                continue
            value = getattr(self, field.attname, None)
            if value in field.empty_values:
                continue
            try:
                field.run_validators(field.to_python(value))
            except ValidationError as e:
                errors[field.name] = e

        if errors:
            raise ValidationError(errors)

    def get_verbose_name(self):
        return self._meta.verbose_name

    def get_verbose_name_plural(self):
        return self._meta.verbose_name_plural

    def get_model_history(self):
        """
        returns the history button column
        """

        return render_template(
            path="generic/history_col.html",
            context={"instance": self},
        )

    def get_history_url(self):
        """
        URL for opening this instance's history sidebar
        """
        return (
            reverse("generic-history", kwargs={"pk": self.pk})
            + f"?model={self._meta.app_label}.{self._meta.model_name}"
        )

    @classmethod
    def find(cls, object_id):
        """
        Find an object of this class by its ID.
        """
        try:
            obj = cls.objects.filter(id=object_id).first()
            return obj
        except Exception as e:
            # Log the exception if needed
            return None

    @classmethod
    def activate_deactivate(cls, object_id):
        """
        Toggle the is_active status of an object of this class.
        """
        obj = cls.find(object_id)
        if obj:
            obj.is_active = not obj.is_active
            obj.save()

    @classmethod
    def get_verbose_name_related_field(cls, field_path):
        """
        Traverse related fields to get verbose_name using Django's _meta API.
        Example: "employee_id__employee_work_info__reporting_manager_id"
        """
        parts = field_path.split("__")
        instance_model = cls

        for part in parts[:-1]:
            field = instance_model._meta.get_field(part)
            instance_model = field.remote_field.model

        final_field = instance_model()._meta.get_field(parts[-1])
        return final_field.verbose_name


class NoPermissionModel:
    _no_permission_model = True
