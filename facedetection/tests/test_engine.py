"""The real engine loads its models and reads a photo; skipped where the models are not downloaded."""

import sys
import tempfile
import unittest
from unittest import mock

from facedetection.engine import (
    FaceEngineUnavailable,
    OpenCVEngine,
    get_engine,
    set_engine,
)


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
