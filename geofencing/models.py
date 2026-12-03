from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from geopy.geocoders import Nominatim

from base.horilla_company_manager import HorillaCompanyManager
from base.models import ClockOutPolicy, PunchScopedModel


class GeoFencing(models.Model):
    latitude = models.FloatField()
    longitude = models.FloatField()
    radius_in_meters = models.IntegerField()
    company_id = models.OneToOneField(
        "base.Company",
        related_name="geo_fencing",
        on_delete=models.CASCADE,
        blank=True,
        null=True,
    )
    start = models.BooleanField(default=False)

    @classmethod
    def for_company(cls, company):
        """
        The fence that applies to ``company``: its own, else the global one (the row with no
        company), else None. A company-specific fence overrides the global one - including a
        company fence that is switched off (``start=False``), which turns the fence off for
        that company even while the global one is on.
        """
        fence = None
        if company is not None:
            fence = (
                cls.objects.select_related("scope").filter(company_id=company).first()
            )
        if fence is None:
            fence = (
                cls.objects.select_related("scope")
                .filter(company_id__isnull=True)
                .first()
            )
        return fence

    def clean(self):
        if self.company_id is None:
            qs = GeoFencing.objects.filter(company_id__isnull=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            if qs.exists():
                raise ValidationError(
                    _("Only one GeoFencing can have a null company_id.")
                )

        geolocator = Nominatim(
            user_agent="geo_checker_unique"
        )  # Unique user-agent is important
        try:
            location = geolocator.reverse(
                (self.latitude, self.longitude), exactly_one=True
            )
            if not location:
                raise ValidationError(_("Invalid location coordinates."))
        except Exception as e:
            raise ValidationError(f"Geolocation error: {e}")

        return super().clean()

    def save(self, *args, **kwargs):
        self.full_clean()  # Run clean before save
        super().save(*args, **kwargs)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["company_id"],
                name="unique_company_id_when_not_null_geofencing",
                condition=~Q(company_id=None),
            )
        ]


class GeoFencingScope(ClockOutPolicy, PunchScopedModel):
    """
    Who a company's default fence applies to, kept beside the fence so its own table stays as it was. A fence
    with no scope row applies to the whole company, as it always did; one with a scope applies to the employees
    the scope reaches (see ``PunchScopedModel``).
    """

    fence = models.OneToOneField(
        GeoFencing, on_delete=models.CASCADE, related_name="scope"
    )
    objects = HorillaCompanyManager(related_company_field="company_id")

    class Meta:
        verbose_name = _("Default Location Scope")
        verbose_name_plural = _("Default Location Scopes")

    def __str__(self):
        return f"{self.company_id.company}: {self.fence}"


class GeoLocation(ClockOutPolicy, PunchScopedModel):
    """
    A place employees may punch from. It restricts the employees it reaches to the places that reach them, on
    top of the company's own default fence (``GeoFencing``), which stays as it was.

    The coordinates are checked offline (ranges), not by asking a geocoder on every save.
    """

    name = models.CharField(max_length=100, verbose_name=_("Name"))
    latitude = models.FloatField(
        validators=[MinValueValidator(-90), MaxValueValidator(90)],
        verbose_name=_("Latitude"),
    )
    longitude = models.FloatField(
        validators=[MinValueValidator(-180), MaxValueValidator(180)],
        verbose_name=_("Longitude"),
    )
    radius_in_meters = models.PositiveIntegerField(
        validators=[MinValueValidator(1)], verbose_name=_("Radius In Meters")
    )
    objects = HorillaCompanyManager(related_company_field="company_id")

    class Meta:
        ordering = ["name", "id"]
        verbose_name = _("Geo Location")
        verbose_name_plural = _("Geo Locations")

    def __str__(self):
        return f"{self.name} ({self.latitude}, {self.longitude})"
