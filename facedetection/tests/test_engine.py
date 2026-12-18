"""The real engine loads its models and reads a photo; skipped where the models are not downloaded."""

import unittest

import numpy as np

from facedetection.engine import OpenCVEngine, models_installed, similarity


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


class SimilarityTests(unittest.TestCase):
    def test_same_vector_is_one_and_opposite_is_minus_one(self):
        vector = np.arange(1, 129, dtype=np.float32)
        self.assertAlmostEqual(similarity(vector, vector), 1.0, places=5)
        self.assertAlmostEqual(similarity(vector, -vector), -1.0, places=5)

    def test_zero_vector_is_zero(self):
        self.assertEqual(similarity(np.zeros(4), np.ones(4)), 0.0)
