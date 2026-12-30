"""
Forms for the recruitment app.
"""

import logging
import uuid
from ast import Dict
from datetime import date, datetime
from typing import Any

from django import forms
from django.apps import apps
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.template.loader import render_to_string
from django.utils.translation import gettext_lazy as _

from base.forms import Form
from base.forms import ModelForm as BaseModelForm
from base.methods import export_field_label, reload_queryset
from base.widgets import CustomTextInputWidget, RichTextEditor
from employee.filters import EmployeeFilter
from employee.models import Employee
from horilla import horilla_middlewares
from horilla.horilla_middlewares import _thread_locals
from horilla.secret_fields import KeepSavedSecretsMixin
from horilla.upload_limits import check_size
from horilla.write_rules import WriteRuleFormMixin
from horilla_widgets.widgets.horilla_multi_select_field import HorillaMultiSelectField
from horilla_widgets.widgets.select_widgets import HorillaMultiSelectWidget
from recruitment import widgets
from recruitment.models import (
    Candidate,
    CandidateDocument,
    CandidateDocumentRequest,
    InterviewSchedule,
    JobPosition,
    LinkedInAccount,
    Recruitment,
    RecruitmentSurvey,
    RejectedCandidate,
    RejectReason,
    Resume,
    Skill,
    SkillZone,
    SkillZoneCandidate,
    Stage,
    StageFiles,
    StageNote,
    SurveyTemplate,
)

logger = logging.getLogger(__name__)


class ModelForm(WriteRuleFormMixin, forms.ModelForm):
    """
    Override of Django ModelForm to add initial styling and defaults.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        reload_queryset(self.fields)

        request = getattr(horilla_middlewares._thread_locals, "request", None)

        today = date.today()
        now = datetime.now()

        default_input_class = "oh-input w-100"
        select_class = "oh-select oh-select-2 select2-hidden-accessible"
        checkbox_class = "oh-switch__checkbox"

        for field_name, field in self.fields.items():
            widget = field.widget
            label = _(field.label) if field.label else ""

            # Date field
            if isinstance(widget, forms.DateInput):
                field.initial = today
                widget.input_type = "date"
                widget.format = "%Y-%m-%d"
                field.input_formats = ["%Y-%m-%d"]

                existing_class = widget.attrs.get("class", default_input_class)
                widget.attrs.update(
                    {
                        "class": f"{existing_class} form-control",
                        "placeholder": label,
                    }
                )

            # Time field
            elif isinstance(widget, forms.TimeInput):
                field.initial = now.strftime("%H:%M")
                widget.input_type = "time"
                widget.format = "%H:%M"
                field.input_formats = ["%H:%M"]

                existing_class = widget.attrs.get("class", default_input_class)
                widget.attrs.update(
                    {
                        "class": f"{existing_class} form-control",
                        "placeholder": label,
                    }
                )

            # Number, Email, Text, File, URL fields
            elif isinstance(
                widget,
                (
                    forms.NumberInput,
                    forms.EmailInput,
                    forms.TextInput,
                    forms.FileInput,
                    forms.URLInput,
                ),
            ):
                existing_class = widget.attrs.get("class", default_input_class)
                widget.attrs.update(
                    {
                        "class": f"{existing_class} form-control",
                        "placeholder": _(field.label.title()) if field.label else "",
                    }
                )
                if isinstance(widget, forms.NumberInput):
                    widget.attrs.setdefault("min", 0)

            # Select fields
            elif isinstance(widget, forms.Select):
                if not isinstance(field, forms.ModelMultipleChoiceField):
                    field.empty_label = _("---Choose {label}---").format(label=label)
                existing_class = widget.attrs.get("class", select_class)
                widget.attrs.update({"class": existing_class})

            # Textarea
            elif isinstance(widget, forms.Textarea):
                existing_class = widget.attrs.get("class", default_input_class)
                widget.attrs.update(
                    {
                        "class": f"{existing_class} form-control",
                        "placeholder": label,
                        "rows": 2,
                        "cols": 40,
                    }
                )

            # Checkbox types
            elif isinstance(
                widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple)
            ):
                existing_class = widget.attrs.get("class", checkbox_class)
                widget.attrs.update({"class": existing_class})

        # Set employee_id and company_id once
        if request:
            employee = getattr(request.user, "employee_get", None)
            if employee:
                if "employee_id" in self.fields:
                    self.fields["employee_id"].initial = employee

                if "company_id" in self.fields:
                    company_field = self.fields["company_id"]
                    company = getattr(employee, "get_company", None)
                    if company:
                        queryset = company_field.queryset
                        company_field.initial = (
                            company if company in queryset else queryset.first()
                        )


class RegistrationForm(forms.ModelForm):
    """
    Overriding django default model form to apply some styles
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        reload_queryset(self.fields)
        for field_name, field in self.fields.items():
            widget = field.widget
            if isinstance(widget, (forms.Select,)):
                label = ""
                if field.label is not None:
                    label = _(field.label)
                field.empty_label = _("---Choose {label}---").format(label=label)
                self.fields[field_name].widget.attrs.update(
                    {"id": uuid.uuid4, "class": "oh-select-2 oh-select--sm w-100"}
                )
            elif isinstance(widget, (forms.TextInput)):
                field.widget.attrs.update(
                    {
                        "class": "oh-input w-100",
                    }
                )
            elif isinstance(
                widget,
                (
                    forms.CheckboxInput,
                    forms.CheckboxSelectMultiple,
                ),
            ):
                field.widget.attrs.update({"class": "oh-switch__checkbox "})


