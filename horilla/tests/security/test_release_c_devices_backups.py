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

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings

from horilla_backup import scheduler as drive
from horilla_backup.forms import GdriveBackupSetupForm
from horilla_backup.pgdump import dump_command, dump_postgres_db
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


class DriveFormTests(BackupCase):
    def test_the_file_with_the_client_secret_is_not_copied(self):
        def errors(content):
            form = GdriveBackupSetupForm(
                {"gdrive_folder_id": "f", "backup_db": "on"},
                {"oauth_credentials_file": SimpleUploadedFile("c.json", content)},
            )
            form.fields = {
                name: field
                for name, field in form.fields.items()
                if name in ("oauth_credentials_file", "backup_db", "gdrive_folder_id")
            }
            with mock.patch.object(form, "_post_clean"):
                return str(form.errors)

        with mock.patch.object(tempfile, "tempdir", str(self.folder)):
            before = sorted(self.folder.iterdir())
            for content in (b"{", b"[]", b"\xff", b'{"web": {"client_secret": "S"}}'):
                self.assertIn("valid OAuth credentials file", errors(content))
            good = b'{"web": {"client_id": "i", "client_secret": "S"}}'
            self.assertNotIn("valid OAuth credentials file", errors(good))
            self.assertEqual(sorted(self.folder.iterdir()), before)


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
        old = [self.old_file(self.own_name(n), 90) for n in range(5)]
        with mock.patch.dict(os.environ, {"FAKE_EXIT": "1"}):
            with self.assertLogs("pg_backup", "ERROR"):
                self.assertEqual(self.back_up(), sorted(old))

    @staticmethod
    def own_name(number, suffix=".dump"):
        return f"hr_backup_2025-01-02_03-04-{number:02}{suffix}"

    def old_file(self, name, days):
        file = self.target / name
        file.write_text("x")
        moment = time.time() - days * 86400
        os.utime(file, (moment, moment))
        return file

    def test_old_backups_are_deleted_but_never_the_newest(self):
        self.target.mkdir()
        gone = [self.old_file(self.own_name(n), 40 + n) for n in range(2, 5)]
        kept = [
            self.old_file(self.own_name(0), 40),
            self.old_file(self.own_name(1, ".dump.enc"), 41),
            self.old_file("hr_backup_old.sql", 400),
            self.old_file("other.dump", 400),
            self.old_file("hr_backup_before-upgrade.dump", 400),
            self.old_file("hr_backup_test_backup_2025-01-02_03-04-05.dump", 400),
        ]
        files = self.back_up()
        self.assertEqual([file for file in gone if file.exists()], [])
        self.assertEqual([file for file in kept if not file.exists()], [])
        self.assertEqual(len(files), len(kept) + 1)

    def test_what_a_stopped_process_left_is_deleted(self):
        self.target.mkdir()
        left = self.old_file(self.own_name(1, ".dump.part"), 3)
        running = self.old_file(self.own_name(2, ".dump.enc.part"), 0)
        self.change(BACKUP_KEEP_DAYS=0)
        self.back_up()
        self.assertEqual((left.exists(), running.exists()), (False, True))

    def test_another_worker_may_delete_the_same_backup(self):
        self.target.mkdir()
        for number in range(6):
            self.old_file(self.own_name(number), 90)
        real = Path.unlink

        def unlink(path, missing_ok=False):
            real(path)
            real(path, missing_ok=missing_ok)

        with mock.patch.object(Path, "unlink", unlink):
            with self.assertNoLogs("pg_backup", "ERROR"):
                self.assertEqual(len(self.back_up()), 3)

    def test_without_a_host_the_local_socket_is_used(self):
        for host in ("", None):
            self.assertNotIn("-h", dump_command("hr", "u", host, ""))
        self.assertIn("-h", dump_command("hr", "u", "db.example"))

    def test_zero_days_keeps_every_backup(self):
        self.change(BACKUP_KEEP_DAYS=0)
        self.target.mkdir()
        for number in range(5):
            self.old_file(self.own_name(number), 900)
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
