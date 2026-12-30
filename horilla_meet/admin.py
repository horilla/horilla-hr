from django.contrib import admin

from horilla.secret_fields import admin_with_secrets
from horilla_meet import models

# Register your models here.
admin.site.register(
    models.GoogleCredential,
    admin_with_secrets(
        "token", "refresh_token", "client_secret", destinations=["token_uri"]
    ),
)
admin.site.register(models.GoogleCloudCredential, admin_with_secrets("client_secret"))
admin.site.register(models.GoogleMeeting)
