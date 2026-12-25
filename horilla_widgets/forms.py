"""
forms.py

Horilla forms
"""

from typing import Any, Dict

from django import forms
from django.db import DataError

from horilla.write_rules import WriteRuleFormMixin
from horilla_widgets.widgets.horilla_multi_select_field import (
    HorillaMultiSelectField,
    choice_error,
)

default_select_option_template = forms.Select.option_template_name
forms.Select.option_template_name = "horilla_widgets/horilla_select_option.html"


def _guard_model_choice_overflow():
    """
    Give every ModelChoiceField / ModelMultipleChoiceField one general error
    that names the field when a posted choice is not valid ("abc", an unknown
    id, or an id too large for the database integer column, which would
    otherwise raise OverflowError and return HTTP 500).
    """
    multiple_check = forms.ModelMultipleChoiceField._check_values
    single_to_python = forms.ModelChoiceField.to_python
    invalid_codes = ("invalid_pk_value", "invalid_choice")

    def _check_values(self, value):
        try:
            return multiple_check(self, value)
        except (OverflowError, DataError):
            raise choice_error(self.label)
        except forms.ValidationError as error:
            if error.code in invalid_codes:
                raise choice_error(self.label)
            raise

    def to_python(self, value):
        try:
            return single_to_python(self, value)
        except (OverflowError, DataError):
            raise choice_error(self.label)
        except forms.ValidationError as error:
            if error.code in invalid_codes:
                raise choice_error(self.label)
            raise

    forms.ModelMultipleChoiceField._check_values = _check_values
    forms.ModelChoiceField.to_python = to_python


_guard_model_choice_overflow()


def _clean_multi_select_ids(values, field_name, label=None):
    """
    Return the posted ids when every one is a plain whole number that fits in
    the database integer column; otherwise raise a form error instead of
    letting the ORM raise ValueError/OverflowError (HTTP 500).
    """
    if any(not (v.isascii() and v.isdecimal() and len(v) <= 9) for v in values):
        raise forms.ValidationError({field_name: choice_error(label or field_name)})
    return values


class HorillaForm(forms.Form):
    def clean(self) -> Dict[str, Any]:
        for field_name, field_instance in self.fields.items():
            if isinstance(field_instance, HorillaMultiSelectField):
                self.errors.pop(field_name, None)
                if len(self.data.getlist(field_name)) < 1:
                    raise forms.ValidationError({field_name: "This field is required"})
                cleaned_data = super().clean()
                employee_data = self.fields[field_name].queryset.filter(
                    id__in=_clean_multi_select_ids(
                        self.data.getlist(field_name),
                        field_name,
                        field_instance.label,
                    )
                )
                cleaned_data[field_name] = employee_data
        cleaned_data = super().clean()
        return cleaned_data


class HorillaModelForm(WriteRuleFormMixin, forms.ModelForm):
    def clean(self) -> Dict[str, Any]:
        for field_name, field_instance in self.fields.items():
            if isinstance(field_instance, HorillaMultiSelectField):
                self.errors.pop(field_name, None)
                if len(self.data.getlist(field_name)) < 1:
                    raise forms.ValidationError({field_name: "Thif field is required"})
                cleaned_data = super().clean()
                employee_data = self.fields[field_name].queryset.filter(
                    id__in=_clean_multi_select_ids(
                        self.data.getlist(field_name),
                        field_name,
                        field_instance.label,
                    )
                )
                cleaned_data[field_name] = employee_data
        cleaned_data = super().clean()
        return cleaned_data
