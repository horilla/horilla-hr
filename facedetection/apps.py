import logging
import os
import sys
import threading

from django.apps import AppConfig

logger = logging.getLogger(__name__)


def serving_requests():
    """True for a running web server, false for migrations, tests, shells and other commands."""
    argv = sys.argv
    if os.path.basename(argv[0]) == "manage.py":
        # runserver starts twice with the reloader; only the serving child counts
        return (
            len(argv) > 1
            and argv[1] == "runserver"
            and (os.environ.get("RUN_MAIN") == "true" or "--noreload" in argv)
        )
    return not any(name in os.path.basename(argv[0]) for name in ("celery", "pytest"))


def start_engine_when_enabled():
    """Load the face engine at start-up when any company has face detection turned on."""
    from django.db import connection

    try:
        from facedetection.engine import start_in_background
        from facedetection.models import FaceDetection

        if FaceDetection.objects.filter(start=True).exists():
            start_in_background()
    except Exception:  # the tables may not exist yet (first run, before migrate)
        logger.debug("Face engine not started at launch", exc_info=True)
    finally:
        connection.close()


class FacedetectionConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "facedetection"

    def ready(self):
        from django.urls import include, path

        from horilla.urls import urlpatterns

        urlpatterns.append(
            path("api/facedetection/", include("facedetection.urls")),
        )
        if serving_requests():
            threading.Thread(
                target=start_engine_when_enabled, name="face-engine-check", daemon=True
            ).start()
        super().ready()
