import os
import tempfile

from apscheduler.schedulers.background import BackgroundScheduler
from django.core.management import call_command
from django.utils.translation import gettext_lazy as _

from horilla import settings

from .gdrive import *

# from horilla.settings import DBBACKUP_STORAGE_OPTIONS
from .models import *
from .pgdump import *
from .zip import *

# ponytail: still a per-process BackgroundScheduler, unlike the jobs moved to
# horilla.scheduling. This one is reconfigured at runtime from views.py (an
# admin editing the Google Drive backup config calls start/stop directly), so it
# needs a mutable live scheduler rather than a static registry. It therefore
# still runs one copy per gunicorn worker. Fix by moving job control behind the
# DjangoJobStore -- run_scheduler owns execution, views only write config rows.
scheduler = BackgroundScheduler()

UNAVAILABLE_MESSAGE = _(
    "The scheduled backup to Google Drive is not available in this version."
)


def drive_backup_runs():
    """
    Whether the backup to Google Drive can run. It cannot: the job needs the key file of
    a service account, a field that migration 0002 removed, and no page signs in to
    Google with the keys that replaced it. Until that is repaired nobody is offered a
    backup that never makes a copy; a set-up that exists can still be removed.
    """
    return False


# def backup_database():
#     folder_path = DBBACKUP_STORAGE_OPTIONS['location']
#     local_backup = LocalBackup.objects.first()
#     if folder_path and local_backup:
#         DBBACKUP_STORAGE_OPTIONS['location'] = local_backup.backup_path
#         folder_path = DBBACKUP_STORAGE_OPTIONS['location']
#         if local_backup.backup_db:
#             call_command('dbbackup')
#         if local_backup.backup_media:
#             call_command("mediabackup")
#         files = sorted(os.listdir(folder_path), key=lambda x: os.path.getctime(os.path.join(folder_path, x)))

#         # Remove all files except the last two
#         if len(files) > 2:
#             for file_name in files[:-2]:
#                 file_path = os.path.join(folder_path, file_name)
#                 if os.path.isfile(file_path):
#                     try:
#                         os.remove(file_path)
#                     except:
#                         pass


# def start_backup_job():
#     """
#     Start the backup job based on the LocalBackup configuration.
#     """
#     # Check if any LocalBackup object exists
#     if LocalBackup.objects.exists():
#         local_backup = LocalBackup.objects.first()

#             # Remove existing job if it exists
#         try:
#             scheduler.remove_job('backup_job')
#         except:
#             pass

#         # Add new job based on LocalBackup configuration
#         if local_backup.interval:
#             scheduler.add_job(backup_database, 'interval', seconds=local_backup.seconds, id='backup_job')
#         else:
#             scheduler.add_job(backup_database, trigger='cron', hour=local_backup.hour, minute=local_backup.minute, id='backup_job')
#         # Start the scheduler if it's not already running
#         if not scheduler.running:
#             scheduler.start()
#     else:
#         stop_backup_job()


# def stop_backup_job():
#     """
#     Stop the backup job if it exists.
#     """
#     try:
#         scheduler.remove_job('backup_job')
#     except:
#         pass


# def restart_backup_job():
#     """
#     Restart the backup job by stopping it and starting it again.
#     """
#     stop_backup_job()
#     start_backup_job()


def google_drive_backup():
    if GoogleDriveBackup.objects.exists():
        google_drive = GoogleDriveBackup.objects.first()
        service_account_file = google_drive.service_account_file.path
        gdrive_folder_id = google_drive.gdrive_folder_id
        # A private folder that is removed again, also after an error.
        with tempfile.TemporaryDirectory(prefix="horilla-backup-") as folder:
            if google_drive.backup_db:
                db = settings.DATABASES["default"]
                dump_file = os.path.join(folder, "backupdb.dump")
                dump_postgres_db(
                    db_name=db["NAME"],
                    username=db["USER"],
                    output_file=dump_file,
                    password=db["PASSWORD"],
                    host=db.get("HOST"),
                    port=db.get("PORT"),
                )
                upload_file(dump_file, service_account_file, gdrive_folder_id)
                os.remove(dump_file)
            if google_drive.backup_media:
                zip_file = os.path.join(folder, "media.zip")
                zip_folder(settings.MEDIA_ROOT, zip_file)
                upload_file(zip_file, service_account_file, gdrive_folder_id)


def start_gdrive_backup_job():
    """
    Start the backup job based on the LocalBackup configuration.
    """
    # Check if any Gdrive Backup object exists
    if drive_backup_runs() and GoogleDriveBackup.objects.exists():
        gdrive_backup = GoogleDriveBackup.objects.first()

        # Remove existing job if it exists
        try:
            scheduler.remove_job("backup_job")
        except:
            pass
        # Add new job based on Gdrive Backup configuration
        if gdrive_backup.interval:
            scheduler.add_job(
                google_drive_backup,
                "interval",
                seconds=gdrive_backup.seconds,
                id="gdrive_backup_job",
            )
        else:
            scheduler.add_job(
                google_drive_backup,
                trigger="cron",
                hour=gdrive_backup.hour,
                minute=gdrive_backup.minute,
                id="gdrive_backup_job",
            )

        # Start the scheduler if it's not already running
        if not scheduler.running:
            scheduler.start()

    else:
        stop_gdrive_backup_job()


def stop_gdrive_backup_job():
    """
    Stop the backup job if it exists.
    """
    try:
        scheduler.remove_job("gdrive_backup_job")
    except:
        pass


# def restart_gdrive_backup_job():
#     """
#     Restart the backup job by stopping it and starting it again.
#     """
#     stop_gdrive_backup_job()
#     start_gdrive_backup_job()
