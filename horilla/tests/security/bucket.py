"""A file store that answers as one in a bucket: no path on this computer, a backslash is
a slash in a name, and links that open a file for whoever has them."""

import posixpath

from django.core.files.base import ContentFile
from django.core.files.storage import Storage

BUCKET = "https://bucket.example"


class BucketStorage(Storage):
    def __init__(self):
        self.objects = {}

    def _key(self, name):
        key = posixpath.normpath(name).replace("\\", "/")
        return posixpath.normpath(posixpath.join("/", key)).lstrip("/")

    def _save(self, name, content):
        self.objects[self._key(name)] = content.read()
        return name

    def _open(self, name, mode="rb"):
        if self._key(name) not in self.objects:
            raise FileNotFoundError(name)
        return ContentFile(self.objects[self._key(name)], name=name)

    def exists(self, name):
        return self._key(name) in self.objects

    def delete(self, name):
        self.objects.pop(self._key(name), None)

    def size(self, name):
        return len(self.objects[self._key(name)])

    def url(self, name):
        return f"{BUCKET}/{name}?signature=for-everybody"


BUCKET_STORAGES = {
    "default": {"BACKEND": "horilla.tests.security.bucket.BucketStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
