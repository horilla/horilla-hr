"""A face engine for tests: a "photo" is the text ``person|yaw=0.0|w=120|sharp=100`` instead of pixels."""

import hashlib

import numpy as np

from facedetection.engine import FaceEngine, FaceInfo, Probe


def photo(person, yaw=0.0, width=120, sharp=100, faces=1):
    """The fake photo of ``person``; ``faces`` > 1 puts more people in the frame, ``faces`` = 0 none."""
    return f"{person}|yaw={yaw}|w={width}|sharp={sharp}|faces={faces}".encode()


def _vector(person, shade):
    seed = int.from_bytes(hashlib.sha256(person.encode()).digest()[:4], "big")
    base = np.random.default_rng(seed).normal(size=128)
    noise = np.random.default_rng(shade).normal(size=128) * 0.05
    return (base + noise).astype(np.float32)


class FakeEngine(FaceEngine):
    version = "fake-1"
    probe_result = None  # set a ``Probe`` to script what ``probe`` answers

    def probe(self, gray, width, height, rotation=0):
        return self.probe_result or Probe(
            faces=1, size=0.5, x=0.5, y=0.5, yaw=0.0, rotation=rotation
        )

    def analyze(self, image_bytes):
        try:
            person, *fields = image_bytes.decode().split("|")
            values = dict(field.split("=") for field in fields)
        except ValueError:
            return []
        count = int(values.get("faces", 1))
        return [
            FaceInfo(
                width=int(values.get("w", 120)),
                sharpness=float(values.get("sharp", 100)),
                yaw=float(values.get("yaw", 0)),
                embedding=_vector(person, shade=index + len(image_bytes)),
            )
            for index in range(count)
        ]
