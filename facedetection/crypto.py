"""Seals face templates at rest with a key derived from the project's secret key."""

import base64
import hashlib

import numpy as np
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _fernet():
    key = hashlib.sha256(("face-template:" + settings.SECRET_KEY).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def seal(vector):
    """Encrypt a float vector for storage."""
    return _fernet().encrypt(np.asarray(vector, dtype=np.float32).tobytes())


def unseal(blob):
    """The vector sealed in ``blob``, or None when it is missing or cannot be read."""
    if not blob:
        return None
    try:
        return np.frombuffer(_fernet().decrypt(bytes(blob)), dtype=np.float32)
    except (InvalidToken, ValueError):
        return None
