"""The real engine loads its models and reads a photo; skipped where the models are not downloaded."""

import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

from facedetection.engine import (
    FaceEngineUnavailable,
    OpenCVEngine,
    get_engine,
    models_installed,
    set_engine,
    similarity,
    start_in_background,
)


@unittest.skipUnless(
    models_installed(), "run 'manage.py download_face_models' to enable"
)
class OpenCVEngineTests(unittest.TestCase):
    def test_a_photo_without_a_face_finds_none(self):
        import cv2

        blank = np.full((240, 320, 3), 128, dtype=np.uint8)
        _ok, encoded = cv2.imencode(".jpg", blank)
        self.assertEqual(OpenCVEngine().analyze(encoded.tobytes()), [])

    def test_garbage_bytes_find_none(self):
        self.assertEqual(OpenCVEngine().analyze(b"not an image"), [])


class EngineUnavailableTests(unittest.TestCase):
    def tearDown(self):
        set_engine(None)

    def test_missing_opencv_reads_as_unavailable_not_a_crash(self):
        set_engine(None)
        with mock.patch.dict(sys.modules, {"cv2": None}):
            with self.assertRaises(FaceEngineUnavailable):
                get_engine()

    def test_missing_models_read_as_unavailable(self):
        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(FaceEngineUnavailable):
                OpenCVEngine(empty)


class StartInBackgroundTests(unittest.TestCase):
    def tearDown(self):
        set_engine(None)

    def test_the_engine_loads_on_its_own_thread(self):
        loaded = []
        with mock.patch(
            "facedetection.engine.OpenCVEngine",
            side_effect=lambda: loaded.append(1) or object(),
        ):
            set_engine(None)
            start_in_background().join(5)
        self.assertEqual(loaded, [1])

    def test_missing_models_do_not_crash_the_thread(self):
        set_engine(None)
        with mock.patch(
            "facedetection.engine.OpenCVEngine",
            side_effect=FaceEngineUnavailable("no models"),
        ):
            start_in_background().join(5)


class SimilarityTests(unittest.TestCase):
    def test_same_vector_is_one_and_opposite_is_minus_one(self):
        vector = np.arange(1, 129, dtype=np.float32)
        self.assertAlmostEqual(similarity(vector, vector), 1.0, places=5)
        self.assertAlmostEqual(similarity(vector, -vector), -1.0, places=5)

    def test_zero_vector_is_zero(self):
        self.assertEqual(similarity(np.zeros(4), np.ones(4)), 0.0)
