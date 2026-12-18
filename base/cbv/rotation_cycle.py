"""
The rotating shift cycles of the settings page: create and edit a cycle on its own, with a
forecast of what it gives one person starting today.
"""

from datetime import date

from django.contrib import messages
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View

from base.models import RotatingShift, RotatingShiftAssign
from base.rotation_wizard import RotationCycleForm, forecast
from horilla_views.cbv_methods import (
    AddOrChangePermissionMixin,
    hx_request_required,
    login_required,
    permission_required,
)
from horilla_views.generic.cbv.views import HorillaFormView

IGNORED_IN_PREVIEW = ("name",)


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RotationCycleCreateView(AddOrChangePermissionMixin, View):
    """
    Create a rotating shift cycle.
    """

    add_perm = "base.add_rotatingshift"
    change_perm = "base.change_rotatingshift"

    template_name = "cbv/rotating_shift/rotation_cycle_form.html"

    def get_cycle(self):
        return None

    def post_url(self):
        return reverse("rotating-shift-create")

    def locked(self, request, cycle):
        return None

    def render_form(self, request, form, cycle):
        return render(
            request,
            self.template_name,
            {
                "form": form,
                "cycle": cycle,
                "post_url": self.post_url(),
                "forecast_url": reverse("rotating-shift-cycle-forecast"),
            },
        )

    def get(self, request, *args, **kwargs):
        cycle = self.get_cycle()
        blocked = self.locked(request, cycle)
        if blocked is not None:
            return blocked
        return self.render_form(request, RotationCycleForm(cycle=cycle), cycle)

    def post(self, request, *args, **kwargs):
        cycle = self.get_cycle()
        blocked = self.locked(request, cycle)
        if blocked is not None:
            return blocked
        form = RotationCycleForm(request.POST, cycle=cycle)
        if not form.is_valid():
            return self.render_form(request, form, cycle)
        form.save()
        messages.success(
            request,
            _("Rotating Shift Updated") if cycle else _("Rotating Shift Created"),
        )
        return HorillaFormView.HttpResponse("")


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="base.change_rotatingshift"), name="dispatch"
)
@method_decorator(hx_request_required, name="dispatch")
class RotationCycleUpdateView(RotationCycleCreateView):
    """
    Edit a rotating shift cycle that nobody has been given yet.
    """

    def get_cycle(self):
        return RotatingShift.objects.filter(pk=self.kwargs["pk"]).first()

    def post_url(self):
        return reverse("rotating-shift-update", kwargs={"pk": self.kwargs["pk"]})

    def locked(self, request, cycle):
        """
        A cycle given to anyone is not edited: its rule decides their past days too.
        """
        if cycle is None:
            messages.error(request, _("Rotating shift not found."))
            return HorillaFormView.HttpResponse("")
        used = (
            RotatingShiftAssign.objects.entire().filter(rotating_shift_id=cycle).count()
        )
        if used:
            return render(
                request,
                "cbv/rotating_shift/rotation_cycle_locked.html",
                {"cycle": cycle, "count": used},
            )
        return None


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required(perm="base.add_rotatingshift"), name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
class RotationCycleForecastView(View):
    """
    The calendar one person gets from the cycle being set up, starting today.
    """

    template_name = "cbv/rotating_shift/rotation_forecast.html"

    def post(self, request, *args, **kwargs):
        form = RotationCycleForm(request.POST, preview=True)
        form.is_valid()
        problems = {
            name: errors
            for name, errors in form.errors.items()
            if name not in IGNORED_IN_PREVIEW
        }
        if problems or "cycle" not in getattr(form, "cleaned_data", {}):
            return render(
                request,
                self.template_name,
                {
                    "problems": [
                        str(error) for errors in problems.values() for error in errors
                    ]
                },
            )
        today = date.today()
        form.cleaned_data.setdefault("name", "")
        rotating = form.build_cycle()
        assign = RotatingShiftAssign(
            rotating_shift_id=rotating,
            start_date=today,
            valid_from=today,
            based_on="after",
            rotate_after_day=7,
            from_start=True,
        )
        weeks = int(form.cleaned_data.get("forecast_weeks") or 4)
        data = forecast([assign], [_("Sample Member")], today, weeks, 0)
        return render(request, self.template_name, {"forecast": data})
