"""
Django application configuration for the biometric app.
"""

from django.apps import AppConfig
from django.conf import settings


class BiometricConfig(AppConfig):
    """
    This class defines the configuration for the biometric Django app. It sets the
    default auto field to use a BigAutoField for model primary keys.

    Attributes:
        default_auto_field (str): The default auto field to use for model primary keys.
        name (str): The name of the Django app, which is 'biometric'.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "biometric"

    def ready(self):
        from django.urls import include, path

        from horilla.urls import urlpatterns

        settings.APPS.append("biometric")
        urlpatterns.append(
            path("biometric/", include("biometric.urls")),
        )

        # a worker that is missing (the machine restarted, it died) is started by the first request after that
        import sys

        from django.core.signals import request_started

        from biometric import sidebar

        if "test" not in sys.argv[1:2] and "live_capture" not in sys.argv:
            from biometric.live_worker import revive_on_first_request

            request_started.connect(revive_on_first_request, weak=False)

        super().ready()
