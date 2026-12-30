"""
The multi-step rotating shift setup and its live forecast.
"""

import contextlib
from datetime import date

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views import View

from base.decorators import manager_can_enter
from base.methods import choosesubordinates
from base.models import CompanyLeaves, RotatingShift, RotatingShiftAssign
from base.rotation_display import cycle_label, cycle_rows, weekoff_label
from base.rotation_wizard import RotationWizardForm, forecast
from employee.models import Employee
from horilla_views.cbv_methods import (
    EmployeeScopeMixin,
    hx_request_required,
    login_required,
)
from horilla_views.generic.cbv.views import HorillaFormView
from notifications.signals import notify

ADD_PERM = "base.add_rotatingshiftassign"
IGNORED_IN_PREVIEW = ("employee_id", "name", "resolve")


def _form(request, data=None, revise=None, preview=False):
    """
    The wizard form, with the employee list narrowed to the caller's scope.

    Parameters:
        request: the request.
        data: posted data, or None for an empty form.
        revise: the RotatingShiftAssign being edited, if any.

    Returns:
        RotationWizardForm.
    """
    initial = {}
    emp_id = request.GET.get("emp_id")
    employees = None
    if emp_id and revise is None:
        employees = Employee.objects.filter(pk=emp_id)
        initial["employee_id"] = [emp_id]
    form = RotationWizardForm(
        data,
        initial=initial,
        employees=employees,
        revise=revise,
        preview=preview,
        user=request.user,
    )
    if revise is None:
        form = choosesubordinates(request, form, ADD_PERM)
    return form


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter(ADD_PERM), name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RotationWizardView(EmployeeScopeMixin, View):
    """
    Create a rotation in four steps: details, shift cycle, week-off rules and review.
    """

    scope_perm = ADD_PERM
    scope_include_self = False
    template_name = "cbv/rotating_shift/rotation_wizard.html"

    def get_revise(self):
        """
        The rotation being edited; none when a new one is being created.

        Returns:
            None.
        """
        return None

    def post_url(self):
        return reverse("rotating-shift-assign-add")

    def render_form(self, request, form):
        revise = form.revise
        forecast_url = reverse("rotating-shift-forecast")
        if revise is not None:
            forecast_url += f"?revise={revise.pk}"
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "revise": revise,
                "post_url": self.post_url(),
                "forecast_url": forecast_url,
                "emp_id": request.GET.get("emp_id", ""),
                "saved_rotations": [
                    {
                        "pk": shift.pk,
                        "name": shift.name,
                        "cycle": cycle_label(shift),
                        "rows": cycle_rows(shift),
                        "weekoff": weekoff_label(shift),
                    }
                    for shift in RotatingShift.objects.all().order_by("name")
                ],
                "company_offs": [str(leave) for leave in CompanyLeaves.objects.all()],
                "today": date.today(),
            },
        )

    def get(self, request, *args, **kwargs):
        revise = self.get_revise()
        if revise is False:
            return self.missing(request)
        return self.render_form(request, _form(request, revise=revise))

    def missing(self, request):
        messages.error(request, _("Rotating shift assign not found."))
        return HorillaFormView.HttpResponse("")

    def post(self, request, *args, **kwargs):
        revise = self.get_revise()
        if revise is False:
            return self.missing(request)
        form = _form(request, request.POST, revise=revise)
        if not form.is_valid():
            return self.render_form(request, form)
        assigns = form.save()
        users = [
            employee.employee_user_id
            for employee in Employee.objects.filter(
                pk__in=[assign.employee_id_id for assign in assigns]
            ).select_related("employee_user_id")
        ]
        if revise is None:
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=users,
                    verb=gettext_noop("You are added to rotating shift"),
                    icon="infinite",
                    redirect=reverse("employee-profile"),
                )
        messages.success(
            request,
            (
                _("Rotating Shift Assign Updated Successfully")
                if revise is not None
                else _("Rotating Shift Assign Created Successfully")
            ),
        )
        return HorillaFormView.HttpResponse("")


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("base.change_rotatingshiftassign"), name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RotationReviseView(RotationWizardView):
    """
    Edit a rotation from a date: the old one ends the day before and a new one starts, so
    the days already worked keep their shifts.
    """

    model = RotatingShiftAssign

    def get_revise(self):
        assign = RotatingShiftAssign.objects.filter(pk=self.kwargs["pk"]).first()
        if assign is None or not assign.is_active:
            return False
        return assign

    def post_url(self):
        return reverse("rotating-shift-assign-update", kwargs={"pk": self.kwargs["pk"]})

    def missing(self, request):
        messages.error(
            request, _("Only an active rotating shift assign can be edited.")
        )
        return HorillaFormView.HttpResponse("")


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter(ADD_PERM), name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RotationForecastView(EmployeeScopeMixin, View):
    """
    The calendar the rotation being set up would give, drawn while the form is filled in.
    """

    scope_perm = ADD_PERM
    scope_include_self = False
    template_name = "cbv/rotating_shift/rotation_forecast.html"

    def get_revise(self):
        """
        The rotation the forecast starts from, when one is being edited.

        Returns:
            RotatingShiftAssign or None.
        """
        pk = self.request.GET.get("revise", "")
        if not pk.isdigit():
            return None
        return RotatingShiftAssign.objects.filter(pk=pk).first()

    def get_record_employee_ids(self):
        # The rotation being edited names its member, not the posted form.
        revise = self.get_revise()
        return None if revise is None else [revise.employee_id_id]

    def post(self, request, *args, **kwargs):
        revise = self.get_revise()
        form = _form(request, request.POST, revise=revise, preview=True)
        form.is_valid()
        problems = {
            name: errors
            for name, errors in form.errors.items()
            if name not in IGNORED_IN_PREVIEW
        }
        if problems or not hasattr(form, "cleaned_data"):
            return render(
                request,
                self.template_name,
                {
                    "problems": [
                        str(error) for errors in problems.values() for error in errors
                    ]
                },
            )
        members = list(form.cleaned_data.get("employee_id") or [])
        if members:
            members = form.members_in_order()
            _rotating, assigns = form.build(members)
        else:
            _rotating, assigns = form.build([None])
        choice = form.cleaned_data.get("forecast_weeks") or "4"
        until = form.cleaned_data.get("end_date") if choice == "until" else None
        weeks = 4 if choice == "until" else int(choice)
        try:
            chosen = int(request.POST.get("forecast_member", 0))
        except ValueError:
            chosen = 0
        data = forecast(
            assigns,
            members or [_("Sample Member")],
            form.cleaned_data["start_date"],
            weeks,
            chosen,
            until,
        )
        return render(request, self.template_name, {"forecast": data})


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter(ADD_PERM), name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RotationConflictView(EmployeeScopeMixin, View):
    """
    The chosen people who are already on a rotation, with what to do about each.
    """

    scope_perm = ADD_PERM
    scope_include_self = False
    template_name = "cbv/rotating_shift/rotation_conflicts.html"

    def post(self, request, *args, **kwargs):
        form = _form(request, request.POST, preview=True)
        form.is_valid()
        return render(request, self.template_name, {"conflicts": form.conflicts})
