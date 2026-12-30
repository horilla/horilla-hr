"""
forms.py

This module contains the form classes used in the application.

Each form represents a specific functionality or data input in the
application. They are responsible for validating
and processing user input data.

Classes:
- YourForm: Represents a form for handling specific data input.

Usage:
from django import forms

class YourForm(forms.Form):
    field_name = forms.CharField()

    def clean_field_name(self):
        # Custom validation logic goes here
        pass
"""

from datetime import datetime
from typing import Any

from django import forms
from django.template.loader import render_to_string
from django.urls import reverse, reverse_lazy
from django.utils.translation import gettext_lazy as _

from base.forms import ModelForm
from base.methods import (
    filtersubordinatesemployeemodel,
    is_reportingmanager,
    reload_queryset,
)
from base.models import Department, JobPosition
from base.widgets import RichTextEditor
from employee.forms import MultipleFileField
from employee.models import Employee
from helpdesk.methods import clean_raised_on
from helpdesk.models import (
    FAQ,
    Attachment,
    Comment,
    DepartmentManager,
    FAQCategory,
    Ticket,
    TicketType,
)
from horilla import horilla_middlewares


class TicketTypeForm(ModelForm):

    cols = {"title": 12, "type": 12, "prefix": 12}

    class Meta:
        model = TicketType
        fields = "__all__"
        exclude = ["is_active"]

    def clean(self):
        cleaned_data = super().clean()
        title = cleaned_data.get("title")
        prefix = cleaned_data.get("prefix")
        instance = self.instance

        request = getattr(horilla_middlewares._thread_locals, "request", None)
        from base.auth_backends import resolve_company_id_for_new_record

        company_id = resolve_company_id_for_new_record(request)
        if company_id:
            from base.models import Company as CompanyModel

            company = CompanyModel.find(company_id)
            qs_title = TicketType.objects.filter(title=title, company_id=company)
            qs_prefix = TicketType.objects.filter(prefix=prefix, company_id=company)
        else:
            qs_title = TicketType.objects.filter(title=title, company_id__isnull=True)
            qs_prefix = TicketType.objects.filter(
                prefix=prefix, company_id__isnull=True
            )

        if instance.pk:
            qs_title = qs_title.exclude(pk=instance.pk)
            qs_prefix = qs_prefix.exclude(pk=instance.pk)

        if title and qs_title.exists():
            self.add_error("title", _("Ticket type with this title already exists."))
        if prefix and qs_prefix.exists():
            self.add_error("prefix", _("Ticket type with this prefix already exists."))

        return cleaned_data

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("horilla_form.html", context)
        return table_html


