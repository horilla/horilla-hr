"""
Background job of the import wizard, run by ``manage.py run_scheduler``
(see horilla/scheduling.py).
"""

import logging
from datetime import timedelta

from horilla.scheduling import register_job

logger = logging.getLogger(__name__)


def delete_unfinished_import_files():
    """
    Delete the sheet and the corrections of the imports that were not finished in
    HORILLA_IMPORT_KEEP_HOURS. A finished import deletes its own. The job itself stays.
    """
    from django.conf import settings
    from django.db.models import Q
    from django.utils import timezone

    from master_import.models import ImportJob

    before = timezone.now() - timedelta(hours=settings.HORILLA_IMPORT_KEEP_HOURS)
    jobs = ImportJob._base_manager.filter(created_at__lt=before)
    for job in jobs.filter(Q(file__gt="") | ~Q(edits={})):
        try:
            if job.file:
                job.file.delete(save=False)
        except OSError:
            logger.exception("The file of import %s could not be deleted", job.pk)
            continue
        job.edits = {}
        job.save(update_fields=["file", "edits"])


register_job(delete_unfinished_import_files, "interval", hours=1)
