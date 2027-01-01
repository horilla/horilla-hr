"""
This page handles the cbv methods for Biometric app
"""

import logging
from typing import Any

from django.contrib import messages
from django.http import HttpResponse
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from biometric.connections import DeviceConnectionError
from biometric.filters import BiometricDeviceFilter
from biometric.forms import BiometricDeviceForm, BiometricDeviceSchedulerForm
from biometric.models import BiometricDevices
from biometric.views import (
    DEVICES_PER_PAGE,
    render_connection_response,
    schedule_device,
)
from horilla.http.response import HorillaRedirect
from horilla_views.cbv_methods import login_required, permission_required
from horilla_views.generic.cbv.views import (
    HorillaCardView,
    HorillaFormView,
    HorillaNavView,
)

logger = logging.getLogger(__name__)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="biometric.view_biometricdevices"), name="dispatch"
)
class BiometricNavBar(HorillaNavView):
    """
    nav bar of the page
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("biometric-card-view")
        if self.request.user.has_perm("biometric.add_biometricdevices"):
            self.create_attrs = f"""
                                data-toggle="oh-modal-toggle"
                                data-target="#genericModal"
                                hx-target="#genericModalBody"
                                hx-get="{reverse('biometric-device-add')}"
                                """
        if not self.request.user.has_perm("biometric.change_biometricdevices"):
            return
        self.actions = [
            {
                "action": _("Fetch Logs"),
                "attrs": f"""
                    hx-on:click="updateSelectedDevices()"
                    hx-get="{reverse('biometric-device-fetch-range-bulk')}"
                    hx-include="#selectedDevicesContainer"
                    hx-trigger="click delay:200ms"
                    hx-target="#BiometricDeviceFormTarget"
                    data-toggle="oh-modal-toggle"
                    data-target="#BiometricDeviceModal"
                    style="cursor: pointer;"
                    """,
            },
        ]
        if self.request.user.has_perm("biometric.add_biometricemployees"):
            self.actions.append(
                {
                    "action": _("Link Users"),
                    "attrs": f"""
                    hx-get="{reverse('map-users-resolve-all')}"
                    hx-target="#BiometricDeviceFormTarget"
                    data-toggle="oh-modal-toggle"
                    data-target="#BiometricDeviceModal"
                    style="cursor: pointer;"
                    """,
                }
            )

    nav_title = _("Biometric Devices")
    filter_body_template = "cbv/biometric_filter.html"
    filter_instance = BiometricDeviceFilter()
    filter_form_context_name = "form"
    search_swap_target = "#listContainer"
    # Modern slide-over filter panel (generic/horilla_nav.html's own
    # {% if modern_filter %} branch), same as the other list pages.
    modern_filter = True


def fetch_accessibility(request, _device, _user_perms, *_args, **_kwargs) -> bool:
    """Fetching writes punches, so seeing the devices is not enough."""
    return request.user.has_perm("biometric.change_biometricdevices")


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="biometric.view_biometricdevices"), name="dispatch"
)
class BiometricCardView(HorillaCardView):
    """
    card view of the page
    """

    model = BiometricDevices
    filter_class = BiometricDeviceFilter
    custom_empty_template = "biometric/empty_view_biometric.html"
    records_per_page = DEVICES_PER_PAGE

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("biometric-card-view")
        archive_confirm = _("Do you want to %(status)s this device?") % {
            "status": "{archive_status}",
        }
        delete_confirm = _("Do you want to delete this device?")

        self.actions = [
            {
                "action": _("Edit"),
                "attrs": """
                    class="oh-dropdown__link"
                    hx-get="{get_update_url}"
                    hx-target="#genericModalBody"
                    data-toggle="oh-modal-toggle"
                    data-target="#genericModal"
                    """,
            },
            {
                "action": _("Fetch Logs"),
                "accessibility": "biometric.cbv.biometric.fetch_accessibility",
                "attrs": """
                    hx-get="{get_fetch_range_url}"
                    class="oh-dropdown__link"
                    data-toggle="oh-modal-toggle"
                    data-target="#BiometricDeviceModal"
                    hx-target="#BiometricDeviceFormTarget"
                    """,
            },
            {
                "action": "archive_status",
                "attrs": f"""
                    hx-confirm="{archive_confirm}"
                    hx-post="{{get_archive_url}}"
                    class="oh-dropdown__link"
                    hx-target="#listContainer"
                    hx-swap="none"
                    hx-on-htmx-after-request="$('.reload-record').click()"
                    """,
            },
            {
                "action": _("Delete"),
                "attrs": f"""
                    hx-confirm="{delete_confirm}"
                    hx-post="{{get_delete_url}}"
                    class="oh-dropdown__link oh-dropdown__link--danger"
                    hx-target="#biometricDeviceList"
                    hx-swap="none"
                    hx-on-htmx-after-request="$('.reload-record').click()"
                    """,
            },
        ]

    details = {
        "title": "{name}",
        "subtitle": format_lazy(
            "{} : {} <br> {} <br> {} <br> {}",
            _("Device Type"),
            "{get_machine_type}",
            "{get_card_details}",
            "{render_live_capture_html}",
            "{render_actions_html}",
        ),
    }

    card_status_class = (
        "oh-kanban-card--biometric is_scheduler-{is_scheduler} is_live-{is_live}"
    )

    card_status_indications = [
        (
            "notconnected--dot",
            _("Not-Connected"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=hired]').val('false');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "sheduled--dot",
            _("Scheduled"),
            """
            onclick="$('#applyFilter').closest('form').find('[name=is_scheduler]').val('true');
                $('#applyFilter').click();
            "
            """,
        ),
        (
            "live--dot",
            _("Live Capture"),
            """
            onclick="$('#applyFilter').closest('form').find('[name=is_live]').val('true');
                $('#applyFilter').click();
            "
            """,
        ),
    ]

    def get_queryset(self):
        queryset = super().get_queryset()
        active = (
            True
            if self.request.GET.get("is_active", True)
            in ["unknown", "True", "true", True]
            else False
        )
        queryset = queryset.filter(is_active=active)
        return queryset


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="biometric.add_biometricdevices"), name="dispatch"
)
class BiometricFormView(HorillaFormView):
    """
    from view for create and update biometric devices
    """

    model = BiometricDevices
    form_class = BiometricDeviceForm
    template_name = "cbv/biometric_form.html"
    new_display_title = _("Add Biometric Device")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        if self.form.instance.pk:
            self.form_class.verbose_name = _("Edit Biometric Devices")
        context["form"] = self.form
        return context

    def form_valid(self, form: BiometricDeviceForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                message = _("Biometric device updated successfully.")
            else:
                message = _("Biometric device added successfully.")
            form.save()

            messages.success(self.request, message)
            return self.HttpResponse()
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required(perm="biometric.change_biometricdevices"), name="dispatch"
)
class BiometricSheduleForm(HorillaFormView):
    """
    form view for shedule biometric device
    """

    model = BiometricDevices
    form_class = BiometricDeviceSchedulerForm
    # new_display_title = _("Schedule Biometric Device..")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.form.instance.pk:
            self.form.verbose_name = _("Schedule Biometric Device..")
            device = BiometricDevices.objects.get(id=self.form.instance.pk)
            self.form.fields["scheduler_duration"].initial = device.scheduler_duration

        return context

    def form_valid(self, form: BiometricDeviceSchedulerForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                message = _("Biometric device updated successfully.")
                device = BiometricDevices.objects.get(id=self.form.instance.pk)

                try:
                    schedule_device(device, form.cleaned_data["scheduler_duration"])
                except Exception as error:
                    logger.error("Device could not be scheduled: %s", error)
                    reason = (
                        str(error)
                        if isinstance(error, DeviceConnectionError)
                        else _(
                            "Please double-check the accuracy of the provided IP Address and Port Number for correctness"
                        )
                    )
                    return HttpResponse(
                        render_connection_response(
                            _("Schedule Attendance unsuccessful"), reason, "warning"
                        )
                    )
                return HorillaRedirect(self.request)
            # else:
            #     message = _("Biometric device added successfully.")
            form.save()

            messages.success(self.request, message)
            # return self.HttpResponse("<script>location.reload();</script>")
        return super().form_valid(form)