class FAQForm(ModelForm):

    cols = {"question": 12, "answer": 12, "tags": 12}

    class Meta:
        model = FAQ
        fields = "__all__"
        exclude = ["is_active"]
        widgets = {
            "category": forms.HiddenInput(),
            "tags": forms.SelectMultiple(
                attrs={
                    "class": "oh-select oh-select-2 select2-hidden-accessible",
                    "onchange": "updateTag(this)",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        """
        Initializes the Ticket tag form instance.
        If an instance is provided, sets the initial value for the form's .
        """
        super().__init__(*args, **kwargs)
        self.fields["tags"].choices = list(self.fields["tags"].choices)
        self.fields["tags"].choices.append(("create_new_tag", "Create new tag"))


class RaisedOnMixin:
    """The department, job position or employee a ticket is forwarded to must exist."""

    def clean(self, *args, **kwargs):
        cleaned_data = super().clean(*args, **kwargs)
        if cleaned_data is None:
            cleaned_data = self.cleaned_data
        if cleaned_data.get("assigning_type") and cleaned_data.get("raised_on"):
            raised_on = clean_raised_on(
                cleaned_data["assigning_type"],
                cleaned_data["raised_on"],
                ticket=self.stored_ticket,
            )
            if raised_on is None:
                self.add_error(
                    "raised_on",
                    _(
                        "Select a valid choice. That choice is not one of the"
                        " available choices."
                    ),
                )
            else:
                cleaned_data["raised_on"] = raised_on
        return cleaned_data

    @property
    def stored_ticket(self):
        """The ticket as saved; the form's own instance already holds the new values."""
        pk = getattr(self.instance, "pk", None)
        return Ticket.objects.filter(pk=pk).first() if pk else None


class TicketForm(RaisedOnMixin, ModelForm):

    # The additional fields of the record are filled in here.
    dynamic_fields = True

    cols = {"description": 12, "tags": 12}

    class Meta:
        model = Ticket
        fields = [
            "id",
            "title",
            "employee_id",
            "description",
            "ticket_type",
            "priority",
            "assigning_type",
            "raised_on",
            "deadline",
            "tags",
        ]
        widgets = {
            "deadline": forms.DateInput(attrs={"type": "date"}),
            "raised_on": forms.Select(
                attrs={"class": "oh-select oh-select-2", "required": "true"}
            ),
            "description": RichTextEditor(attrs={"hidden": True}),
        }

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("horilla_form.html", context)
        return table_html

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields.pop("attachment", None)
        else:
            self.fields["attachment"] = MultipleFileField(
                label="Attachements", required=False
            )
        request = getattr(horilla_middlewares._thread_locals, "request", None)
        if self.instance and self.instance.pk:
            is_manager = self.instance.can_manage_priority()
        else:
            is_manager = request.user.has_perm("helpdesk.change_ticket") or (
                is_reportingmanager(request)
            )
        if not is_manager:
            self.fields.pop("deadline", None)
            if self.instance and self.instance.pk:
                self.fields.pop("priority", None)
        instance = kwargs.get("instance")
        if instance:
            employee = instance.employee_id
        else:
            employee = request.user.employee_get
        # initialising employee queryset according to the user
        self.fields["employee_id"].queryset = (
            filtersubordinatesemployeemodel(
                request,
                Employee.objects.filter(is_active=True),
                perm="helpdesk.add_ticket",
            )
        ).distinct() | (
            Employee.objects.filter(employee_user_id=request.user)
        ).distinct()
        self.fields["employee_id"].initial = employee
        # appending dynamic create option according to user
        if is_reportingmanager(request) or request.user.has_perm(
            "helpdesk.add_tickettype"
        ):
            self.fields["ticket_type"].choices = list(
                self.fields["ticket_type"].choices
            )
            # self.fields["ticket_type"].choices.append(
            #     ("create_new_ticket_type", "Create new ticket type")
            # )
        if is_reportingmanager(request) or request.user.has_perm("base.add_tags"):
            self.fields["tags"].choices = list(self.fields["tags"].choices)
            self.fields["tags"].choices.append(("create_new_tag", "Create new tag"))

    def clean(self, *args, **kwargs):
        cleaned_data = super().clean(*args, **kwargs)
        deadline = cleaned_data.get("deadline")
        today = datetime.today().date()
        request = getattr(horilla_middlewares._thread_locals, "request", None)
        user = getattr(request, "user", None)

        if deadline and deadline < today:
            if self.instance and self.instance.pk:
                if not (
                    user.has_perm("helpdesk.change_ticket")
                    or user.has_perm(
                        "helpdesk.add_ticket"
                        or self.instance.employee_id == user.employee_get
                    )
                ):
                    raise forms.ValidationError(
                        _("Deadline should be greater than today")
                    )
            else:
                raise forms.ValidationError(_("Deadline should be greater than today"))

        return cleaned_data


class TicketTagForm(ModelForm):
    class Meta:
        model = Ticket
        fields = [
            "tags",
        ]
        widgets = {
            "tags": forms.SelectMultiple(
                attrs={
                    "class": "oh-select oh-select-2 select2-hidden-accessible",
                    "onchange": "updateTag()",
                }
            ),
        }

    def __init__(self, *args, **kwargs):
        """
        Initializes the Ticket tag form instance.
        If an instance is provided, sets the initial value for the form's .
        """
        super().__init__(*args, **kwargs)
        request = getattr(horilla_middlewares._thread_locals, "request", None)
        if is_reportingmanager(request) or request.user.has_perm("base.add_tags"):
            self.fields["tags"].choices = list(self.fields["tags"].choices)
            self.fields["tags"].choices.append(("create_new_tag", "Create new tag"))


class TicketRaisedOnForm(RaisedOnMixin, ModelForm):
    class Meta:
        model = Ticket
        fields = ["assigning_type", "raised_on"]
        widgets = {
            "raised_on": forms.Select(
                attrs={"class": "oh-select oh-select-2", "required": "true"},
            ),
        }


class TicketAssigneesForm(ModelForm):
    class Meta:
        model = Ticket
        fields = [
            "assigned_to",
        ]


class FAQCategoryForm(ModelForm):
    cols = {"title": 12, "description": 12}

    class Meta:
        model = FAQCategory
        fields = "__all__"
        exclude = ["is_active"]


class CommentForm(forms.ModelForm):
    class Meta:
        model = Comment
        fields = [
            "comment",
        ]
        exclude = ["is_active"]
        widgets = {"employee_id": forms.HiddenInput()}


class AttachmentForm(forms.ModelForm):
    file = forms.FileField(
        widget=forms.TextInput(
            attrs={
                "name": "file",
                "type": "File",
                "class": "form-control",
                "multiple": "True",
            }
        ),
        label="",
    )

    class Meta:
        model = Attachment
        fields = ["file", "comment", "ticket"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        reload_queryset(self.fields)
        exclude = ["is_active"]


class DepartmentManagerCreateForm(ModelForm):

    cols = {"department": 12, "manager": 12}

    class Meta:
        model = DepartmentManager
        fields = ["department", "manager"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Plain jQuery instead of htmx: select2 fires a native change on every
        # pick, and the options are replaced and select2 refreshed explicitly.
        self.fields["department"].widget.attrs["onchange"] = (
            "var m=$('#id_manager');"
            "$.ajax({url:'%s',data:{dep_id:this.value},"
            "headers:{'HX-Request':'true'},"
            "success:function(h){m.html(h).val('').trigger('change');}});"
            % reverse("get-department-employee")
        )
        if self.instance.pk:
            if "instance" in kwargs:
                # Follow the department being submitted so a changed
                # department's employees pass validation.
                department = self.instance.department
                dep_id = self.data.get("department") if self.is_bound else None
                if dep_id:
                    department = (
                        Department.objects.filter(pk=dep_id).first() or department
                    )
                # Get the employees related to this department
                employees = department.employeeworkinformation_set.values_list(
                    "employee_id", flat=True
                )
                # Set the manager field queryset to be those employees
                self.fields["manager"].queryset = Employee.objects.filter(
                    id__in=employees
                )
        elif self.is_bound and self.data.get("department"):
            self.fields["manager"].queryset = Employee.objects.filter(
                employee_work_info__department_id=self.data.get("department")
            )

    def clean(self):
        cleaned_data = super().clean()
        if not self.instance.pk:
            # A removed manager keeps the row: adding the person again switches it on.
            removed = DepartmentManager.objects.filter(
                department=cleaned_data.get("department"),
                manager=cleaned_data.get("manager"),
                is_active=False,
            ).first()
            if removed:
                self.instance = removed
                self.instance.is_active = True
        return cleaned_data
