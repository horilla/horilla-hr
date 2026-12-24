"""A media backup leaves the server, so it must not carry secrets."""

import tempfile
import zipfile
from pathlib import Path

from django.test import SimpleTestCase


class MediaBackup(SimpleTestCase):
    def test_hidden_and_key_files_are_left_out(self):
        from horilla_backup.zip import zip_folder

        with tempfile.TemporaryDirectory() as temp:
            media = Path(temp) / "media"
            for name in (
                ".generated_secret_key",
                ".generated_db_init_password",
                ".hidden/note.txt",
                "gdrive_service_account_file/account.json",
                "gdrive_oauth_credentials_file/client.json",
                "employee/profile/photo.png",
                "employee/profile/.generated_secret_key",
            ):
                (media / name).parent.mkdir(parents=True, exist_ok=True)
                (media / name).write_text("x")
            zip_folder(str(media), f"{temp}/media.zip")
            with zipfile.ZipFile(f"{temp}/media.zip") as archive:
                self.assertEqual(archive.namelist(), ["employee/profile/photo.png"])
