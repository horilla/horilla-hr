import os
import secrets

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _


class FaceDetection(models.Model):
    """The company's face policy; a null company is the global row."""

    ASSISTED = "assisted"
    REQUEST = "request"
    AUTHORIZATION_METHODS = [
        (ASSISTED, _("Manager-Assisted")),
        (REQUEST, _("Approval Request")),
    ]

    CHANNEL_BOTH = "both"
    CHANNEL_WEB = "web"
    CHANNEL_MOBILE = "mobile"
    APPROVAL_CHANNELS = [
        (CHANNEL_BOTH, _("Web And Mobile")),
        (CHANNEL_WEB, _("Web Only")),
        (CHANNEL_MOBILE, _("Mobile Only")),
    ]

    company_id = models.OneToOneField(
        "base.Company",
        related_name="face_detection",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    start = models.BooleanField(default=False, verbose_name=_("Enable Face Detection"))
    require_authorization = models.BooleanField(
        default=False,
        verbose_name=_("Require Manager/Admin Authorization For Face Registration"),
        help_text=_(
            "When On, Employees Cannot Register Or Replace Their Own Face Without Authorization."
        ),
    )
    authorization_method = models.CharField(
        max_length=10,
        choices=AUTHORIZATION_METHODS,
        default=ASSISTED,
        verbose_name=_("Authorization Method"),
    )
    approval_channel = models.CharField(
        max_length=10,
        choices=APPROVAL_CHANNELS,
        default=CHANNEL_BOTH,
        verbose_name=_("Approve Registration Requests From"),
        help_text=_(
            "Approval Request: Where Managers And Admins May Approve Or Reject."
        ),
    )
    authorize_with_password = models.BooleanField(
        default=True,
        verbose_name=_("Manager Can Authorize With Password"),
        help_text=_(
            "Manager-Assisted: The Manager Types Their Password On The Employee's Phone."
        ),
    )
    authorize_with_face = models.BooleanField(
        default=True,
        verbose_name=_("Manager Can Authorize With Face"),
        help_text=_(
            "Manager-Assisted: The Manager Looks At The Employee's Phone Camera And Their Own Face Is Checked."
        ),
    )
    verify_privileged = models.BooleanField(
        default=False,
        verbose_name=_("Require Face Verification For Admins/Managers"),
        help_text=_(
            "When On, Admins And Managers Must Also Verify Their Face Before Punching."
        ),
    )
    block_web_checkin = models.BooleanField(
        default=False,
        verbose_name=_("Turn Off Web Check-In For Face Users"),
        help_text=_(
            "When On, Employees Who Must Verify Their Face Can Only Punch From The Mobile App."
        ),
    )
    require_side_face = models.BooleanField(
        default=True,
        verbose_name=_("Require Side Face Check For Punch"),
        help_text=_(
            "When On, Employees Look Straight At The Camera And Then Turn Their Head To The Side When They Punch. "
            "Turn Off To Punch With One Straight Photo."
        ),
    )
    max_failed_attempts = models.PositiveSmallIntegerField(
        default=5,
        verbose_name=_("Failed Attempts Before Lock"),
        help_text=_(
            "Failed Verifications Within 15 Minutes After Which Punching Is Locked Until A Manager Steps In."
        ),
    )

    def clean(self):
        if self.company_id is None:
            qs = FaceDetection.objects.filter(company_id__isnull=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError(
                    _("Only one FaceDetection can have a null company_id.")
                )

    def save(self, *args, **kwargs):
        self.full_clean()  # Ensures `clean()` runs
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["company_id"],
                name="unique_company_id_when_not_null_facedetection",
                condition=~models.Q(company_id=None),
            )
        ]


