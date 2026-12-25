from django.contrib import admin
from rest_framework_simplejwt.token_blacklist.admin import OutstandingTokenAdmin
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

admin.site.unregister(OutstandingToken)


@admin.register(OutstandingToken)
class SignedInDeviceAdmin(OutstandingTokenAdmin):
    """The list of app sign-ins, without the tokens themselves."""

    exclude = ("token",)

    def get_readonly_fields(self, *args, **kwargs):
        return [
            name
            for name in super().get_readonly_fields(*args, **kwargs)
            if name not in self.exclude
        ]
