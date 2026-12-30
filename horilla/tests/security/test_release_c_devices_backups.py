"""A copy of the database is private, and its password stays with one process."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock, skipUnless

from django.test import SimpleTestCase, override_settings

from horilla_backup import scheduler as drive
from horilla_backup.pgdump import dump_postgres_db
from pg_backup import scheduler as backups

PASSWORD = "db-password-1"
DATABASE = {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": "hr",
    "USER": "u",
    "PASSWORD": PASSWORD,
    "HOST": "db.example",
    "PORT": 5433,
}
# Stands in for pg_dump: writes what it was given to the file or the output.
FAKE = f"""#!{sys.executable}
import os, sys
text = "|".join([os.environ.get("PGPASSWORD", "-"), *sys.argv[1:]])
if "-f" in sys.argv:
    open(sys.argv[sys.argv.index("-f") + 1], "w").write(text)
else:
    sys.stdout.write(text)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
"""


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class BackupCase(SimpleTestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        tools = self.folder / "tools"
        tools.mkdir()
        (tools / "pg_dump").write_text(FAKE)
        (tools / "pg_dump").chmod(0o755)
        patch = mock.patch.dict(
            os.environ, {"PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
        )
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("PGPASSWORD", None)


class DumpTests(BackupCase):
    def test_the_password_is_given_to_the_child_only(self):
        target = self.folder / "a.dump"
        seen = []
        real = subprocess.run

        def run(command, **options):
            seen.append(os.environ.get("PGPASSWORD"))
            self.assertNotIn(PASSWORD, " ".join(command))
            return real(command, **options)

        with mock.patch("horilla_backup.pgdump.subprocess.run", side_effect=run):
            dump_postgres_db("hr", "u", str(target), PASSWORD, "db.example", 5433)
        self.assertEqual(seen, [None])
        self.assertTrue(target.read_text().startswith(f"{PASSWORD}|"))
        self.assertIn("db.example|-p|5433", target.read_text())
        self.assertEqual(mode(target), 0o600)

    def test_a_failed_dump_is_an_error(self):
        with mock.patch.dict(os.environ, {"FAKE_EXIT": "1"}):
            with self.assertRaises(subprocess.CalledProcessError):
                dump_postgres_db("hr", "u", str(self.folder / "a.dump"), PASSWORD)


class DriveBackupTests(BackupCase):
    def run_backup(self, upload):
        row = SimpleNamespace(
            service_account_file=SimpleNamespace(path="key.json"),
            gdrive_folder_id="f",
            backup_db=True,
            backup_media=True,
        )
        media = self.folder / "media"
        media.mkdir(exist_ok=True)
        with mock.patch.object(drive, "GoogleDriveBackup") as model, mock.patch.object(
            drive, "upload_file", side_effect=upload
        ), override_settings(DATABASES={"default": DATABASE}), mock.patch.object(
            drive,
            "settings",
            SimpleNamespace(DATABASES={"default": DATABASE}, MEDIA_ROOT=str(media)),
        ):
            model.objects.first.return_value = row
            drive.google_drive_backup()

    def test_the_copies_are_in_a_private_folder_that_goes_away(self):
        sent = []

        def upload(path, *_args):
            sent.append(path)
            self.assertTrue(os.path.isabs(path))
            self.assertEqual(mode(os.path.dirname(path)), 0o700)

        self.run_backup(upload)
        self.assertEqual(
            [os.path.basename(path) for path in sent], ["backupdb.dump", "media.zip"]
        )

        def fail(path, *_args):
            sent.append(path)
            raise OSError("no connection")

        with self.assertRaises(OSError):
            self.run_backup(fail)
        self.assertEqual([path for path in sent if os.path.exists(path)], [])


class ScheduledBackupTests(BackupCase):
    def setUp(self):
        super().setUp()
        self.target = self.folder / "backups"
        self.change(BACKUP_DIR=str(self.target))

    def change(self, **values):
        for name, value in values.items():
            patch = mock.patch.object(backups, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def back_up(self):
        with mock.patch.object(
            backups, "settings", SimpleNamespace(DATABASES={"default": DATABASE})
        ):
            backups.backup_postgres()
        return sorted(self.target.iterdir()) if self.target.exists() else []

    def test_a_backup_is_private(self):
        [file] = self.back_up()
        self.assertEqual((mode(self.target), mode(file)), (0o700, 0o600))
        self.assertTrue(file.name.startswith("hr_backup_"))
        self.assertTrue(file.read_text().startswith(f"{PASSWORD}|"))
        self.assertNotIn("PGPASSWORD", os.environ)

    def test_a_failed_backup_leaves_nothing_and_deletes_nothing(self):
        self.target.mkdir()
        old = [self.old_file(f"hr_backup_{n}.dump", 90) for n in range(5)]
        with mock.patch.dict(os.environ, {"FAKE_EXIT": "1"}):
            with self.assertLogs("pg_backup", "ERROR"):
                self.assertEqual(self.back_up(), sorted(old))

    def old_file(self, name, days):
        file = self.target / name
        file.write_text("x")
        moment = time.time() - days * 86400
        os.utime(file, (moment, moment))
        return file

    def test_old_backups_are_deleted_but_never_the_newest(self):
        self.target.mkdir()
        gone = [self.old_file(f"hr_backup_{n}.dump", 40 + n) for n in range(2, 5)]
        kept = [
            self.old_file("hr_backup_0.dump", 40),
            self.old_file("hr_backup_1.dump.enc", 41),
            self.old_file("hr_backup_old.sql", 400),
            self.old_file("other.dump", 400),
        ]
        files = self.back_up()
        self.assertEqual([file for file in gone if file.exists()], [])
        self.assertEqual([file for file in kept if not file.exists()], [])
        self.assertEqual(len(files), len(kept) + 1)

    def test_zero_days_keeps_every_backup(self):
        self.change(BACKUP_KEEP_DAYS=0)
        self.target.mkdir()
        for number in range(5):
            self.old_file(f"hr_backup_{number}.dump", 900)
        self.assertEqual(len(self.back_up()), 6)

    @skipUnless(shutil.which("openssl"), "openssl is not installed")
    def test_a_passphrase_encrypts_the_backup(self):
        self.change(BACKUP_PASSPHRASE="phrase-1")
        [file] = self.back_up()
        self.assertTrue(file.name.endswith(".dump.enc"))
        self.assertNotIn(b"db.example", file.read_bytes())
        # the command that the documentation of the module names
        self.assertIn(
            "openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000", backups.__doc__
        )
        plain = subprocess.run(
            "openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000".split()
            + ["-in", str(file), "-pass", "pass:phrase-1"],
            check=True,
            capture_output=True,
        ).stdout
        self.assertIn(b"db.example", plain)
        with mock.patch.dict(os.environ, {"FAKE_EXIT": "1"}):
            with self.assertLogs("pg_backup", "ERROR"):
                self.assertEqual(self.back_up(), [file])

    def test_the_default_folder_is_outside_the_project(self):
        project = self.folder / "app"
        earlier = project / "pg_backup" / "backups"
        earlier.mkdir(parents=True)
        earlier.chmod(0o755)
        self.change(BACKUP_DIR="", PROJECT_DIR=project, OLD_BACKUP_DIR=earlier)
        chosen = backups.backup_directory()
        self.assertEqual(chosen, self.folder / "app_backups")
        self.assertEqual((mode(chosen), mode(earlier)), (0o700, 0o700))
        # a place that cannot be written keeps the backups running
        with mock.patch.object(backups.os, "access", return_value=False):
            with self.assertLogs("pg_backup", "WARNING"):
                self.assertEqual(backups.backup_directory(), earlier)