class DropDownForm(forms.ModelForm):
    """
    Overriding django default model form to apply some styles
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        reload_queryset(self.fields)
        for field_name, field in self.fields.items():
            widget = field.widget
            if isinstance(
                widget,
                (
                    forms.NumberInput,
                    forms.EmailInput,
                    forms.TextInput,
                    forms.FileInput,
                    forms.URLInput,
                ),
            ):
                if field.label is not None:
                    label = _(field.label)
                    field.widget.attrs.update(
                        {
                            "class": "oh-input oh-input--small oh-table__add-new-row d-block w-100",
                            "placeholder": label,
                        }
                    )
                if isinstance(widget, forms.NumberInput):
                    widget.attrs.setdefault("min", 0)
            elif isinstance(widget, (forms.Select,)):
                self.fields[field_name].widget.attrs.update(
                    {
                        "class": "oh-select-2 oh-select--xs-forced ",
                        "id": uuid.uuid4(),
                    }
                )
            elif isinstance(widget, (forms.Textarea)):
                if field.label is not None:
                    label = _(field.label)
                    field.widget.attrs.update(
                        {
                            "class": "oh-input oh-input--small oh-input--textarea",
                            "placeholder": label,
                            "rows": 1,
                            "cols": 40,
                        }
                    )
            elif isinstance(
                widget,
                (
                    forms.CheckboxInput,
                    forms.CheckboxSelectMultiple,
                ),
            ):
                field.widget.attrs.update({"class": "oh-switch__checkbox "})


class RecruitmentCreationForm(BaseModelForm):
    """
    Form for Recruitment model
    """

    cols = {
        "is_published": 4,
        "optional_profile_image": 4,
        "optional_resume": 4,
    }

    class Meta:
        """
        Meta class to add the additional info
        """

        model = Recruitment
        fields = "__all__"
        exclude = ["is_active", "linkedin_post_id"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": RichTextEditor(),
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
        reload_queryset(self.fields)
        self.fields["open_positions"].required = True
        if not self.instance.pk:
            self.fields["vacancy"].initial = 1
            self.fields["recruitment_managers"] = HorillaMultiSelectField(
                queryset=Employee.objects.filter(is_active=True),
                widget=HorillaMultiSelectWidget(
                    filter_route_name="employee-widget-filter",
                    filter_class=EmployeeFilter,
                    filter_instance_context_name="f",
                    filter_template_path="employee_filters.html",
                    required=True,
                ),
                label=f"{self._meta.model()._meta.get_field('recruitment_managers').verbose_name}",
            )

        skill_choices = [("", _("---Choose Skills---"))] + list(
            self.fields["skills"].queryset.values_list("id", "title")
        )
        self.fields["skills"].choices = skill_choices
        self.fields["skills"].choices += [("create", _("Create new skill "))]
        self.fields["linkedin_account_id"].queryset = LinkedInAccount.objects.filter(
            is_active=True
        )
        self.fields["publish_in_linkedin"].widget.attrs.update(
            {"onchange": "toggleLinkedIn()"}
        )
        # Off when a new recruitment form opens (the model default is on):
        # posting to LinkedIn is something to choose, not something that
        # happens unless it is unticked. An existing recruitment keeps its own
        # value, and so does a copy made from one (the copy's initial data
        # wins over the field's initial).
        if not self.instance.pk:
            self.fields["publish_in_linkedin"].initial = False

    # def create_option(self, *args,**kwargs):
    #     option = super().create_option(*args,**kwargs)

    def check_vacancy_against_headcount(self):
        """
        A recruitment cannot open more vacancies than its job position has room for: the position's
        headcount less the people already in it and the vacancies already open. A position with no
        headcount set has no limit, and neither does a recruitment that includes one.
        """
        lines = getattr(self, "vacancy_line_list", None)
        if lines is not None:
            # One line per job position: each is held to what is free in its own position.
            for position, number in lines.items():
                if not position.headcount or number is None:
                    continue
                available = position.available_vacancies(
                    exclude_recruitment=self.instance
                )
                if number > available:
                    self.add_error(
                        "vacancy_lines",
                        _(
                            "Vacancy (%(vacancy)s) For %(position)s Is More Than The %(available)s Still Free. "
                            "Headcount Less The People Already In It And The Vacancies Already Open."
                        )
                        % {
                            "vacancy": number,
                            "position": position.job_position,
                            "available": available,
                        },
                    )
            return
        if getattr(self, "wizard_vacancy", False):
            return  # the details step alone: the vacancies come on their own step
        positions = list(self.cleaned_data.get("open_positions") or [])
        vacancy = self.cleaned_data.get("vacancy")
        if not positions or vacancy is None:
            return
        if self.instance.pk and not {"vacancy", "open_positions"} & set(
            self.changed_data
        ):
            return  # an old recruitment that no longer fits is not blocked from saving other changes
        if any(not position.headcount for position in positions):
            return
        available = sum(
            position.available_vacancies(exclude_recruitment=self.instance)
            for position in positions
        )
        if vacancy > available:
            self.add_error(
                "vacancy",
                _(
                    "Vacancy (%(vacancy)s) Is More Than The %(available)s Still Free For %(positions)s. "
                    "Headcount Less The People Already In It And The Vacancies Already Open."
                )
                % {
                    "vacancy": vacancy,
                    "available": available,
                    "positions": ", ".join(
                        position.job_position for position in positions
                    ),
                },
            )

    def clean(self):
        self.check_vacancy_against_headcount()
        if isinstance(self.fields["recruitment_managers"], HorillaMultiSelectField):
            ids = self.data.getlist("recruitment_managers")
            if ids:
                self.errors.pop("recruitment_managers", None)
        if (
            self.cleaned_data.get("publish_in_linkedin")
            and not self.cleaned_data["linkedin_account_id"]
        ):
            raise forms.ValidationError(
                {
                    "linkedin_account_id": _(
                        "LinkedIn account is required for publishing."
                    )
                }
            )
        super().clean()


class StageCreationForm(BaseModelForm):
    """
    Form for Stage model
    """

    # The additional fields of the record are filled in here.
    dynamic_fields = True

    class Meta:
        """
        Meta class to add the additional info
        """

        model = Stage
        fields = ["recruitment_id", "stage", "stage_managers", "stage_type"]
        labels = {
            "stage": _("Title"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        reload_queryset(self.fields)
        if not self.instance.pk:
            self.fields["stage_managers"] = HorillaMultiSelectField(
                queryset=Employee.objects.filter(is_active=True),
                widget=HorillaMultiSelectWidget(
                    filter_route_name="employee-widget-filter",
                    filter_class=EmployeeFilter,
                    filter_instance_context_name="f",
                    filter_template_path="employee_filters.html",
                    required=True,
                ),
                label=f"{self._meta.model()._meta.get_field('stage_managers').verbose_name}",
            )

    def clean(self):
        if isinstance(self.fields["stage_managers"], HorillaMultiSelectField):
            ids = self.data.getlist("stage_managers")
            if ids:
                self.errors.pop("stage_managers", None)
        if self.cleaned_data.get("recruitment_id") and self.cleaned_data.get("stage"):
            # Another stage of the same recruitment with this name -- not the
            # stage being edited, or editing a stage (e.g. its managers or type)
            # without renaming it reported itself as a duplicate.
            duplicates = Stage.objects.filter(
                recruitment_id=self.cleaned_data.get("recruitment_id"),
                stage=self.cleaned_data.get("stage"),
            )
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise forms.ValidationError(
                    {"stage": _("This stage already exists for the recruitment.")}
                )
        super().clean()


class CandidateCreationForm(BaseModelForm):
    """
    Form for Candidate model
    """

    # The additional fields of the record are filled in here.
    dynamic_fields = True

    load = forms.CharField(widget=widgets.RecruitmentAjaxWidget, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["source"].initial = "software"
        self.fields["profile"].widget.attrs["accept"] = ".jpg, .jpeg, .png"
        self.fields["profile"].required = False
        self.fields["resume"].widget.attrs["accept"] = ".pdf"
        self.fields["resume"].required = False
        if self.instance.recruitment_id is not None:
            if self.instance is not None:
                self.fields["job_position_id"] = forms.ModelChoiceField(
                    queryset=self.instance.recruitment_id.open_positions.all(),
                    label=_("Job Position"),
                )
        self.fields["recruitment_id"].widget.attrs = {"data-widget": "ajax-widget"}
        self.fields["job_position_id"].widget.attrs = {"data-widget": "ajax-widget"}

    class Meta:
        """
        Meta class to add the additional info
        """

        model = Candidate
        fields = [
            "profile",
            "name",
            "portfolio",
            "email",
            "mobile",
            "recruitment_id",
            "job_position_id",
            "dob",
            "gender",
            "address",
            "source",
            "country",
            "state",
            "zip",
            "resume",
            "referral",
            "canceled",
            "is_active",
        ]

        widgets = {
            "scheduled_date": forms.DateInput(attrs={"type": "date"}),
            "dob": forms.DateInput(attrs={"type": "date"}),
        }

    def save(self, commit: bool = ...):
        candidate = self.instance
        recruitment = candidate.recruitment_id
        stage = candidate.stage_id
        candidate.hired = False
        candidate.start_onboard = False
        if stage is not None:
            if stage.stage_type == "shortlisted" and candidate.canceled is False:
                candidate.hired = True
                candidate.start_onboard = True
        candidate.recruitment_id = recruitment
        candidate.stage_id = stage
        job_id = self.data.get("job_position_id")
        if job_id:
            job_position = JobPosition.objects.get(id=job_id)
            self.instance.job_position_id = job_position
        return super().save(commit)

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string(
            "candidate/candidate_create_form_as_p.html", context
        )
        return table_html

    def clean(self):
        errors = {}
        profile = self.cleaned_data["profile"]
        resume = self.cleaned_data["resume"]
        recruitment: Recruitment = self.cleaned_data["recruitment_id"]
        if not resume and not recruitment.optional_resume:
            errors["resume"] = _("This field is required")
        if not profile and not recruitment.optional_profile_image:
            errors["profile"] = _("This field is required")
        if self.instance.name is not None:
            self.errors.pop("job_position_id", None)
            if (
                self.instance.job_position_id is None
                or self.data.get("job_position_id") == ""
            ):
                errors["job_position_id"] = _("This field is required")
            if (
                self.instance.job_position_id
                not in self.instance.recruitment_id.open_positions.all()
            ):
                errors["job_position_id"] = _("Choose valid choice")
        if errors:
            raise ValidationError(errors)
        return super().clean()


class ApplicationForm(RegistrationForm):
    """
    Form for create Candidate
    """

    load = forms.CharField(widget=widgets.RecruitmentAjaxWidget, required=False)
    active_recruitment = Recruitment.default.filter(
        is_active=True, closed=False, is_published=True
    )
    recruitment_id = forms.ModelChoiceField(queryset=active_recruitment)

    class Meta:
        """
        Meta class to add the additional info
        """

        model = Candidate
        # An allow-list: this form is posted by anonymous visitors, so fields
        # that tie the candidate to an employee or mark it converted must not
        # be bindable from the request.
        fields = (
            "name",
            "profile",
            "portfolio",
            "recruitment_id",
            "job_position_id",
            "email",
            "mobile",
            "resume",
            "address",
            "country",
            "dob",
            "state",
            "city",
            "zip",
            "gender",
            "referral_source",
            "referral_source_other",
        )
        widgets = {
            "recruitment_id": forms.TextInput(
                attrs={
                    "required": "required",
                }
            ),
            "dob": forms.DateInput(
                attrs={
                    "type": "date",
                }
            ),
        }

    def __init__(self, *args, shortlisted=False, **kwargs):
        super().__init__(*args, **kwargs)
        request = getattr(_thread_locals, "request", None)
        self.fields["profile"].widget.attrs["accept"] = ".jpg, .jpeg, .png"
        self.fields["profile"].required = False
        self.fields["resume"].widget.attrs["accept"] = ".pdf"
        self.fields["resume"].required = False

        self.fields["recruitment_id"].queryset = self.active_recruitment
        self.fields["recruitment_id"].widget.attrs = {"data-widget": "ajax-widget"}
        self.fields["job_position_id"].widget.attrs = {"data-widget": "ajax-widget"}
        self.fields["mobile"].required = True
        self.fields["referral_source"].required = not shortlisted
        if shortlisted:
            self.fields["gender"].required = False
        else:
            self.fields["referral_source"].choices = [
                choice
                for choice in self.fields["referral_source"].choices
                if choice[0] != "resume_shortlisting"
            ]
        if request and request.user.has_perm("recruitment.add_candidate"):
            self.fields["profile"].required = False

    def clean(self, *args, **kwargs):
        name = self.cleaned_data.get("name")
        request = getattr(_thread_locals, "request", None)

        errors = {}
        profile = self.cleaned_data.get("profile")
        resume = self.cleaned_data.get("resume")
        recruitment: Recruitment = self.cleaned_data.get("recruitment_id")
        referral_source = self.cleaned_data.get("referral_source")
        referral_source_other = self.cleaned_data.get("referral_source_other")

        if recruitment:
            if not resume and not recruitment.optional_resume:
                errors["resume"] = _("This field is required")
            if not profile and not recruitment.optional_profile_image:
                errors["profile"] = _("This field is required")

        if referral_source == "other" and not referral_source_other:
            errors["referral_source_other"] = _("This field is required")

        if errors:
            raise ValidationError(errors)

        if (
            not profile
            and request
            and request.user.has_perm("recruitment.add_candidate")
        ):
            profile_pic_url = f"https://ui-avatars.com/api/?name={name}"
            self.cleaned_data["profile"] = profile_pic_url

        super().clean()
        return self.cleaned_data


class RecruitmentDropDownForm(DropDownForm):
    """
    Form for Recruitment model
    """

    class Meta:
        """
        Meta class to add the additional info
        """

        fields = "__all__"
        model = Recruitment
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "description": RichTextEditor(),
        }
        labels = {"description": _("Description"), "vacancy": _("Vacancy")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["job_position_id"].widget.attrs.update({"id": uuid.uuid4})
        self.fields["recruitment_managers"].widget.attrs.update({"id": uuid.uuid4})
        field = self.fields["is_active"]
        field.widget = field.hidden_widget()


class AddCandidateForm(ModelForm):
    """
    Form for Candidate model
    """

    # The additional fields of the record are filled in here.
    dynamic_fields = True

    verbose_name = "Add Candidate"

    class Meta:
        """
        Meta class to add the additional info
        """

        model = Candidate
        fields = [
            "profile",
            "resume",
            "name",
            "email",
            "mobile",
            "gender",
            "stage_id",
            "job_position_id",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        initial = kwargs["initial"].get("stage_id")
        rec_id = kwargs["initial"].get("rec_id")
        recruitment = None
        if initial:
            recruitment = Stage.objects.get(id=initial).recruitment_id
        elif rec_id:
            recruitment = Recruitment.objects.filter(id=rec_id).first()
        if recruitment:
            self.instance.recruitment_id = recruitment
            self.fields["stage_id"].queryset = self.fields["stage_id"].queryset.filter(
                recruitment_id=recruitment
            )
            self.fields["job_position_id"].queryset = recruitment.open_positions
            if recruitment.optional_profile_image:
                self.fields["profile"].required = False
            if recruitment.optional_resume:
                self.fields["resume"].required = False
        self.fields["profile"].widget.attrs["accept"] = ".jpg, .jpeg, .png"
        self.fields["resume"].widget.attrs["accept"] = ".pdf"
        self.fields["gender"].empty_label = None
        self.fields["job_position_id"].empty_label = None
        if initial:
            self.fields["stage_id"].empty_label = None

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("common_form.html", context)
        return table_html


class StageDropDownForm(DropDownForm):
    """
    Form for Stage model
    """

    class Meta:
        """
        Meta class to add the additional info
        """

        model = Stage
        fields = "__all__"
        exclude = ["sequence", "is_active"]
        labels = {
            "stage": _("Stage"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        stage = Stage.objects.last()
        if stage is not None and stage.sequence is not None:
            self.instance.sequence = stage.sequence + 1
        else:
            self.instance.sequence = 1


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        kwargs.setdefault("validators", [check_size])
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean
        if isinstance(data, (list, tuple)):
            result = [single_file_clean(d, initial) for d in data]
        else:
            result = [
                single_file_clean(data, initial),
            ]
        return result[0] if result else []


class StageNoteForm(ModelForm):
    """
    Form for StageNote model
    """

    class Meta:
        """
        Meta class to add the additional info
        """

        model = StageNote
        # exclude = (
        #     "updated_by",
        #     "stage_id",
        # )
        fields = ["description"]
        exclude = ["is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # field = self.fields["candidate_id"]
        # field.widget = field.hidden_widget()
        self.fields["stage_files"] = MultipleFileField(label="files")
        self.fields["stage_files"].required = False

    def save(self, commit: bool = ...) -> Any:
        attachment = []
        multiple_attachment_ids = []
        attachments = None
        if self.files.getlist("stage_files"):
            attachments = self.files.getlist("stage_files")
            self.instance.attachement = attachments[0]
            multiple_attachment_ids = []

            for attachment in attachments:
                file_instance = StageFiles()
                file_instance.files = attachment
                file_instance.save()
                multiple_attachment_ids.append(file_instance.pk)
        instance = super().save(commit)
        if commit:
            instance.stage_files.add(*multiple_attachment_ids)
        return instance, multiple_attachment_ids


class StageNoteUpdateForm(ModelForm):
    class Meta:
        """
        Meta class to add the additional info
        """

        model = StageNote
        exclude = ["updated_by", "stage_id", "stage_files", "is_active"]
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["candidate_id"]
        field.widget = field.hidden_widget()


class QuestionForm(ModelForm):
    """
    QuestionForm
    """

    cols = {"options": 12, "question": 12}

    verbose_name = "Survey Questions"

    options = forms.CharField(
        widget=forms.TextInput, label=_("Options"), required=False
    )

    class Meta:
        """
        Class Meta for additional options
        """

        model = RecruitmentSurvey
        fields = "__all__"
        exclude = [
            "template_id",
            "job_position_ids",
            "is_active",
            "options",
            "sequence",
        ]
        labels = {
            "question": _("Question"),
            "type": _("Type"),
            "options": _("Options"),
            "is_mandatory": _("Required"),
        }

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string(
            "survey/question_template_organized_form.html", context
        )
        return table_html

    def clean(self):
        cleaned_data = super().clean()
        question_type = self.cleaned_data.get("type")
        options = self.cleaned_data.get("options")
        if question_type in ["options", "multiple"] and (
            options is None or options == ""
        ):
            raise ValidationError({"options": "Options field is required"})
        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        if instance.type in ["options", "multiple"]:
            additional_options = []
            for key, value in self.cleaned_data.items():
                if key.startswith("options") and value:
                    additional_options.append(value)

            instance.options = ", ".join(additional_options)
            if commit:
                instance.save()
                self.save_m2m()
        else:
            instance.options = ""
        return instance

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        instance = kwargs.get("instance", None)
        self.option_count = 1

        def create_options_field(option_key, initial=None):
            self.fields[option_key] = forms.CharField(
                widget=forms.TextInput(
                    attrs={
                        "name": option_key,
                        "id": f"id_{option_key}",
                        "class": "oh-input w-100",
                    }
                ),
                label=_("Options"),
                required=False,
                initial=initial,
            )

        def create_options_field_more(option_key, initial=None):
            self.fields[option_key] = forms.CharField(
                widget=CustomTextInputWidget(
                    delete_url="add-remove-options-field",
                    attrs={
                        "name": option_key,
                        "id": f"{option_key}",
                        "class": "oh-input w-100",
                    },
                ),
                required=False,
                initial=initial,
            )

        if instance:
            split_options = instance.options.split(",")
            for i, option in enumerate(split_options):
                if i == 0:
                    create_options_field("options", option)
                else:
                    self.option_count += 1
                    create_options_field_more(f"options{i}", option)

        for key, value in self.data.items():
            if key.startswith("options"):
                self.option_count += 1
                create_options_field(key, initial=value)

        pinned_order = [
            "question",
            "type",
            "is_mandatory",
        ]
        fields_order = pinned_order + [
            field for field in self.fields.keys() if field not in pinned_order
        ]
        self.fields = {field: self.fields[field] for field in fields_order}


class SurveyForm(forms.Form):
    """
    SurveyTemplateForm
    """

    def __init__(self, recruitment, *args, **kwargs) -> None:
        super().__init__(recruitment, *args, **kwargs)
        all_questions = RecruitmentSurvey.objects.filter(
            template_id__in=recruitment.survey_templates.all()
        )
        context = {"form": self, "questions": all_questions.distinct()}
        form = render_to_string("survey_form.html", context)
        self.form = form
        return
        # for question in questions:
        # self


class SurveyPreviewForm(forms.Form):
    """
    SurveyTemplateForm
    """

    def __init__(self, template, request=None, *args, **kwargs) -> None:
        super().__init__(template, *args, **kwargs)
        all_questions = RecruitmentSurvey.objects.filter(template_id__in=[template])
        context = {"form": self, "questions": all_questions.distinct()}
        form = render_to_string("survey_preview_form.html", context, request=request)
        self.form = form
        return
        # for question in questions:
        # self


class TemplateForm(BaseModelForm):
    """
    TemplateForm
    """

    cols = {"title": 12, "description": 12, "company_id": 12, "questions": 12}

    verbose_name = "Template"
    field_order = ["title", "questions", "description", "company_id"]

    questions = forms.ModelMultipleChoiceField(
        queryset=RecruitmentSurvey.objects.all(),
        required=False,
        label=_("Questions"),
    )

    class Meta:
        model = SurveyTemplate
        fields = "__all__"
        exclude = ["is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["questions"].initial = self.instance.questions.all()

    def save(self, commit=True):
        instance = super().save(commit=commit)
        if commit:
            instance.questions.set(self.cleaned_data["questions"])
        return instance

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("common_form.html", context)
        return table_html


class AddQuestionForm(Form):
    """
    AddQuestionForm
    """

    verbose_name = "Add Question"
    question_ids = forms.ModelMultipleChoiceField(
        queryset=RecruitmentSurvey.objects.all(), label="Questions"
    )
    template_ids = forms.ModelMultipleChoiceField(
        queryset=SurveyTemplate.objects.all(), label="Templates"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        reload_queryset(self.fields)

    def save(self):
        """
        Manual save/adding of questions to the templates
        """
        for question in self.cleaned_data["question_ids"]:
            question.template_id.add(*self.cleaned_data["template_ids"])

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("common_form.html", context)
        return table_html


exclude_fields = [
    "id",
    "profile",
    "portfolio",
    "resume",
    "sequence",
    "schedule_date",
    "created_at",
    "created_by",
    "modified_by",
    "is_active",
    "last_updated",
    "horilla_history",
    "portal_password",
]


class CandidateExportForm(forms.Form):
    model_fields = Candidate._meta.get_fields()
    field_choices = [
        (field.name, export_field_label(field.verbose_name.capitalize()))
        for field in model_fields
        if hasattr(field, "verbose_name") and field.name not in exclude_fields
    ]
    field_choices = field_choices + [
        ("rejected_candidate__description", "Rejected Description"),
    ]
    selected_fields = forms.MultipleChoiceField(
        choices=field_choices,
        widget=forms.CheckboxSelectMultiple,
        initial=[
            "name",
            "recruitment_id",
            "job_position_id",
            "stage_id",
            "email",
            "mobile",
            "hired",
            "joining_date",
        ],
    )


class SkillZoneCreateForm(BaseModelForm):

    cols = {"title": 12, "description": 12, "company_id": 12}

    class Meta:
        """
        Class Meta for additional options
        """

        model = SkillZone
        fields = "__all__"
        exclude = ["is_active"]


class TalentPoolRecruitForm(Form):
    """
    Form to add a talent pool candidate to a recruitment.
    """

    verbose_name = _("Add to Recruitment")
    copied_fields = (
        "name",
        "email",
        "mobile",
        "profile",
        "resume",
        "portfolio",
        "gender",
        "dob",
        "address",
        "country",
        "state",
        "city",
        "zip",
        "referral",
        "referral_source",
        "referral_source_other",
    )
    position = forms.ChoiceField(label=_("Recruitment / Job Position"))

    def __init__(self, *args, candidate, recruitments, **kwargs):
        """
        Offer the open positions of the given recruitments.

        Parameters:
            candidate: the candidate to copy.
            recruitments: the recruitments to offer.

        Returns:
            None
        """
        super().__init__(*args, **kwargs)
        self.candidate = candidate
        self.positions = {}
        choices = [("", _("---Choose Job Position---"))]
        for recruitment in recruitments.prefetch_related("open_positions"):
            group = []
            for position in recruitment.open_positions.all():
                key = f"{recruitment.pk}:{position.pk}"
                self.positions[key] = (recruitment, position)
                group.append((key, str(position)))
            if group:
                choices.append((str(recruitment), group))
        self.fields["position"].choices = choices

    def clean(self):
        """
        Reject a candidate whose email is already in the chosen recruitment.

        Parameters:
            None

        Returns:
            dict: the cleaned data.
        """
        cleaned_data = super().clean()
        selected = self.positions.get(cleaned_data.get("position"))
        if selected:
            exists = Candidate.objects.entire().filter(
                recruitment_id=selected[0], email__iexact=self.candidate.email
            )
            if exists.exists():
                self.add_error(
                    "position",
                    _("A candidate with this email is already in this recruitment."),
                )
        return cleaned_data

    def save(self):
        """
        Create the candidate in the Applied stage of the chosen recruitment.

        Parameters:
            None

        Returns:
            Candidate: the new candidate.
        """
        recruitment, position = self.positions[self.cleaned_data["position"]]
        values = {field: getattr(self.candidate, field) for field in self.copied_fields}
        return Candidate.objects.create(
            **values,
            recruitment_id=recruitment,
            job_position_id=position,
            stage_id=recruitment.get_or_create_applied_stage(),
            source="software",
        )


class SkillZoneCandidateForm(ModelForm):

    cols = {"skill_zone_id": 12, "candidate_id": 12, "reason": 12}
    verbose_name = "Talent Pool Candidate"
    candidate_id = forms.ModelMultipleChoiceField(
        queryset=Candidate.objects.all(),
        widget=forms.SelectMultiple,
        label=_("Candidate"),
    )

    class Meta:
        """
        Class Meta for additional options
        """

        model = SkillZoneCandidate
        fields = ["skill_zone_id", "reason"]

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("common_form.html", context)
        return table_html

    def clean_candidate_id(self):
        candidate_field = self.cleaned_data["candidate_id"]

        if isinstance(candidate_field, Candidate):
            return candidate_field

        if hasattr(candidate_field, "__iter__"):
            for candidate in candidate_field:
                if not isinstance(candidate, Candidate):
                    raise forms.ValidationError(_("Invalid candidate selected."))
            return candidate_field

        return candidate_field

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["candidate_id"].empty_label = None

        self.fields = {
            "skill_zone_id": self.fields["skill_zone_id"],
            "candidate_id": self.fields["candidate_id"],
            "reason": self.fields["reason"],
        }

        if self.instance.pk:
            self.verbose_name = (
                self.instance.candidate_id.name
                + " / "
                + self.instance.skill_zone_id.title
            )
            self.fields["candidate_id"] = forms.ModelChoiceField(
                queryset=Candidate.objects.all(),
                widget=forms.Select(attrs={"class": "oh-select oh-select2 w-100"}),
                label=_("Candidate"),
                initial=self.instance.candidate_id_id,
                empty_label=None,
            )

    def save(self, commit: bool = True) -> SkillZoneCandidate:

        if not self.instance.pk:
            candidates = Candidate.objects.filter(
                id__in=list((self.data.getlist("candidate_id")))
            )
            skill_zone = self.cleaned_data["skill_zone_id"]
            reason = self.cleaned_data["reason"]
            for candidate in candidates:
                zone_cand = SkillZoneCandidate()
                zone_cand.skill_zone_id = skill_zone
                zone_cand.candidate_id = candidate
                zone_cand.reason = reason
                zone_cand.save()
        else:
            instance = super().save()

        return self.instance


class ToSkillZoneForm(ModelForm):

    verbose_name = "Add to Talent Pool"
    skill_zone_ids = forms.ModelMultipleChoiceField(
        queryset=SkillZone.objects.all(), label=_("Talent Pools")
    )

    cols = {"reason": 12, "skill_zone_ids": 12}

    class Meta:
        """
        Class Meta for additional options
        """

        model = SkillZoneCandidate
        fields = "__all__"
        exclude = [
            "skill_zone_id",
            "is_active",
            "candidate_id",
        ]
        error_messages = {
            NON_FIELD_ERRORS: {
                "unique_together": "This candidate alreay exist in this talent pool",
            }
        }

    def clean(self):
        cleaned_data = super().clean()
        candidate = cleaned_data.get("candidate_id")
        skill_zones = cleaned_data.get("skill_zone_ids")
        skill_zone_list = []
        for skill_zone in skill_zones:
            # Check for the unique together constraint manually
            if SkillZoneCandidate.objects.filter(
                candidate_id=candidate, skill_zone_id=skill_zone
            ).exists():
                # Raise a ValidationError with a custom error message
                skill_zone_list.append(skill_zone)
        if len(skill_zone_list) > 0:
            skill_zones_str = ", ".join(
                str(skill_zone) for skill_zone in skill_zone_list
            )
            raise ValidationError(f"{candidate} already exists in {skill_zones_str}.")

            # cleaned_data['skill_zone_id'] =skill_zone
        return cleaned_data

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("common_form.html", context)
        return table_html


class RejectReasonForm(ModelForm):
    """
    RejectReasonForm
    """

    cols = {"title": 12, "description": 12, "company_id": 12}

    verbose_name = _("Rejection Reason")

    class Meta:
        model = RejectReason
        fields = "__all__"
        exclude = ["is_active"]

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("common_form.html", context)
        return table_html


class RejectedCandidateForm(ModelForm):
    """
    RejectedCandidateForm
    """

    verbose_name = "Rejected Candidate"

    cols = {"reject_reason_id": 12, "description": 12}

    class Meta:
        model = RejectedCandidate
        fields = "__all__"
        exclude = ["is_active"]

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("common_form.html", context)
        return table_html

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reject_reason_id"].empty_label = None
        self.fields["candidate_id"].widget = self.fields["candidate_id"].hidden_widget()


class ScheduleInterviewForm(BaseModelForm):
    """
    ScheduleInterviewForm
    """

    cols = {
        "interview_date": 12,
        "interview_time": 12,
        "candidate_id": 12,
        "description": 12,
        "employee_id": 12,
    }

    verbose_name = "Schedule Interview"

    class Meta:
        model = InterviewSchedule
        fields = "__all__"
        exclude = ["is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["interview_date"].widget = forms.DateInput(
            attrs={"type": "date", "class": "oh-input w-100"}
        )
        if self.instance.pk:
            self.fields["interview_time"] = forms.CharField(
                required=False,
                widget=forms.TimeInput(
                    attrs={"type": "time", "class": "oh-input w-100"}
                ),
            )
        else:
            self.fields["interview_time"] = forms.TimeField(
                required=True,
                input_formats=["%H:%M", "%I:%M %p", "%H:%M:%S", "%I:%M:%S %p"],
                widget=forms.TimeInput(
                    attrs={"type": "time", "class": "oh-input w-100"}
                ),
            )
        candidate_attr = {
            "hx-include": "#InterviewCreateForm",
            "hx-target": "#id_employee_id_parent_div",
            "hx-get": "/recruitment/get-interview-managers/",
            "hx-swap": "innerHTML",
            "hx-select": "#id_employee_id_parent_div",
            "hx-trigger": "change, load delay:300ms",
        }

        if self.instance.pk:
            candidate_attr["hx-get"] += f"?pk={self.instance.pk}"

        self.fields["candidate_id"].widget.attrs.update(candidate_attr)

    def clean(self):

        instance = self.instance
        cleaned_data = super().clean() or {}
        interview_date = cleaned_data.get("interview_date")
        interview_time = cleaned_data.get("interview_time")
        raw_interview_time = (self.data.get("interview_time") or "").strip()
        managers = cleaned_data.get("employee_id") or []

        if instance.pk:
            parsed_time = None
            if raw_interview_time:
                for fmt in (
                    "%H:%M",
                    "%I:%M %p",
                    "%H:%M:%S",
                    "%I:%M:%S %p",
                    "%I:%M%p",
                    "%H:%M:%S.%f",
                ):
                    try:
                        parsed_time = datetime.strptime(raw_interview_time, fmt).time()
                        break
                    except ValueError:
                        continue
            cleaned_data["interview_time"] = parsed_time or instance.interview_time
            interview_time = cleaned_data.get("interview_time")

        if not instance.pk and interview_date and interview_date < date.today():
            self.add_error("interview_date", _("Interview date cannot be in the past."))

        if not instance.pk and interview_time:
            now = datetime.now().time()
            if (
                not instance.pk
                and interview_date == date.today()
                and interview_time < now
            ):
                self.add_error(
                    "interview_time", _("Interview time cannot be in the past.")
                )

        if managers and apps.is_installed("leave"):
            LeaveRequest = apps.get_model("leave", "LeaveRequest")

            leave_employees = LeaveRequest.objects.filter(
                employee_id__in=managers, status__in=["approved", "cancel_requested"]
            )
        else:
            leave_employees = []

        employees = [
            leave.employee_id.get_full_name()
            for leave in leave_employees
            if interview_date and interview_date in leave.requested_dates()
        ]

        if employees:
            self.add_error(
                "employee_id", _(f"{employees} have approved leave on this date")
            )

        return cleaned_data

    def as_p(self, *args, **kwargs):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("common_form.html", context)
        return table_html


class SkillsForm(ModelForm):
    cols = {
        "title": 12,
    }

    class Meta:
        model = Skill
        fields = ["title"]


class ResumeForm(ModelForm):
    class Meta:
        model = Resume
        fields = ["file", "recruitment_id"]
        widgets = {"recruitment_id": forms.HiddenInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["file"].widget.attrs.update(
            {
                "onchange": "submitForm($(this))",
            }
        )


class CandidateDocumentRequestForm(ModelForm):
    class Meta:
        model = CandidateDocumentRequest
        fields = "__all__"
        exclude = ["is_active"]

    def __init__(self, *args, candidates, **kwargs):
        """``candidates`` are the ones the user may request documents from."""
        super().__init__(*args, **kwargs)
        self.fields["candidate_id"].label = _("Candidates")
        self.fields["candidate_id"].queryset = candidates


class CandidateDocumentUpdateForm(ModelForm):
    """form to Update a Document"""

    verbose_name = "CandidateDocument"

    class Meta:
        model = CandidateDocument
        fields = "__all__"
        exclude = ["is_active", "document_request_id"]


class CandidateDocumentUploadForm(ModelForm):
    """What a candidate (or the recruiter on their behalf) may change when
    uploading a requested file: the file itself, nothing else."""

    verbose_name = "CandidateDocument"

    class Meta:
        model = CandidateDocument
        fields = ["document"]


class CandidateDocumentRejectForm(ModelForm):
    """form to add rejection reason while rejecting a Document"""

    class Meta:
        model = CandidateDocument
        fields = ["reject_reason"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reject_reason"].widget.attrs["required"] = True


class CandidateDocumentForm(ModelForm):
    """form to create a new Document"""

    verbose_name = "Document"

    class Meta:
        model = CandidateDocument
        fields = "__all__"
        exclude = ["document_request_id", "status", "reject_reason", "is_active"]
        widgets = {
            "employee_id": forms.HiddenInput(),
        }

    def as_p(self):
        """
        Render the form fields as HTML table rows with Bootstrap styling.
        """
        context = {"form": self}
        table_html = render_to_string("horilla_form.html", context)
        return table_html


class StageChangeForm(forms.ModelForm):
    """
    StageChangeForm
    """

    class Meta:
        """
        Meta class for additional options
        """

        model = Candidate
        fields = [
            "stage_id",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A candidate moves between the stages of their own recruitment.
        self.fields["stage_id"].queryset = Stage.objects.filter(
            recruitment_id=self.instance.recruitment_id_id
        )


class LinkedInAccountForm(KeepSavedSecretsMixin, BaseModelForm):
    """
    LinkedInAccount form
    """

    secret_fields = ("api_token",)

    class Meta:
        model = LinkedInAccount
        fields = [
            "username",
            "email",
            "api_token",
            "is_active",
            "company_id",
        ]
