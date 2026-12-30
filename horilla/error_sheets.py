"""
The sheet of the rows that an import could not use.

It holds what the person uploaded, so only that person gets it, once.
"""

import uuid

from django.http import Http404
from django.urls import path

from horilla.horilla_middlewares import _thread_locals


def one_time_sheet(response, urlpatterns):
    """
    Serve ``response`` once, under a new address in ``urlpatterns``, to the person
    whose request made it. Returns the last part of the address.
    """
    request = getattr(_thread_locals, "request", None)
    owner = getattr(getattr(request, "user", None), "pk", None)
    name = f"error-sheet-{uuid.uuid4()}"

    def error_sheet(request):
        if owner is None or request.user.pk != owner:
            raise Http404
        urlpatterns[:] = [p for p in urlpatterns if getattr(p, "name", None) != name]
        return response

    urlpatterns.append(path(name, error_sheet, name=name))
    return name
