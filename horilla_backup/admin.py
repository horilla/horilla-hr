from django.contrib import admin

from horilla.secret_fields import admin_with_secrets

from .models import *

# Register your models here.

admin.site.register(LocalBackup)
admin.site.register(
    GoogleDriveBackup, admin_with_secrets("access_token", "refresh_token")
)
