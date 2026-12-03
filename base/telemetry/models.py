import secrets
import uuid

from django.conf import settings
from django.db import models

from base.telemetry.schema import TERMS_VERSION
from horilla.models import NoPermissionModel


class HorillaTelemetrySettings(NoPermissionModel, models.Model):
    """Installation-scoped singleton. Not a Company field."""

    installation_id = models.UUIDField(null=True, blank=True, unique=True)
    # Trend report (opt-in): carries a random installation ID so Horilla can follow
    # this installation over time. Off until a superuser switches it on.
    ping_enabled = models.BooleanField(default=False)
    # Anonymous usage statistics (default on): the same technical facts with no
    # installation ID. Counted on arrival, so no row can be tied back to this install.
    anonymous_stats_enabled = models.BooleanField(default=True)
    last_stats_at = models.DateTimeField(null=True, blank=True)
    last_stats_ok = models.BooleanField(null=True, blank=True)
    # "pending" until the terms are accepted. Kept for older rows; whether the dialog
    # shows is decided by terms_version (see needs_terms).
    prompt_state = models.CharField(max_length=16, default="pending")
    # The record of acceptance: who, when and which text (GDPR Art 7(1)).
    prompt_answered_at = models.DateTimeField(null=True, blank=True)
    prompt_answered_by = models.CharField(max_length=150, blank=True, default="")
    terms_version = models.CharField(max_length=16, blank=True, default="")
    # Version notices (Channel C): on by default. Identifier-free; a superuser
    # can switch it off here, and HORILLA_VERSION_CHECK=0 forbids it outright.
    version_check_enabled = models.BooleanField(default=True)
    deletion_token = models.CharField(max_length=64, blank=True, default="")
    last_ping_at = models.DateTimeField(null=True, blank=True)
    last_ping_ok = models.BooleanField(null=True, blank=True)
    last_horilla_version_sent = models.CharField(max_length=32, blank=True, default="")
    advisory_current_version = models.CharField(max_length=32, blank=True, default="")
    advisory_url = models.URLField(blank=True, default="")
    advisory_dismissed_version = models.CharField(max_length=32, blank=True, default="")
    last_advisory_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Installation intelligence"

    def __str__(self):
        return f"telemetry {self.installation_id or 'unset'}"

    @classmethod
    def load(cls, create=True):
        obj = cls.objects.filter(pk=1).first()
        if obj is None and create:
            obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def ensure_installation_id(self):
        dirty = False
        raw = getattr(settings, "HORILLA_INSTALLATION_ID", "") or ""
        if raw:
            try:
                parsed = uuid.UUID(str(raw))
                if self.installation_id != parsed:
                    self.installation_id = parsed
                    dirty = True
            except ValueError:
                if self.installation_id is None:
                    self.installation_id = uuid.uuid4()
                    dirty = True
        elif self.installation_id is None:
            self.installation_id = uuid.uuid4()
            dirty = True
        if not self.deletion_token:
            self.deletion_token = secrets.token_urlsafe(32)
            dirty = True
        if dirty:
            self.save(update_fields=["installation_id", "deletion_token"])
        return self.installation_id

    def regenerate_installation_id(self):
        self.installation_id = uuid.uuid4()
        self.deletion_token = secrets.token_urlsafe(32)
        self.last_ping_at = None
        self.last_ping_ok = None
        self.last_horilla_version_sent = ""
        self.save()
        return self.installation_id

    def forget_installation(self):
        """Drop the local identity after a confirmed remote erasure.

        Without this the weekly heartbeat re-creates the record the admin just
        asked to erase, using the same installation_id -- so the erasure only
        appears to have worked until the next Monday.
        """
        self.installation_id = None
        self.deletion_token = ""
        self.ping_enabled = False
        # Someone who erases their history wants sharing to stop, not to carry on
        # anonymously from next Monday. They can switch it back on.
        self.anonymous_stats_enabled = False
        self.last_ping_at = None
        self.last_ping_ok = None
        self.last_horilla_version_sent = ""
        self.save()

    def needs_terms(self) -> bool:
        """True until a superuser has accepted the current terms and privacy notice."""
        return self.terms_version != TERMS_VERSION

    def accept_terms(self, user, anonymous_stats: bool, trend_report: bool) -> None:
        """Record the acceptance and the two sharing choices made with it."""
        from django.utils import timezone

        self.anonymous_stats_enabled = bool(anonymous_stats)
        self.ping_enabled = bool(trend_report)
        self.prompt_state = "accepted"
        self.terms_version = TERMS_VERSION
        self.prompt_answered_at = timezone.now()
        getter = getattr(user, "get_username", None)
        self.prompt_answered_by = str((getter() if callable(getter) else "") or "")[
            :150
        ]
        if self.ping_enabled:
            self.ensure_installation_id()
        self.save()
