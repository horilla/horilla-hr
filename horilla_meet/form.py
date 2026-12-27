from base.forms import ModelForm, forms
from horilla.horilla_middlewares import _thread_locals
from horilla.secret_fields import KeepSavedSecretsMixin
from horilla_meet.models import *
from recruitment.methods import visible_candidates


class GoogleCloudCredentialForm(KeepSavedSecretsMixin, ModelForm):
    secret_fields = ("client_secret",)

    class Meta:
        model = GoogleCloudCredential
        fields = "__all__"


class GoogleMeetingForm(ModelForm):
    attendees = forms.MultipleChoiceField(choices=[], widget=forms.SelectMultiple)

    class Meta:
        model = GoogleMeeting
        fields = ["title", "description", "start_time", "duration", "attendees"]
        widgets = {
            "start_time": forms.DateTimeInput(
                attrs={"type": "datetime-local", "class": "form-control oh-input"}
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        employees = [
            (emp.get_mail(), emp.get_full_name())
            for emp in Employee.objects.all()
            if emp.get_mail()
        ]
        # Candidates are offered to those who may read them; an address that is
        # already invited stays a valid choice for whoever edits the meeting.
        request = getattr(_thread_locals, "request", None)
        candidates = (
            [(cand.get_mail(), cand.name) for cand in visible_candidates(request.user)]
            if request
            else []
        )
        offered = {mail for mail, _name in employees + candidates}
        invited = [
            (mail, mail)
            for mail in self.instance.attendees or []
            if mail not in offered
        ]

        self.fields["attendees"].choices = [
            ("Employees", employees),
            ("Candidates", candidates + invited),
        ]
