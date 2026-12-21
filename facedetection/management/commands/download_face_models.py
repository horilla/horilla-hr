"""Download the two small open-source models face matching uses (YuNet detector, SFace recogniser)."""

import hashlib
import urllib.request

from django.core.management.base import BaseCommand, CommandError

from facedetection.engine import MODEL_SHA256, MODEL_URLS, model_dir


class Command(BaseCommand):
    help = "Download the face detection and recognition models (OpenCV Zoo, Apache-2.0) into FACE_MODEL_DIR."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Download again even when the files exist.",
        )

    def handle(self, *args, **options):
        directory = model_dir()
        directory.mkdir(parents=True, exist_ok=True)
        for name, url in MODEL_URLS.items():
            target = directory / name
            if target.is_file() and not options["force"]:
                self.stdout.write(f"{name}: already there")
                continue
            self.stdout.write(f"{name}: downloading")
            try:
                with urllib.request.urlopen(url, timeout=120) as response, open(
                    target, "wb"
                ) as out:
                    out.write(response.read())
            except OSError as error:
                target.unlink(missing_ok=True)
                raise CommandError(f"Could not download {url}: {error}") from error
            if hashlib.sha256(target.read_bytes()).hexdigest() != MODEL_SHA256[name]:
                target.unlink(missing_ok=True)
                raise CommandError(f"{name} did not match its checksum; check {url}")
        self.stdout.write(self.style.SUCCESS(f"Models are in {directory}"))
