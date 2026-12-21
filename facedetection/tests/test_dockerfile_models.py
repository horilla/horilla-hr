"""The Docker image bundles the face models, from a pinned commit and checked by SHA-256.

Without them the server-side face check cannot run (see Dockerfile), so the file names the engine
loads must be the ones the Dockerfile downloads, and each must have a checksum."""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from facedetection.engine import (
    DETECTOR_FILE,
    MODEL_SHA256,
    MODEL_URLS,
    MODELS_COMMIT,
    RECOGNIZER_FILE,
)

DOCKERFILE = Path(settings.BASE_DIR) / "Dockerfile"


class DockerfileBundlesTheFaceModelsTests(SimpleTestCase):
    def setUp(self):
        if not DOCKERFILE.is_file():
            self.skipTest(
                "Dockerfile is not part of this checkout (an image without it)"
            )
        self.text = DOCKERFILE.read_text()

    def test_both_model_files_the_engine_loads_are_downloaded(self):
        for name in (DETECTOR_FILE, RECOGNIZER_FILE):
            with self.subTest(file=name):
                self.assertIn(f"-o {name}", self.text)
                self.assertIn(f'  {name}" | sha256sum -c -', self.text)

    def test_the_download_is_pinned_to_a_commit_not_a_branch(self):
        commit = re.search(r"ARG FACE_MODELS_COMMIT=([0-9a-f]+)", self.text)
        self.assertIsNotNone(commit)
        self.assertEqual(len(commit.group(1)), 40)
        self.assertNotIn("opencv_zoo/raw/main", self.text)

    def test_each_file_has_a_sha256(self):
        for arg in ("YUNET_SHA256", "SFACE_SHA256"):
            with self.subTest(arg=arg):
                self.assertRegex(self.text, rf"ARG {arg}=[0-9a-f]{{64}}\n")

    def test_the_runtime_command_uses_the_same_commit_and_checksums_as_the_image(self):
        commit = re.search(r"ARG FACE_MODELS_COMMIT=([0-9a-f]+)", self.text).group(1)
        self.assertEqual(MODELS_COMMIT, commit)
        self.assertEqual(
            MODEL_SHA256[DETECTOR_FILE],
            re.search(r"ARG YUNET_SHA256=([0-9a-f]+)", self.text).group(1),
        )
        self.assertEqual(
            MODEL_SHA256[RECOGNIZER_FILE],
            re.search(r"ARG SFACE_SHA256=([0-9a-f]+)", self.text).group(1),
        )
        for url in MODEL_URLS.values():
            self.assertIn(commit, url)

    def test_the_models_come_from_the_same_project_as_the_runtime_command(self):
        """download_face_models (for source installs) and the image use the same upstream files."""
        for url in MODEL_URLS.values():
            self.assertTrue(url.startswith("https://github.com/opencv/opencv_zoo/raw/"))
