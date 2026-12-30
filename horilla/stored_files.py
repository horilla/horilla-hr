"""
Where the uploaded files are kept: on this computer or in a bucket (S3, Google Cloud).

A file in a bucket is opened through /media/ like any other, so that the same rule says
who may read it (base.media_access) and the same headers apply. The link a bucket makes
itself opens the file for everybody who has it, so no page and no answer of the API
shows it.
"""

import posixpath

from django.core.files.storage import default_storage
from django.urls import reverse


def files_are_local():
    """Whether the uploaded files are on this computer."""
    try:
        default_storage.path("file")
    except NotImplementedError:
        return False
    return True


def bucket_name(path):
    """The name of a file in the bucket for a path below /media/, or None."""
    # A bucket storage reads a backslash as a slash, after the path was checked.
    if not path or path.startswith("/") or "\\" in path or "\x00" in path:
        return None
    name = posixpath.normpath(path)
    return None if name.split("/", 1)[0] in (".", "..") else name


def file_link(field_file):
    """The address of an uploaded file on this site."""
    if field_file.storage is default_storage and not files_are_local():
        return reverse("protected_media", args=[field_file.name])
    return field_file.storage.url(field_file.name)
