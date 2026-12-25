"""
outlook_auth/admin.py
"""

from django.contrib import admin

from horilla.secret_fields import admin_with_secrets
from outlook_auth import models

# Register your models here.


admin.site.register(
    models.AzureApi,
    admin_with_secrets("outlook_client_secret", destinations=["outlook_token_url"]),
)