class EmployeeFaceDetection(models.Model):
    """
    An employee's registered face: the reference photo and the sealed template made from it. The template is
    what punches are matched against; it is never returned by any API.
    """

    employee_id = models.OneToOneField(
        "employee.Employee", related_name="face_detection", on_delete=models.CASCADE
    )
    image = models.ImageField(upload_to="face_reference/")
    embedding = models.BinaryField(null=True, blank=True, editable=False)
    model_version = models.CharField(max_length=40, blank=True, default="")
    registered_at = models.DateTimeField(null=True, blank=True)
    authorized_by = models.ForeignKey(
        "employee.Employee",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    needs_reregistration = models.BooleanField(default=False)


@receiver(post_delete, sender=EmployeeFaceDetection)
def delete_image_file(sender, instance, **kwargs):
    if instance.image and instance.image.path:
        if os.path.isfile(instance.image.path):
            os.remove(instance.image.path)


class FaceRegistrationRequest(models.Model):
    """
    Permission to register a face. Manager-assisted authorizations are born ``approved`` with a short expiry and
    a hashed one-time grant; approval requests wait as ``requested`` until a manager decides.
    """

    REQUESTED = "requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    USED = "used"
    SCANNED = "scanned"
    STATUS_CHOICES = [
        (SCANNED, _("Awaiting Verification")),
        (REQUESTED, _("Requested")),
        (APPROVED, _("Approved")),
        (REJECTED, _("Rejected")),
        (USED, _("Used")),
    ]

    employee_id = models.ForeignKey(
        "employee.Employee",
        on_delete=models.CASCADE,
        related_name="face_registration_requests",
    )
    method = models.CharField(
        max_length=10, choices=FaceDetection.AUTHORIZATION_METHODS
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=REQUESTED)
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(
        "employee.Employee",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    grant_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)
    note = models.CharField(max_length=255, blank=True, default="")
    # a manager-assisted registration is scanned first and held here until a manager verifies it
    image = models.ImageField(upload_to="face_pending/", blank=True, null=True)
    embedding = models.BinaryField(null=True, blank=True, editable=False)
    model_version = models.CharField(max_length=40, blank=True, default="")

    class Meta:
        ordering = ["-requested_at"]


@receiver(post_delete, sender=FaceRegistrationRequest)
def delete_pending_image(sender, instance, **kwargs):
    if instance.image and instance.image.path and os.path.isfile(instance.image.path):
        os.remove(instance.image.path)


class EmployeeFacePolicy(models.Model):
    """What differs for one employee: whether face is required, whether the web may be used, a temporary bypass."""

    INHERIT = "inherit"
    REQUIRED = "required"
    SKIP = "skip"
    FACE_CHOICES = [
        (INHERIT, _("Follow Company Setting")),
        (REQUIRED, _("Required")),
        (SKIP, _("Not Required")),
    ]
    ALLOW = "allow"
    BLOCK = "block"
    WEB_CHOICES = [
        (INHERIT, _("Follow Company Setting")),
        (ALLOW, _("Allow")),
        (BLOCK, _("Block")),
    ]

    employee_id = models.OneToOneField(
        "employee.Employee", on_delete=models.CASCADE, related_name="face_policy"
    )
    face_mode = models.CharField(
        max_length=10,
        choices=FACE_CHOICES,
        default=INHERIT,
        verbose_name=_("Face Verification"),
    )
    web_checkin = models.CharField(
        max_length=10,
        choices=WEB_CHOICES,
        default=INHERIT,
        verbose_name=_("Web Check-In"),
    )
    bypass_until = models.DateTimeField(null=True, blank=True)
    bypass_by = models.ForeignKey(
        "employee.Employee",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )


def _token():
    return secrets.token_urlsafe(18)


class FaceChallenge(models.Model):
    """A one-time prompt the person has to follow on camera; issued by the server so a recording cannot be reused."""

    REGISTER = "register"
    PUNCH = "punch"
    AUTHORIZE = "authorize"

    employee_id = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="face_challenges"
    )
    token = models.CharField(max_length=40, unique=True, default=_token)
    purpose = models.CharField(max_length=10, default=PUNCH)
    action = models.CharField(max_length=20, default="turn_head")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used = models.BooleanField(default=False)


class FaceEvent(models.Model):
    """The audit trail: every registration, authorization, verification and policy action, and who did it."""

    employee_id = models.ForeignKey(
        "employee.Employee", on_delete=models.CASCADE, related_name="face_events"
    )
    action = models.CharField(max_length=30, db_index=True)
    actor = models.ForeignKey(
        "employee.Employee",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    channel = models.CharField(max_length=10, blank=True, default="")
    score = models.FloatField(null=True, blank=True)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
