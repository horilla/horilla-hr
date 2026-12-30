"""
Register models with the Django admin site.

This section of code registers the BiometricDevices and BiometricEmployees models
with the Django admin site, allowing them to be managed via the admin interface.

"""

from django.contrib import admin

from horilla.secret_fields import admin_with_secrets

from .forms import DeviceConnectionMixin, device_uses_secret
from .models import BiometricDevices, BiometricEmployees, COSECAttendanceArguments

# Register your models here.
admin.site.register(
    BiometricDevices,
    admin_with_secrets(
        "zk_password",
        "bio_password",
        "api_key",
        "api_secret",
        "api_token",
        destinations=["machine_ip", "api_url"],
        in_use=device_uses_secret,
        form_mixins=[DeviceConnectionMixin],
    ),
)
admin.site.register(BiometricEmployees)
admin.site.register(COSECAttendanceArguments)
