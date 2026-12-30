"""
Reading the text of a resume. Every place that reads one goes through here, so a file
that is too large, has too many pages, takes too long or is no PDF gets a clear answer
(`horilla.upload_limits.UploadRefused`). The PDF itself is opened in a process of its own
with a limit for time and memory, see ``resume_child.py``.
"""

import json
import logging
import os
import time
from importlib.util import find_spec

from django.conf import settings
from django.core.cache import cache
from django.utils.translation import gettext_lazy as _

from horilla.limited_process import (
    ProcessNotStarted,
    ProcessStopped,
    ProcessTooSlow,
    run_limited,
)
from horilla.rate_limit import within_limit
from horilla.upload_limits import UploadRefused, check_pages, check_pdf, limit

logger = logging.getLogger(__name__)

# The names, addresses and skills of a person are found long before this.
MOST_TEXT = 200_000

_CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "resume_child.py")


class ResumeTooSlow(UploadRefused):
    """The time for this resume was up."""


def read_resume(file, *, fonts=False, most_text=MOST_TEXT, seconds=None):
    """
    The text of the PDF of an upload or of a stored file, on any storage; with ``fonts``
    a list of [text, font size]. At most ``seconds`` (HORILLA_RESUME_SECONDS).
    """
    check_pdf(file)
    file.seek(0)
    seconds = settings.HORILLA_RESUME_SECONDS if seconds is None else seconds
    order = {
        "packages": os.path.dirname(os.path.dirname(find_spec("pymupdf").origin)),
        "seconds": seconds,
        "memory_mb": settings.HORILLA_RESUME_MEMORY_MB,
        "most_pages": limit("HORILLA_MAX_RESUME_PAGES"),
        "most_text": most_text,
        "fonts": fonts,
    }
    try:
        answer = run_limited(
            _CHILD, json.dumps(order).encode() + b"\n" + file.read(), seconds
        )
    except ProcessTooSlow:
        raise ResumeTooSlow(_("The PDF takes too long to read.")) from None
    except (ProcessNotStarted, ProcessStopped) as error:
        logger.error("A resume could not be read: %s", error)
        raise UploadRefused(_("The PDF could not be read.")) from error
    if "unreadable" in answer:
        raise UploadRefused(_("The PDF could not be read."))
    if "password" in answer:
        raise UploadRefused(_("The PDF is protected with a password."))
    check_pages(answer["pages"])
    return answer["spans"] if fonts else answer["text"]


def stored_resume_texts(resumes):
    """
    Each resume with its text: "" when it cannot be read, None when the time for the whole
    list (HORILLA_RESUME_LIST_SECONDS) was up before. A text is kept for a day, so a long
    list goes on at the next visit and a slow resume costs its time once.
    """
    until = time.monotonic() + settings.HORILLA_RESUME_LIST_SECONDS
    for resume in resumes:
        key = f"resume_text_{resume.pk}_{resume.file.name}"
        text = cache.get(key)
        if text is None:
            text = _text_in_time(resume.file, until - time.monotonic())
            if text is not None:
                cache.set(key, text, timeout=24 * 60 * 60)
        yield resume, text


def _text_in_time(file, left):
    if left <= 0:
        return None
    seconds = min(left, settings.HORILLA_RESUME_SECONDS)
    try:
        return read_resume(file, seconds=seconds)
    except ResumeTooSlow:
        # Not its own fault when it did not have its whole time.
        return "" if seconds == settings.HORILLA_RESUME_SECONDS else None
    except (UploadRefused, OSError):
        # Listed as one to look at by hand; the others are still ranked.
        return ""


def may_read_resume(user):
    """Count one reading for the person; False after too many in a minute."""
    return within_limit(
        f"resume-read:{user.pk}", settings.HORILLA_RESUME_READS_PER_MINUTE, 60
    )
