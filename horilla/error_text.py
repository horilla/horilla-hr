"""
What a person is told when something fails.

The text of an exception may name tables, columns, file paths, other servers or
other people's records. ``error_text()`` passes on what was written for a person: a
validation message, a refusal, the exceptions that Horilla itself defines. Anything
else goes to the log, and the person reads a fixed sentence.
"""

import logging

from django.apps import apps
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db.models import ProtectedError
from django.http import Http404
from django.utils.translation import gettext as _
from rest_framework.exceptions import APIException

logger = logging.getLogger(__name__)


def _written_here(error):
    """Whether the class of ``error`` belongs to one of Horilla's own modules."""
    module = type(error).__module__
    if module.startswith("horilla."):
        return True
    config = apps.get_containing_app_config(module)
    return bool(config) and not config.path.count("site-packages")


def error_text(error):
    """The text to show for ``error``; call it in the ``except`` block."""
    if isinstance(error, ValidationError):
        return " ".join(str(message) for message in error.messages)
    if isinstance(error, APIException):
        return str(error.detail)
    if isinstance(error, (ObjectDoesNotExist, Http404)):
        return _("The record was not found.")
    if isinstance(error, PermissionDenied):
        return str(error) or _("You don't have permission.")
    if _written_here(error):
        return str(error)
    if isinstance(error, ProtectedError):
        return _("This record is in use, so it cannot be deleted.")
    if isinstance(error, (ValueError, TypeError)):
        logger.warning("a value was not usable", exc_info=error)
        return _("A value in the request is not valid.")
    logger.error("the action failed", exc_info=error)
    return _("Something went wrong. The details are in the log of the server.")
