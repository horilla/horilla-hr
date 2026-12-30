"""
Finds faces in a photo and turns one into a template (a 128 number vector).

The real engine is OpenCV's YuNet detector and SFace recogniser (both small open-source ONNX models, see
``manage.py download_face_models``). Everything else talks to ``FaceEngine`` only, so tests plug in a fake.
"""

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from django.conf import settings

from horilla.upload_limits import check_pixels, image_header

logger = logging.getLogger(__name__)

DETECTOR_FILE = "face_detection_yunet_2023mar.onnx"
RECOGNIZER_FILE = "face_recognition_sface_2021dec.onnx"
# One pinned upstream commit, and each file's SHA-256, the same as the Dockerfile; a test keeps them together.
MODELS_COMMIT = "f12e12798e8314f7c074a6656816c048dcc95b7a"
MODEL_URLS = {
    DETECTOR_FILE: f"https://github.com/opencv/opencv_zoo/raw/{MODELS_COMMIT}/models/face_detection_yunet/{DETECTOR_FILE}",
    RECOGNIZER_FILE: f"https://github.com/opencv/opencv_zoo/raw/{MODELS_COMMIT}/models/face_recognition_sface/{RECOGNIZER_FILE}",
}
MODEL_SHA256 = {
    DETECTOR_FILE: "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    RECOGNIZER_FILE: "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
}


# how long a guidance frame waits for its turn, in seconds: the next frame is as good
GUIDE_WAIT = 0.2

# the picture types the apps send; nothing else is given to the decoder
PHOTO_FORMATS = ("JPEG", "PNG", "WEBP")

# the head-turn ratio the checks use, scaled so the app's degree thresholds (straight within 12, a turn of 25 from
# the straight photo) land clear of the server's own (neutral within 0.25, a turn of at least 0.18)
PROBE_DEGREES_PER_RATIO = 100


class FaceEngineUnavailable(Exception):
    """The models are not installed on this server."""


class FaceEngineBusy(Exception):
    """Another photo is being looked at; only on-screen guidance gives up on that."""


@dataclass
class FaceInfo:
    """One face found in a photo."""

    width: int  # width of the face box in pixels
    sharpness: float  # variance of the Laplacian over the face; low means blurred
    yaw: float  # head turn: about 0 facing the camera, grows either way as the head turns
    embedding: np.ndarray  # the template


@dataclass
class Probe:
    """Where the largest face sits in a camera frame, for on-screen guidance (no template is made)."""

    faces: int  # how many faces were found
    size: float = 0.0  # face width as a share of the frame width
    x: float = 0.5  # face centre across the frame, 0..1
    y: float = 0.5  # face centre down the frame, 0..1
    yaw: float = 0.0  # head turn, in roughly degrees
    rotation: int = 0  # the turn (clockwise degrees) that made the frame upright


class FaceEngine:
    """Implementations return every face found in the photo, largest first."""

    version = "none"

    def analyze(self, image_bytes):
        """Raises ``UploadRefused`` for a photo with more pixels than HORILLA_MAX_FACE_PIXELS."""
        raise NotImplementedError

    def probe(self, gray, width, height, rotation=0):
        """Guidance for one raw grey frame; tries the other three turns when no face is found."""
        raise NotImplementedError


def model_dir():
    return Path(
        getattr(settings, "FACE_MODEL_DIR", None)
        or Path(settings.BASE_DIR) / "facedetection" / "model_files"
    )


