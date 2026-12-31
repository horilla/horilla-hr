"""
Create or edit a shift together with its weekly schedule in a few steps.
"""

from django.contrib import messages
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from base.models import EmployeeShift
from base.shift_wizard import ShiftWizardForm
from horilla.http.response import HorillaRedirect
from horilla_views.cbv_methods import (
    hx_request_required,
    login_required,
    permission_required,
)
from horilla_views.generic.cbv.views import HorillaFormView


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required(perm="base.add_employeeshift"), name="dispatch")
@method_decorator(
    permission_required(perm="base.add_employeeshiftschedule"), name="dispatch"
)
@method_decorator(hx_request_required, name="dispatch")
class ShiftWizardView(View):
    """
    Details, weekly schedule and review of a new shift.
    """

    template_name = "cbv/shift/shift_wizard.html"

    def get_shift(self):
        """
        The shift being edited; none when a new one is being created.

        Returns:
            None, or False when the shift asked for does not exist.
        """
        return None

    def post_url(self):
        url = reverse("employee-shift-create-view")
        if self.request.GET.get("dynamic"):
            url += "?dynamic=true"
        return url

    def render_form(self, request, form):
        return render(
            request,
            self.template_name,
            {"form": form, "shift": form.instance, "post_url": self.post_url()},
        )

    def get(self, request, *args, **kwargs):
        shift = self.get_shift()
        if shift is False:
            return self.missing(request)
        return self.render_form(request, ShiftWizardForm(instance=shift))

    def missing(self, request):
        messages.error(request, _("Shift not found."))
        return HorillaFormView.HttpResponse("")

    def post(self, request, *args, **kwargs):
        shift = self.get_shift()
        if shift is False:
            return self.missing(request)
        form = ShiftWizardForm(request.POST, instance=shift)
        if not form.is_valid():
            return self.render_form(request, form)
        form.save()
        messages.success(
            request, _("Shift Updated") if shift is not None else _("Shift Created")
        )
        if request.GET.get("dynamic"):
            return HorillaRedirect(request)
        return HorillaFormView.HttpResponse("")


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="base.change_employeeshift"), name="dispatch"
)
@method_decorator(
    permission_required(perm="base.change_employeeshiftschedule"), name="dispatch"
)
@method_decorator(hx_request_required, name="dispatch")
class ShiftWizardUpdateView(ShiftWizardView):
    """
    Edit a shift and its schedule.
    """

    def get_shift(self):
        shift = EmployeeShift.objects.filter(pk=self.kwargs["pk"]).first()
        return shift if shift is not None else False

    def post_url(self):
        return reverse("employee-shift-update-view", kwargs={"pk": self.kwargs["pk"]})
