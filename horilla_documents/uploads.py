"""Which files may be uploaded as an employee document."""

import os

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.utils.translation import gettext_lazy as _

ALLOWED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".odt", ".rtf", ".txt", ".md",
    ".xls", ".xlsx", ".ods", ".csv", ".ppt", ".pptx", ".odp",
    ".png", ".jpg", ".jpeg", ".jfif", ".gif", ".webp", ".bmp", ".tif", ".tiff",
    ".heic", ".heif", ".zip", ".rar", ".7z", ".eml", ".msg", ".p7m", ".p7s",
    ".mp3", ".m4a", ".wav", ".mp4", ".mov",
}  # fmt: skip


def check_document_file(upload):
    """Refuse a new upload whose type is not in ``ALLOWED_EXTENSIONS``."""
    if isinstance(upload, UploadedFile):
        extension = os.path.splitext(upload.name)[1].lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise ValidationError(
                _("File type %(ext)s is not allowed.") % {"ext": extension}
            )
    return upload


def may_register_asset(user):
    """Whether ``user`` may have a document registered as a digital asset."""
    return user is not None and user.has_perm("asset.add_asset")
