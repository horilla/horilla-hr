from django.contrib import admin

from horilla.secret_fields import admin_with_secrets

# Register your models here.
from .models import LDAPSettings

admin.site.register(
    LDAPSettings, admin_with_secrets("bind_password", destinations=["ldap_server"])
)
