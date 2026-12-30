"""
The sheet with the rows an import refused, kept for the person who imported.

It waits in the cache for an hour under the id of that person. The address asks for a
sign-in and finds only the sheets of the person who calls it.
"""

import uuid

import pandas as pd
from django.core.cache import cache
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from horilla.decorators import login_required

KEEP_SECONDS = 60 * 60


def _key(user, token):
    return f"import-errors:{user.pk}:{token}"


def keep_error_sheet(user, data_frame, file_name):
    """Keep ``data_frame`` as a workbook for ``user``; returns its path for the result page."""
    from base.import_template_data import write_import_xlsx

    # Same plain .xlsx layout as the "Download Template" files
    workbook = HttpResponse()
    write_import_xlsx(data_frame, workbook)
    token = uuid.uuid4()
    cache.set(_key(user, token), (file_name, workbook.content), KEEP_SECONDS)
    return reverse("import-error-sheet", args=[token]).lstrip("/")


def generate_error_report(user, error_list, columns, file_name):
    """Keep the error rows with these columns, without the columns no row fills."""
    data = {key: [item.get(key) for item in error_list] for key in columns}
    filled = {
        key: values
        for key, values in data.items()
        if any(value is not None for value in values)
    }
    return keep_error_sheet(user, pd.DataFrame(filled), file_name)


@login_required
@require_safe
def import_error_sheet(request, token):
    kept = cache.get(_key(request.user, token))
    if kept is None:
        return render(request, "404.html", status=404)
    file_name, content = kept
    response = HttpResponse(
        content,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{file_name}"'
    return response
