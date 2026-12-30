"""
horilla_automation/views/views.py
"""

from django import forms
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from horilla.decorators import (
    any_permission_required,
    hx_request_required,
    login_required,
    permission_required,
)
from horilla.http.response import HorillaRedirect
from horilla_automations.methods.field_rules import author_may_compare, author_may_send
from horilla_automations.methods.methods import (
    clear_refresh_pending,
    generate_choices,
    is_refresh_pending,
    mark_refresh_pending,
)
from horilla_automations.methods.serialize import serialize_form
from horilla_automations.models import automations_in_reach
from horilla_automations.signals import REFRESH_METHODS
from horilla_views.generic.cbv.views import HorillaFormView


@login_required
@any_permission_required(
    [
        "horilla_automations.add_mailautomation",
        "horilla_automations.change_mailautomation",
    ]
)
def get_to_field(request):
    """
    This method is to render `mail to` fields
    """
    model_path = request.GET.get("model")

    if not model_path:
        return HorillaRedirect(
            request,
            message=_("No matching query found."),
        )

    try:
        to_fields, mail_details_choice, model_class = generate_choices(model_path)
    except LookupError:
        return JsonResponse({"error": _("No matching query found.")}, status=400)

    class InstantModelForm(forms.ModelForm):
        """
        InstantModelForm
        """

        class Meta:
            model = model_class
            fields = "__all__"

    serialized_form = serialize_form(
        InstantModelForm(),
        "automation_multiple_",
        offers=lambda path: author_may_compare(model_class, path, request.user),
    )

    return JsonResponse(
        {
            "choices": to_fields,
            "mail_details_choice": [
                choice
                for choice in mail_details_choice
                if author_may_send(model_class, choice[0], request.user)
            ],
            "serialized_form": serialized_form,
        }
    )


@require_POST
@login_required
@permission_required("horilla_automations.delete_mailautomation")
def delete_automation(request, pk):
    """
    Automation delete view
    """
    try:
        automations_in_reach().get(id=pk).delete()
        messages.success(request, _("Automation deleted"))
        mark_refresh_pending()
    except Exception as e:
        print(e)
        messages.error(request, _("Something went wrong"))
    return redirect(reverse("mail-automations-view"))


@login_required
@permission_required("horilla_automations.view_mailautomation")
def mail_automations_settings_view(request):
    """
    Mail Automation settings page. Migrated from the Configuration menu into
    Settings > Mail; reuses the existing nav/list HTMX endpoints.
    """
    return render(
        request,
        "horilla_automations/mail_automations_settings.html",
        {"refresh_pending": is_refresh_pending()},
    )


@login_required
@hx_request_required
@permission_required("horilla_automations.add_mailautomation")
def refresh_automations(request):
    """
    Method to  refresh automation signals
    """
    refreshed = False

    if REFRESH_METHODS.get("clear_connection"):
        REFRESH_METHODS["clear_connection"]()
        refreshed = True

    if REFRESH_METHODS.get("start_connection"):
        REFRESH_METHODS["start_connection"]()
        refreshed = True

    if refreshed:
        clear_refresh_pending()
        messages.success(request, _("Automations refreshed successfully."))
    else:
        messages.error(request, _("Automation method not available to refresh."))

    return HorillaFormView.HttpResponse(
        script=(
            "if (window.hideRefreshAutomationsBanner) { hideRefreshAutomationsBanner(); }"
            if refreshed
            else ""
        )
    )
