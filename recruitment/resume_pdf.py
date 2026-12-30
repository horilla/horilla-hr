"""
Opening a resume to read its text. Every place that reads one goes through
here, so a file that is too large, has too many pages or is no PDF gets a clear
answer (`horilla.upload_limits.UploadRefused`) before it is worked on.
"""

from contextlib import contextmanager

import pymupdf
from django.conf import settings
from django.utils.translation import gettext_lazy as _

from horilla.rate_limit import within_limit
from horilla.upload_limits import UploadRefused, check_pages, check_pdf

# The names, addresses and skills of a person are found long before this.
MOST_TEXT = 200_000


@contextmanager
def open_resume(file):
    """The PDF of an upload or of a stored file, on any storage."""
    check_pdf(file)
    file.seek(0)
    try:
        document = pymupdf.open(stream=file.read(), filetype="pdf")
    except Exception as error:  # noqa: BLE001 - the many ways a PDF is damaged
        raise UploadRefused(_("The PDF could not be read.")) from error
    with document:
        if document.needs_pass:
            raise UploadRefused(_("The PDF is protected with a password."))
        check_pages(len(document))
        yield document


def may_read_resume(user):
    """Count one reading for the person; False after too many in a minute."""
    return within_limit(
        f"resume-read:{user.pk}", settings.HORILLA_RESUME_READS_PER_MINUTE, 60
    )
