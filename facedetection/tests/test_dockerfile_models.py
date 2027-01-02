"""The Docker image bundles the face models, from a pinned commit and checked by SHA-256.

Without them the server-side face check cannot run (see Dockerfile), so the file names the engine
loads must be the ones the Dockerfile downloads, and each must have a checksum."""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

DOCKERFILE = Path(settings.BASE_DIR) / "Dockerfile"


class DockerfileBundlesTheFaceModelsTests(SimpleTestCase):
    def setUp(self):
        if not DOCKERFILE.is_file():
            self.skipTest(
                "Dockerfile is not part of this checkout (an image without it)"
            )
        self.text = DOCKERFILE.read_text()

    def test_the_download_is_pinned_to_a_commit_not_a_branch(self):
        commit = re.search(r"ARG FACE_MODELS_COMMIT=([0-9a-f]+)", self.text)
        self.assertIsNotNone(commit)
        self.assertEqual(len(commit.group(1)), 40)
        self.assertNotIn("opencv_zoo/raw/main", self.text)

    def test_each_file_has_a_sha256(self):
        for arg in ("YUNET_SHA256", "SFACE_SHA256"):
            with self.subTest(arg=arg):
                self.assertRegex(self.text, rf"ARG {arg}=[0-9a-f]{{64}}\n")
