"""
This module contains the configuration for the 'base' app.
"""

from django.apps import AppConfig, apps
from django.conf import settings
from django.db.models.signals import pre_save


class BaseConfig(AppConfig):
    """
    Configuration class for the 'base' app.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "base"

    def ready(self) -> None:
        from base import checks, delete_rules, sidebar, signals  # noqa: F401

        super().ready()
        from horilla import shared_records

        shared_records.connect()
        from horilla.upload_limits import check_saved_files

        pre_save.connect(check_saved_files, dispatch_uid="upload_limits")
        check_for_no_permissions_models()
        _start_installation_intelligence()
        from horilla.rate_limit import warn_about_per_process_cache

        warn_about_per_process_cache()


def check_for_no_permissions_models():

    model_names = set()
    for model in apps.get_models():
        if getattr(model, "_no_permission_model", False):
            model_names.add(model._meta.model_name)

    settings.NO_PERMISSION_MODALS.extend(list(model_names))


def _start_installation_intelligence():
    """Menu entry, audit-log registration and the weekly scheduler (see base/telemetry)."""
    import logging

    logger = logging.getLogger(__name__)
    from base.telemetry import sidebar  # noqa: F401

    try:
        from base.telemetry import scheduler  # noqa: F401
    except Exception:
        logger.exception("installation intelligence scheduler not started")
    try:
        from auditlog.registry import auditlog

        from base.telemetry.models import HorillaTelemetrySettings

        if not auditlog.contains(HorillaTelemetrySettings):
            auditlog.register(
                HorillaTelemetrySettings, exclude_fields=["deletion_token"]
            )
    except Exception:
        logger.exception("installation intelligence audit-log registration failed")
