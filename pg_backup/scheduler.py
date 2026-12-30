"""
pg_backup.scheduler

This module sets up scheduled PostgreSQL backups using APScheduler and pg_dump.

Backups are only enabled if the configured Django database engine is PostgreSQL.
It supports backing up the default Django database at multiple daily times,
configured via environment variables.

Environment Variables:
----------------------
- BACKUP_CRON_TIMES (str, optional)
    A comma-separated list of times in 24h format ("HH:MM") to run backups.
    Example: "02:00,10:00,18:00"
    Default: "02:00,10:00,18:00"
    If unset or empty, scheduling is disabled and no automated backups will run.

- BACKUP_DIR (str, optional)
    Directory path where PostgreSQL backups will be stored.
    Default: a folder beside the project, <project_root>_backups. When it cannot be
    created there, <project_root>/pg_backup/backups as in earlier versions.
    A backup is readable for the user of this process only.

- BACKUP_KEEP_DAYS (int, optional)
    Backups older than this are deleted after a new one was made; the newest three
    always stay. Files of earlier versions (*.sql), of other databases and with other
    names are never deleted.
    Default: 30. 0 keeps every backup.

- BACKUP_PASSPHRASE (str, optional)
    Encrypts each backup (*.dump.enc). Keep it outside this server: without it
    nobody can read the backup. To get the dump back:
    openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in FILE -out backup.dump
    Default: not set, backups are not encrypted.

Requirements:
-------------
- The system must have `pg_dump` available in PATH, and `openssl` for encryption.
- The database user must have permission to perform backups.
- APScheduler and django-environ must be installed and configured.

Logging:
--------
Logs are emitted using the `pg_backup` logger and include backup progress and scheduler setup.
Logging format and handlers can be customized via `LOGGING_CONFIG` in this module.

Usage:
------
This module is automatically executed when imported (e.g., from Django AppConfig's `ready()`).
Backups can also be triggered manually by calling `backup_postgres()`.

"""

import datetime
import logging
import logging.config
import os
import re
import subprocess
import time
from pathlib import Path

import environ
from apscheduler.schedulers.background import BackgroundScheduler
from django.conf import settings

from horilla_backup.pgdump import child_environment, dump_command

# === Logging Configuration ===

