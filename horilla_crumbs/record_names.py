"""The text of a breadcrumb that stands for one record (/helpdesk/ticket-detail/7/)."""

from django.utils.text import capfirst

from horilla.readable_rows import readable_rows


def record_name(request, model, pk) -> str:
    """
    The name of the ``model`` record ``pk`` for a person who may see it (see
    ``horilla.readable_rows``). Everybody else sees the kind of record ("Ticket"), and
    so does the page of a record that does not exist.
    """
    obj = readable_rows(request, model.objects.filter(pk=pk)).first()
    if obj is None:
        return capfirst(str(model._meta.verbose_name))
    # A model can name its own crumb when its str() is too long for one.
    name = obj.breadcrumb_name() if hasattr(obj, "breadcrumb_name") else obj
    return str(name).strip()
