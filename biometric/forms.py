# pylint: disable=too-few-public-methods
"""
Module containing forms for managing biometric devices and associated data.

This module provides Django forms for creating and managing biometric devices,
employee biometric data, COSEC users, and related configurations.
"""

import datetime
import re

from django import forms
from django.db.models import Q
from django.template.loader import render_to_string
from django.utils.translation import gettext_lazy as _

from base.forms import Form, ModelForm
from base.methods import reload_queryset
from employee.filters import EmployeeFilter
from employee.models import Employee
from horilla.horilla_middlewares import _thread_locals
from horilla.secret_fields import KeepSavedSecretsMixin
from horilla_widgets.forms import default_select_option_template
from horilla_widgets.widgets.horilla_multi_select_field import HorillaMultiSelectField
from horilla_widgets.widgets.select_widgets import HorillaMultiSelectWidget

from .models import BiometricDevices, BiometricEmployees, validate_schedule_time_format


class BiometricDeviceForm(KeepSavedSecretsMixin, ModelForm):
    """
    Form for creating and updating biometric device configurations.

    This form is used to create and update biometric device configurations.
    It includes fields for specifying the device name, IP address, TCP communication port,
    and other relevant settings. Additionally, it excludes fields related to scheduler
    settings and device activation status.
    """

    secret_fields = ("zk_password", "bio_password", "api_key", "api_secret")

    cols = {
        "name": 12,
        "location": 12,
        "machine_type": 12,
        "machine_ip": 12,
        "port": 12,
        "cosec_username": 12,
        "cosec_password": 12,
        "anviz_request_id": 12,
        "api_url": 12,
        "api_key": 12,
        "api_secret": 12,
    }

    class Meta:
        """
        Meta class to add additional options
        """

        model = BiometricDevices
        fields = "__all__"
        exclude = [
            "is_scheduler",
            "scheduler_duration",
            "last_fetch_date",
            "last_fetch_time",
            "is_active",
        ]
        widgets = {
            "machine_type": forms.Select(
                attrs={
                    "id": "machineTypeInput",
                    "onchange": "machineTypeChange($(this))",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        company_widget = self.fields["company_id"].widget
        if isinstance(company_widget, forms.Select):
            company_widget.option_template_name = default_select_option_template


class BiometricDeviceSchedulerForm(ModelForm):
    """
    Form for updating the scheduler duration of a biometric device.

    This form is used to update the scheduler duration of a biometric
    device to fetch attendance data.
    It includes a field for entering the scheduler duration in the format HH:MM.
    """

    cols = {"scheduler_duration": 12}

    class Meta:
        """
        Meta class to add additional options
        """

        model = BiometricDevices
        fields = ["scheduler_duration"]
        labels = {
            "scheduler_duration": _("Interval duration"),
        }

    def clean_scheduler_duration(self):
        """
        The device is not scheduled yet while this form is filled in, so the
        model skips this check; validate the interval here instead.
        """
        value = self.cleaned_data.get("scheduler_duration")
        validate_schedule_time_format(value or "")
        return value


class EmployeeBiometricAddForm(Form):
    """
    Form for adding employees to a biometric device.

    This form allows administrators to add employees to a biometric device
    for biometric authentication. It includes a field for selecting employees from
    a queryset and ensures that only active employees not already associated with
    a 'zk' type biometric device are available for selection.
    """

    employee_ids = HorillaMultiSelectField(
        queryset=Employee.objects.all(),
        widget=HorillaMultiSelectWidget(
            filter_route_name="employee-widget-filter",
            filter_class=EmployeeFilter,
            filter_instance_context_name="f",
            filter_template_path="employee_filters.html",
        ),
        label=_("Employees"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = getattr(_thread_locals, "request")
        self.device_id = (
            self.request.resolver_match.kwargs.get("device_id", None)
            if self.request.resolver_match
            else None
        )
        # Mapped employees stay listed, so picking one says why it is refused
        self.fields["employee_ids"].queryset = Employee.objects.filter(is_active=True)


class CosecUserAddForm(Form):
    """
    Form for adding users to a COSEC biometric device.

    This form allows administrators to add multiple users to a COSEC biometric device
    for biometric authentication. It includes a field for selecting users from
    a queryset and ensures that only active users not already associated with
    a 'cosec' type biometric device are available for selection.
    """

    employee_ids = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.all(),
        widget=forms.SelectMultiple(),
        label=_("Employees"),
    )

    def __init__(self, *args, device_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        cosec_employee_ids = BiometricEmployees.objects.filter(
            device_id=device_id
        ).values_list("employee_id", flat=True)
        self.fields["employee_ids"].queryset = Employee.objects.filter(
            is_active=True
        ).exclude(id__in=cosec_employee_ids)


class COSECUserForm(Form):
    """
    Form for adding or updating users in a COSEC biometric device.

    This form allows administrators to add or update users in a COSEC biometric
    device. It includes fields for specifying the user's name, whether the user
    is active, whether the user is a VIP user, whether validity is enabled for
    the user, the validity end date, and whether to bypass finger-based
    authentication for the user. It provides validation to ensure that the
    name does not exceed 15 characters and that the validity end date is
    provided when validity is enabled.
    """

    name = forms.CharField(
        label=_("Employee Name"),
        help_text=_("15 characters max."),
        widget=forms.TextInput(attrs={"class": "oh-input w-100"}),
    )
    user_active = forms.BooleanField(
        initial=False,
        required=False,
        widget=forms.CheckboxInput(),
    )
    vip = forms.BooleanField(
        initial=False,
        required=False,
        widget=forms.CheckboxInput(),
    )
    validity_enable = forms.BooleanField(
        initial=False,
        required=False,
        widget=forms.CheckboxInput(),
    )
    validity_end_date = forms.DateField(
        required=False,
        widget=forms.DateInput(
            attrs={"type": "date", "class": "oh-input w-100 form-control"}
        ),
    )
    by_pass_finger = forms.BooleanField(
        initial=False,
        required=False,
        widget=forms.CheckboxInput(),
    )

    def clean(self):
        cleaned_data = super().clean()
        if len(cleaned_data["name"]) > 15:
            raise forms.ValidationError(
                _("Maximum 15 characters allowed for Name in COSEC Biometric Device")
            )
        if cleaned_data["validity_enable"]:
            if cleaned_data.get("validity_end_date") is None:
                raise forms.ValidationError(
                    _(
                        "When the Validity field is enabled, a Validity End Date is required."
                    )
                )


class DahuaUserForm(Form):
    """
    This form is used to map a Horilla employee to a user entry on a Dahua biometric device.
    """

    CARD_STATUS_CHOICES = [
        (0, "Normal"),
        (1 << 0, "Reported for loss"),
        (1 << 1, "Canceled"),
        (1 << 2, "Frozen"),
        (1 << 3, "Arrearage"),
        (1 << 4, "Overdue"),
        (1 << 5, "Pre-arrearage (The door still can be unlocked with a voice prompt)"),
    ]
    CARD_TYPE_CHOICES = [
        (0, "Ordinary card"),
        (1, "VIP card"),
        (2, "Guest card"),
        (3, "Patrol card"),
        (4, "Blocklist card"),
        (5, "Duress card"),
    ]
    employee = forms.ModelChoiceField(
        queryset=Employee.objects.all(),
        widget=forms.Select(),
        label=_("Employee"),
    )
    card_no = forms.CharField(max_length=50, required=True, label=_("Card Number"))
    user_id = forms.CharField(max_length=50, required=True, label=_("User ID"))
    card_status = forms.ChoiceField(
        choices=CARD_STATUS_CHOICES,
        required=False,
        label=_("Card Status"),
        initial=0,
    )
    card_type = forms.ChoiceField(
        choices=CARD_TYPE_CHOICES, required=False, label=_("Card Type")
    )
    password = forms.CharField(max_length=50, required=False, label=_("Password"))
    forms.DateTimeField(
        widget=forms.DateTimeInput(
            attrs={"class": "oh-input w-100", "type": "datetime-local"}
        ),
    )
    valid_date_start = forms.DateTimeField(
        required=False,
        label=_("Valid Date Start"),
        widget=forms.DateTimeInput(
            attrs={"class": "oh-input w-100", "type": "datetime-local"}
        ),
    )
    valid_date_end = forms.DateTimeField(
        required=False,
        label=_("Valid Date End"),
        widget=forms.DateTimeInput(
            attrs={"class": "oh-input w-100", "type": "datetime-local"}
        ),
    )

    def __init__(self, *args, **kwargs):
        self.request = getattr(_thread_locals, "request")
        self.device_id = (
            self.request.resolver_match.kwargs.get("device_id", None)
            if self.request.resolver_match
            else None
        )
        super().__init__(*args, **kwargs)
        reload_queryset(self.fields)
        self.fields["employee"].widget.attrs.update(
            {
                "hx-include": "#dahuaBiometricUserForm",
                "hx-target": "#id_user_id",
                "hx-swap": "outerHTML",
                "hx-trigger": "change",
                "hx-get": "/biometric/find-employee-badge-id",
            }
        )

    def as_p(self):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """

        context = {"form": self}
        table_html = render_to_string("normal_form.html", context)
        return table_html

    def clean(self):
        cleaned_data = super().clean()
        device = None
        error_fields = {}
        card_no = cleaned_data.get("card_no")
        user_id = cleaned_data.get("user_id")

        if self.device_id:
            device = BiometricDevices.find(self.device_id)

        if card_no and device:
            if BiometricEmployees.objects.filter(
                dahua_card_no=card_no, device_id=device
            ).exists():
                error_fields["card_no"] = _("This Card Number already exists.")

        if user_id and device:
            if BiometricEmployees.objects.filter(
                user_id=user_id, device_id=device
            ).exists():
                error_fields["user_id"] = _("This User ID already exists.")

        if error_fields:
            raise forms.ValidationError(error_fields)

        return cleaned_data


class MapBioUsers(ModelForm):
    """
    Form for mapping biometric users to Horilla employees.

    This form is used to associate a biometric user (from a biometric device) with
    an employee in the Horilla system.
    """

    class Meta:
        """
        Meta class to add additional options
        """

        model = BiometricEmployees
        fields = ["employee_id", "user_id"]

    def __init__(self, *args, **kwargs):
        self.request = getattr(_thread_locals, "request")
        self.device_id = (
            self.request.resolver_match.kwargs.get("device_id", None)
            if self.request.resolver_match
            else None
        )
        super().__init__(*args, **kwargs)
        if self.device_id:
            already_mapped_employees = BiometricEmployees.objects.filter(
                device_id=self.device_id
            ).values_list("employee_id", flat=True)
            self.fields["employee_id"].queryset = Employee.objects.exclude(
                Q(id__in=already_mapped_employees) | Q(is_active=False)
            )
        self.fields["user_id"].required = True

    def as_p(self):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """

        context = {"form": self}
        table_html = render_to_string("normal_form.html", context)
        return table_html

    def clean(self):
        cleaned_data = super().clean()
        user_id = cleaned_data.get("user_id")
        user_id_label = self.fields["user_id"].label or "User ID"
        if self.device_id and user_id:
            if BiometricEmployees.objects.filter(
                user_id=user_id, device_id=self.device_id
            ).exists():
                raise forms.ValidationError(
                    {
                        "user_id": _(
                            "This biometric %(label)s is already mapped with an employee"
                        )
                        % {"label": user_id_label}
                    }
                )

        return cleaned_data


class BiometricFetchRangeForm(Form):
    """Import every punch a device holds from a start date on, for everyone or for chosen employees."""

    start_date = forms.DateField(
        label=_("Start Date"),
        widget=forms.DateInput(attrs={"type": "date", "class": "oh-input w-100"}),
    )
    badge_ids = forms.CharField(
        label=_("Badge IDs"),
        required=False,
        help_text=_("Optional, Separated By Commas Or New Lines."),
        widget=forms.Textarea(
            attrs={
                "rows": 2,
                "class": "oh-input w-100",
                "placeholder": _("Badge IDs, Comma Separated"),
            }
        ),
    )
    employees = HorillaMultiSelectField(
        queryset=Employee.objects.filter(is_active=True),
        widget=HorillaMultiSelectWidget(
            filter_route_name="employee-widget-filter",
            filter_class=EmployeeFilter,
            filter_instance_context_name="f",
            filter_template_path="employee_filters.html",
            required=False,
        ),
        label=_("Employees"),
        required=False,
    )

    def clean_start_date(self):
        """A start date cannot be in the future."""
        value = self.cleaned_data["start_date"]
        if value > datetime.date.today():
            raise forms.ValidationError(_("The Start Date Cannot Be In The Future."))
        return value

    def clean(self):
        """Turn the badge ids and the chosen employees into one set of employee ids."""
        cleaned = super().clean()
        badges = [b for b in re.split(r"[\s,;]+", cleaned.get("badge_ids") or "") if b]
        found = {e.badge_id: e.pk for e in Employee.objects.filter(badge_id__in=badges)}
        self.unknown_badges = [b for b in badges if b not in found]
        if self.unknown_badges and not self.errors:
            self.add_error(
                "badge_ids",
                _("No Employee Has The Badge ID: %(ids)s")
                % {"ids": ", ".join(self.unknown_badges)},
            )
        ids = set(found.values()) | {e.pk for e in (cleaned.get("employees") or [])}
        cleaned["employee_ids"] = ids or None
        return cleaned
