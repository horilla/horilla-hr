"""Optional, one-time confirmation of selected personal profile fields."""

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from employee.models import Employee, phone_validator
from horilla.write_rules import own_write_rule

PERSONAL_FIELDS = {
    "phone",
    "address",
    "country",
    "state",
    "city",
    "zip",
    "dob",
    "emergency_contact",
    "emergency_contact_name",
    "emergency_contact_relation",
}
EXEMPT = {
    "complete-profile",
    "login",
    "logout",
    "two-factor",
    "send-otp",
    "change-password",
    "forgot-password",
    "reset-send-success",
    "password_reset_confirm",
    "password_reset_complete",
    "set_language",
    "javascript-catalog",
    "api-logout",
    "api-reset-password",
    "api-token-refresh",
    # Let an existing recruitment invitation finish its own steps.
    "user-creation",
    "profile-view",
    "employee-creation",
    "employee-bank-details",
}


def required_fields():
    fields = tuple(dict.fromkeys(settings.HORILLA_ONBOARDING_FIELDS))
    if not set(fields) <= PERSONAL_FIELDS:
        raise ImproperlyConfigured(
            "HORILLA_ONBOARDING_FIELDS must contain only personal profile fields."
        )
    return fields


def needs_submission(user):
    if not settings.HORILLA_ONBOARDING_FIELDS or not user.is_authenticated:
        return False
    if user.is_superuser:
        return False
    since = settings.HORILLA_ONBOARDING_FROM
    if since and timezone.localdate(user.date_joined) < since:
        return False
    employee = getattr(user, "employee_get", None)
    return bool(employee and employee.is_active and not employee.profile_submitted_at)


class ProfileSubmissionMiddleware:
    """Run after sign-in, forced password changes and two-factor verification."""

    def __init__(self, get_response):
        required_fields()
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if request.resolver_match.url_name in EXEMPT or not needs_submission(request.user):
            return None
        target = reverse("complete-profile")
        if request.path_info.startswith("/api/") or request.method not in ("GET", "HEAD"):
            return JsonResponse(
                {"detail": _("Submit your employee profile first."), "url": target},
                status=403,
            )
        if request.headers.get("HX-Request"):
            response = HttpResponse(status=204)
            response["HX-Redirect"] = target
            return response
        return redirect(target)


class PersonalDetailsForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = ()
        widgets = {
            "dob": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "address": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = True
        if "emergency_contact" in self.fields:
            self.fields["emergency_contact"].validators.append(phone_validator)

    def clean_dob(self):
        value = self.cleaned_data["dob"]
        if value > timezone.localdate():
            raise forms.ValidationError(_("Date of birth cannot be in the future."))
        return value


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
@own_write_rule("own profile")
@transaction.atomic
def complete_profile(request):
    if not needs_submission(request.user):
        return redirect("home-page")
    employees = Employee._base_manager.filter(
        employee_user_id=request.user, is_active=True
    )
    if request.method == "POST":
        employees = employees.select_for_update()
    employee = employees.first()
    if employee is None:
        raise PermissionDenied
    if employee.profile_submitted_at:
        return redirect("home-page")
    fields = required_fields()
    form_class = forms.modelform_factory(Employee, form=PersonalDetailsForm, fields=fields)
    form = form_class(
        request.POST if request.method == "POST" else None, instance=employee
    )
    if request.method == "POST" and form.is_valid():
        employee = form.save(commit=False)
        employee.profile_submitted_at = timezone.now()
        employee.save(update_fields=(*fields, "profile_submitted_at"))
        return redirect("home-page")
    return render(request, "employee/complete_profile.html", {"form": form})
