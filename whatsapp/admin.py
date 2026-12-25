from django.contrib import admin

from horilla.secret_fields import admin_with_secrets
from whatsapp.models import WhatsappCredientials, WhatsappFlowDetails

# Register your models here.
admin.site.register(
    WhatsappCredientials,
    admin_with_secrets("meta_token", "meta_webhook_token", "meta_app_secret"),
)
admin.site.register(WhatsappFlowDetails)
