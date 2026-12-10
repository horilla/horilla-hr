"""
horilla_multi_select_field.py
This module is used to write cutom multiple select field
"""

from django import forms
from django.apps import apps
from django.db import DataError
from django.utils.translation import gettext_lazy as _

from horilla_widgets.widgets.select_widgets import HorillaMultiSelectWidget


def choice_error(field_label):
    """
    The error shown when a posted choice is not a valid option, naming the
    field, e.g. "Select a valid Company. That choice is not one of the
    available choices."
    """
    return forms.ValidationError(
        _("Select a valid %(field)s. That choice is not one of the available choices.")
        % {"field": str(field_label or _("choice"))},
        code="invalid_choice",
    )


class SafeMultipleChoiceMixin:
    """Report ids too large for the database integer column as invalid choices."""

    def _check_values(self, value):
        # An id too large for the database integer column makes the ORM raise
        # OverflowError (HTTP 500); report it as an invalid choice instead.
        try:
            return super()._check_values(value)
        except (OverflowError, DataError):
            raise choice_error(self.label)


class SafeModelMultipleChoiceField(
    SafeMultipleChoiceMixin, forms.ModelMultipleChoiceField
):
    pass


class HorillaMultiSelectField(SafeMultipleChoiceMixin, forms.ModelMultipleChoiceField):
    """
    Employee multi-select field that defaults to every employee and the picker widget.
    """

    def __init__(self, queryset="", *, widget=None, **kwargs):
        self.uses_default_queryset = isinstance(queryset, str) and queryset == ""
        if self.uses_default_queryset:
            queryset = apps.get_model("employee", "Employee").objects.none()
        super().__init__(
            queryset, widget=widget or HorillaMultiSelectWidget(), **kwargs
        )

    def __deepcopy__(self, memo):
        result = super().__deepcopy__(memo)
        if self.uses_default_queryset:
            result.queryset = apps.get_model("employee", "Employee").objects.all()
        return result