class OpenCVEngine(FaceEngine):
    version = "yunet2023mar-sface2021dec"

    def __init__(self, directory=None):
        try:
            import cv2
        except ImportError as error:
            raise FaceEngineUnavailable(
                "OpenCV is not installed; install opencv-python-headless."
            ) from error

        directory = Path(directory or model_dir())
        detector, recognizer = directory / DETECTOR_FILE, directory / RECOGNIZER_FILE
        if not (detector.is_file() and recognizer.is_file()):
            raise FaceEngineUnavailable(
                "Face models are missing; run 'manage.py download_face_models'."
            )
        self.cv2 = cv2
        self._detector_path = str(detector)
        self._detector = cv2.FaceDetectorYN.create(
            self._detector_path, "", (320, 320), 0.85
        )
        self._recognizer = cv2.FaceRecognizerSF.create(str(recognizer), "")
        # the detector keeps the size of its picture between two calls, and one engine serves every request
        self._in_use = threading.Lock()

    def analyze(self, image_bytes):
        cv2 = self.cv2
        # a small file can unpack to very many pixels: look at the size before it is decoded
        header = image_header(image_bytes, PHOTO_FORMATS)
        if header is None:
            return []
        check_pixels(header[1], header[2], "HORILLA_MAX_FACE_PIXELS")
        image = cv2.imdecode(
            np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR
        )
        if image is None:
            return []
        height, width = image.shape[:2]
        # photos from a phone are large; detect on a bounded copy, keep results in that copy's coordinates
        longest = max(height, width)
        if longest > 1280:
            scale = 1280 / longest
            image = cv2.resize(image, (int(width * scale), int(height * scale)))
        with self._in_use:
            return self._faces_in(image)

    def _faces_in(self, image):
        cv2 = self.cv2
        height, width = image.shape[:2]
        self._detector.setInputSize((width, height))
        _ok, rows = self._detector.detect(image)
        if rows is None:
            return []
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        found = []
        for row in sorted(rows, key=lambda r: -r[2] * r[3]):
            x, y, w, h = (int(max(v, 0)) for v in row[:4])
            landmarks = row[4:14].reshape(5, 2)
            eye_gap = float(landmarks[1][0] - landmarks[0][0]) or 1.0
            yaw = float(
                (landmarks[2][0] - (landmarks[0][0] + landmarks[1][0]) / 2) / eye_gap
            )
            patch = gray[y : y + h, x : x + w]
            sharpness = (
                float(cv2.Laplacian(patch, cv2.CV_64F).var()) if patch.size else 0.0
            )
            aligned = self._recognizer.alignCrop(image, row[:-1])
            embedding = self._recognizer.feature(aligned).flatten().astype(np.float32)
            found.append(
                FaceInfo(width=w, sharpness=sharpness, yaw=yaw, embedding=embedding)
            )
        return found

    def probe(self, gray, width, height, rotation=0):
        if not self._in_use.acquire(timeout=GUIDE_WAIT):
            raise FaceEngineBusy
        try:
            return self._probe(gray, width, height, rotation)
        finally:
            self._in_use.release()

    def _probe(self, gray, width, height, rotation):
        cv2 = self.cv2
        frame = np.frombuffer(gray, dtype=np.uint8).reshape(height, width)
        turns = {
            90: cv2.ROTATE_90_CLOCKWISE,
            180: cv2.ROTATE_180,
            270: cv2.ROTATE_90_COUNTERCLOCKWISE,
        }
        for step in range(4):
            degrees = (rotation + step * 90) % 360
            upright = frame if degrees == 0 else cv2.rotate(frame, turns[degrees])
            image = cv2.cvtColor(np.ascontiguousarray(upright), cv2.COLOR_GRAY2BGR)
            rows_high, rows_wide = image.shape[:2]
            self._detector.setInputSize((rows_wide, rows_high))
            _ok, rows = self._detector.detect(image)
            if rows is None or not len(rows):
                continue
            row = max(rows, key=lambda r: r[2] * r[3])
            landmarks = row[4:14].reshape(5, 2)
            eye_gap = float(landmarks[1][0] - landmarks[0][0]) or 1.0
            ratio = float(
                (landmarks[2][0] - (landmarks[0][0] + landmarks[1][0]) / 2) / eye_gap
            )
            return Probe(
                faces=len(rows),
                size=float(row[2]) / rows_wide,
                x=float(row[0] + row[2] / 2) / rows_wide,
                y=float(row[1] + row[3] / 2) / rows_high,
                yaw=round(ratio * PROBE_DEGREES_PER_RATIO, 1),
                rotation=degrees,
            )
        return Probe(faces=0, rotation=rotation)


_engine = None
_lock = threading.Lock()


def get_engine():
    """The engine in use; built on first use. Raises ``FaceEngineUnavailable`` when the models are missing."""
    global _engine
    if _engine is None:
        with _lock:
            if _engine is None:
                try:
                    _engine = OpenCVEngine()
                except FaceEngineUnavailable as error:
                    logger.error("Face matching is unavailable: %s", error)
                    raise
    return _engine


def start_in_background():
    """Load the engine on its own thread so the first face request does not wait for the models."""

    def load():
        try:
            get_engine()
        except FaceEngineUnavailable:
            pass  # already logged by get_engine

    thread = threading.Thread(target=load, name="face-engine", daemon=True)
    thread.start()
    return thread


def set_engine(engine):
    """Replace the engine (tests); ``None`` goes back to the real one."""
    global _engine
    _engine = engine


def similarity(a, b):
    """Cosine similarity of two templates."""
    denominator = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denominator) if denominator else 0.0


def requirements_report():
    """What face matching needs on this server, each with whether it is there and how to put it right."""
    from importlib.util import find_spec

    directory = model_dir()
    items = []
    for module, name, package in (
        ("cv2", "OpenCV", "opencv-python-headless"),
        ("numpy", "NumPy", "numpy"),
        ("cryptography", "Cryptography", "cryptography"),
    ):
        items.append(
            {
                "name": name,
                "what": f"Python Package {package}",
                "ok": find_spec(module) is not None,
                "fix": "pip install -r requirements.txt",
            }
        )
    for filename, name in (
        (DETECTOR_FILE, "Face Detector Model"),
        (RECOGNIZER_FILE, "Face Recognition Model"),
    ):
        items.append(
            {
                "name": name,
                "what": f"File {filename} In {directory}",
                "ok": (directory / filename).is_file(),
                "fix": "python manage.py download_face_models",
            }
        )
    return items


def models_installed():
    directory = model_dir()
    return all(
        os.path.isfile(directory / name) for name in (DETECTOR_FILE, RECOGNIZER_FILE)
    )