LOGGING_CONFIG = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {"format": "[%(asctime)s] [%(levelname)s] %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },
    "loggers": {
        "pg_backup": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

logging.config.dictConfig(LOGGING_CONFIG)
logger = logging.getLogger("pg_backup")

# === Configuration ===

env = environ.Env()

PROJECT_DIR = Path(settings.BASE_DIR)
OLD_BACKUP_DIR = PROJECT_DIR / "pg_backup" / "backups"
BACKUP_DIR = env("BACKUP_DIR", default="")
BACKUP_KEEP_DAYS = env.int("BACKUP_KEEP_DAYS", default=30)
BACKUP_PASSPHRASE = env("BACKUP_PASSPHRASE", default="")
BACKUP_CRON_TIMES = env("BACKUP_CRON_TIMES", default="02:00,10:00,18:00")
DATE_FORMAT = "%Y-%m-%d_%H-%M-%S"
DATE_PATTERN = r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d"
UNFINISHED_AFTER = 2 * 86400
ALWAYS_KEPT = 3


def backup_directory():
    """The folder of the backups; one made here is private."""
    if BACKUP_DIR:
        folder = Path(BACKUP_DIR)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        return folder
    if OLD_BACKUP_DIR.is_dir():
        OLD_BACKUP_DIR.chmod(0o700)
    folder = PROJECT_DIR.with_name(f"{PROJECT_DIR.name}_backups")
    try:
        folder.mkdir(mode=0o700, exist_ok=True)
        if os.access(folder, os.W_OK):
            return folder
    except OSError:
        pass
    logger.warning(
        "%s cannot be used, backups stay inside the project. Set BACKUP_DIR.", folder
    )
    OLD_BACKUP_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    return OLD_BACKUP_DIR


def _changed(file):
    """When a file was written; now when another worker has just deleted it."""
    try:
        return file.stat().st_mtime
    except FileNotFoundError:
        return time.time()


def delete_old_backups(folder, db_name):
    """
    Delete what is older than BACKUP_KEEP_DAYS, never the newest backups, and what a
    stopped process left unfinished. Only files named by this module are touched: the
    folder may hold backups of other databases and copies made by hand.
    """
    name = re.compile(
        rf"{re.escape(str(db_name))}_backup_{DATE_PATTERN}\.dump(\.enc)?(\.part)?"
    )
    own = [file for file in folder.iterdir() if name.fullmatch(file.name)]
    for file in own:
        if file.suffix == ".part" and _changed(file) < time.time() - UNFINISHED_AFTER:
            file.unlink(missing_ok=True)
            logger.info("Unfinished backup deleted: %s", file)
    if BACKUP_KEEP_DAYS <= 0:
        return
    limit = time.time() - BACKUP_KEEP_DAYS * 86400
    backups = sorted(
        (file for file in own if file.suffix != ".part"), key=_changed, reverse=True
    )
    for file in backups[ALWAYS_KEPT:]:
        if _changed(file) < limit:
            file.unlink(missing_ok=True)
            logger.info("Old backup deleted: %s", file)


def write_dump(db, target):
    """Write the dump of a database, encrypted when there is a passphrase."""
    command = dump_command(db["NAME"], db["USER"], db.get("HOST"), db.get("PORT"))
    environment = child_environment(PGPASSWORD=db.get("PASSWORD"))
    if not BACKUP_PASSPHRASE:
        subprocess.run(command, check=True, stdout=target, env=environment)
        return
    encrypt = ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000"]
    encrypt += ["-salt", "-pass", "env:BACKUP_PASSPHRASE"]
    with subprocess.Popen(command, stdout=subprocess.PIPE, env=environment) as dump:
        try:
            subprocess.run(
                encrypt,
                check=True,
                stdin=dump.stdout,
                stdout=target,
                env=child_environment(BACKUP_PASSPHRASE=BACKUP_PASSPHRASE),
            )
        finally:
            dump.stdout.close()
    if dump.returncode:
        raise subprocess.CalledProcessError(dump.returncode, command[0])


def backup_postgres():
    """
    Method that dump pg data
    """
    db = settings.DATABASES["default"]
    timestamp = datetime.datetime.now().strftime(DATE_FORMAT)
    suffix = ".dump.enc" if BACKUP_PASSPHRASE else ".dump"
    unfinished = None
    try:
        folder = backup_directory()
        backup_file = folder / f"{db['NAME']}_backup_{timestamp}{suffix}"
        partial = backup_file.with_name(f"{backup_file.name}.part")
        # Fails when another worker is making the same backup.
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        unfinished = partial
        logger.info("Starting backup: %s", backup_file)
        with open(descriptor, "wb") as target:
            write_dump(db, target)
        partial.rename(backup_file)
        unfinished = None
        logger.info("Backup successful: %s", backup_file)
        delete_old_backups(folder, db["NAME"])
    except FileExistsError:
        logger.info("This backup is already being made.")
    except (subprocess.CalledProcessError, OSError) as e:
        logger.error("Backup failed: %s", e)
    finally:
        if unfinished:
            unfinished.unlink(missing_ok=True)


def start():
    """
    Start the scheduler
    """
    if not BACKUP_CRON_TIMES:
        logger.warning("BACKUP_CRON_TIMES not set. Scheduler is disabled.")
        return

    scheduler = BackgroundScheduler()
    times = [t.strip() for t in BACKUP_CRON_TIMES.split(",")]

    for time_str in times:
        try:
            hour, minute = map(int, time_str.split(":"))
            scheduler.add_job(
                backup_postgres,
                "cron",
                hour=hour,
                minute=minute,
                id=f"backup_{hour}_{minute}",
                replace_existing=True,
            )
            logger.info("Backup scheduled at %02d:%02d", hour, minute)
        except ValueError:
            logger.error("Invalid time format in BACKUP_CRON_TIMES: '%s'", time_str)

    scheduler.start()


DB_ENGINE = settings.DATABASES["default"]["ENGINE"]

if "postgresql" not in DB_ENGINE:
    logger.warning(
        "Skipping backup scheduler: not a PostgreSQL database (engine: %s)", DB_ENGINE
    )
else:
    # Start the scheduler
    start()
