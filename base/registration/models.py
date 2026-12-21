import secrets
import uuid

from django.db import models
from django.utils import timezone

from base.registration.schema import (
    COMPATIBLE_NOTICE_VERSIONS,
    NOTICE_VERSION,
    SIZE_CHOICES,
    USAGE_CHOICES,
)
from horilla.models import NoPermissionModel


class InstallRegistration(NoPermissionModel, models.Model):
    """Installation-scoped singleton: who runs this installation, as they told us.

    Kept apart from HorillaTelemetrySettings on purpose: the usage statistics carry no
    personal details, this record is nothing but personal details.
    """

    installation_id = models.UUIDField(default=uuid.uuid4, editable=False)
    full_name = models.CharField(max_length=150, blank=True, default="")
    email = models.EmailField(max_length=254, blank=True, default="")
    phone = models.CharField(max_length=40, blank=True, default="")
    company_name = models.CharField(max_length=150, blank=True, default="")
    country = models.CharField(max_length=80, blank=True, default="")
    company_size = models.CharField(
        max_length=12, choices=SIZE_CHOICES, blank=True, default=""
    )
    usage = models.CharField(
        max_length=16, choices=USAGE_CHOICES, blank=True, default=""
    )
    # No longer asked or sent (2.6.3). The column stays so an image that is rolled back still finds it; it is not used.
    contact_ok = models.BooleanField(default=False)
    notice_version = models.CharField(max_length=16, blank=True, default="")
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.CharField(max_length=150, blank=True, default="")
    # Proof of ownership for the record Horilla holds: it travels in a header, Horilla keeps only
    # a hash, and without it the record can be neither overwritten nor erased.
    deletion_token = models.CharField(
        max_length=64, blank=True, default="", editable=False
    )
    # True for installations created through the setup wizard: until they register, the
    # administrator is sent to the registration page. Existing installations only get a reminder.
    required = models.BooleanField(default=False)
    # pending -> sent, or rejected when the server refused the data (the admin can correct it).
    status = models.CharField(max_length=10, default="pending")
    attempts = models.PositiveIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=120, blank=True, default="")

    class Meta:
        verbose_name = "Installation registration"

    def __str__(self):
        return f"registration {self.installation_id} ({self.status})"

    @classmethod
    def load(cls, create=True):
        obj = cls.objects.filter(pk=1).first()
        if obj is None and create:
            obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def is_complete(self) -> bool:
        """The registration form was submitted for the current notice text."""
        return bool(self.accepted_at) and (
            self.notice_version == NOTICE_VERSION
            or self.notice_version in COMPATIBLE_NOTICE_VERSIONS
        )

    def forget(self) -> None:
        """Drop the details and the identity after Horilla confirmed the erasure."""
        for key in (
            "full_name",
            "email",
            "phone",
            "company_name",
            "country",
            "company_size",
            "usage",
            "notice_version",
            "accepted_by",
            "last_error",
        ):
            setattr(self, key, "")
        self.contact_ok = False
        self.accepted_at = None
        self.installation_id = uuid.uuid4()
        self.deletion_token = ""
        SupportMessage.objects.all().delete()  # their subjects and sender names went with the registration
        # Erasing is a choice, so it must not trap the administrator behind the gate.
        self.required = False
        self.status = "pending"
        self.attempts = 0
        self.next_attempt_at = self.sent_at = self.last_attempt_at = None
        self.save()

    def record(self, data: dict, user) -> None:
        """Store the submitted details and reset the sending state."""
        for key in (
            "full_name",
            "email",
            "phone",
            "company_name",
            "country",
            "company_size",
            "usage",
        ):
            setattr(self, key, (data.get(key) or "").strip())
        self.notice_version = NOTICE_VERSION
        self.accepted_at = timezone.now()
        getter = getattr(user, "get_username", None)
        self.accepted_by = str((getter() if callable(getter) else "") or "")[:150]
        if not self.deletion_token:
            self.deletion_token = secrets.token_urlsafe(32)
        self.status = "pending"
        self.attempts = 0
        self.next_attempt_at = None
        self.last_error = ""
        self.save()


class SupportMessage(NoPermissionModel, models.Model):
    """A record that this installation wrote to Horilla, so the administrator can see what was sent.

    It keeps the reference and the subject, never the message text: the text lives with the helpdesk.
    """

    reference = models.CharField(max_length=20)
    topic = models.CharField(max_length=16)
    subject = models.CharField(max_length=120)
    sent_by = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Support message"

    def __str__(self):
        return f"{self.reference} {self.subject}"
