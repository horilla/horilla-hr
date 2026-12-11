from typing import Any

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView

from horilla.decorators import (
    check_integration_enabled,
    hx_request_required,
    login_required,
    permission_required,
)
from horilla_meet.filters import GoogleMeetingFilter
from horilla_meet.form import GoogleCloudCredentialForm, GoogleMeetingForm
from horilla_meet.models import GoogleCloudCredential, GoogleCredential, GoogleMeeting
from horilla_views.cbv_methods import AddOrChangePermissionMixin
from horilla_views.generic.cbv.views import (
    HorillaDetailedView,
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    HorillaSectionView,
    HorillaTabView,
)

# -------------------------------------- Google Credentials --------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlecloudcredential"), name="dispatch"
)
class GMeetCredentialSectionView(HorillaSectionView):
    """
    View for displaying the Google Meet credentials section.

    Inherits from `HorillaSectionView` to manage the section for Google Cloud credentials in the user interface.
    Defines the URLs for navigation and the view, as well as the container element for the list.

    Attributes:
        nav_url (str): URL for nav view to the Google Meet settings.
        view_url (str): URL for the Google Meet credential list view.
        view_container_id (str): ID of the container that holds the list view.
        template_name (str): Template used to render the credential section view.
    """

    nav_url = reverse_lazy("gmeet-setting-nav")
    view_url = reverse_lazy("gmeet-setting-list-view")
    view_container_id = "credContainer"

    template_name = "gmeet_credentials/gmeet_credential_section_view.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlecloudcredential"), name="dispatch"
)
class GmeetCredentialNavView(HorillaNavView):
    """
    View for the Google Meet credentials nav view.

    Inherits from `HorillaNavView` to manage nav view for Google Cloud credentials. Handles dynamic attributes
    for creating credentials and updating modal behavior.

    Attributes:
        nav_title (str): The title of the nav view.
        search_swap_target (str): The target element to swap when performing searches.
        create_attrs (str): Attributes for create button for creating a new Google Cloud credential.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.create_attrs = f"""
            hx-get="{reverse_lazy('create-gmeet-credentials')}"
            hx-target="#genericModalBody"
            data-toggle="oh-modal-toggle"
            data-target="#genericModal"
        """

    nav_title = _("Google Cloud Credentials")
    search_swap_target = "#credContainer"
    search_url = None


@method_decorator(login_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlecloudcredential"), name="dispatch"
)
class GmeetCredentialListView(HorillaListView):
    """
    View for listing Google Meet credentials.

    Inherits from `HorillaListView` to manage the listing of Google Cloud credentials with actions like edit and delete.
    Defines how credentials are presented in the list (columns and actions) and handles interaction with the data.

    Attributes:
        model (Model): The model for Google Cloud credentials.
        columns (list): List of tuples defining the columns for the credential list view.
        actions (list): List of dictionaries defining the actions available for each row (edit, delete).
        row_attrs (str): Attributes for the rows in the list view.
        header_attrs (dict): Attributes for the header in the list view.
    """

    model = GoogleCloudCredential
    view_id = "credContainer"
    bulk_select_option = False

    columns = [
        ("Project ID", "project_id"),
        ("Client ID", "get_client_id_col"),
        ("Client Secret", "get_client_secret_col"),
        ("Redirect URIs", "get_redirect_url"),
        ("Company", "company_id"),
    ]

    actions = [
        {
            "action": _("Edit"),
            "icon": "create-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg oh-btn--sq-sm"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-get="{get_update_url}"
                hx-target="#genericModalBody"
                """,
        },
        {
            "action": _("Delete"),
            "icon": "trash",
            "attrs": """
                class="oh-btn oh-btn--danger oh-btn--sq-sm"
                hx-confirm="Are you sure you want to delete this credential?"
                hx-post="{get_delete_url}"
                hx-swap="outerHTML swap:0.5s"
                hx-target = "closest tr"
                hx-on-htmx-after-request="reloadMessage(this);"
                """,
        },
    ]
    row_attrs = """
        class = "fade-me-out"
        data-column = ""
    """
    header_attrs = {
        "action": "style='width:150px !important;'",
        "get_redirect_url": "style='width:300px !important;'",
    }


@method_decorator(login_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
class GoogleCredentialsFormView(AddOrChangePermissionMixin, HorillaFormView):
    """
    View for creating or updating Google Cloud credentials.

    Inherits from `HorillaFormView` to manage the form for creating or updating Google Cloud credentials.
    Handles form validation, success, and failure responses. Displays success or error messages accordingly.

    Attributes:
        form_class (Form): The form class used to create or update credentials.
        model (Model): The model associated with the form (Google Cloud Credential).
        new_display_title (str): The title shown when creating new credentials.
        template_name (str): The template used to render the form view.
    """

    add_perm = "horilla_meet.add_googlecloudcredential"
    change_perm = "horilla_meet.change_googlecloudcredential"
    form_class = GoogleCloudCredentialForm
    model = GoogleCloudCredential
    new_display_title = _("Create Google Cloud Credentials")
    template_name = "generic/horilla_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        instance = GoogleCloudCredential.objects.filter(pk=self.kwargs["pk"]).first()
        kwargs["instance"] = instance
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        return context

    def form_invalid(self, form: Any) -> HttpResponse:

        if not form.is_valid():
            errors = form.errors.as_data()
            return render(
                self.request, self.template_name, {"form": form, "errors": errors}
            )
        return super().form_invalid(form)

    def form_valid(self, form: GoogleCloudCredentialForm):
        if form.is_valid():
            message = "Google cloud credential added"
            if form.instance.pk:
                message = "Google cloud credential updated"
            form.save()

            messages.success(self.request, _(message))
            return self.HttpResponse()

        return super().form_valid(form)


# -------------------------------------- Google Meetings --------------------------------


@method_decorator(login_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
class GmeetFormView(AddOrChangePermissionMixin, HorillaFormView):
    """
    View for creating or updating Google Meet meetings.

    Inherits from `HorillaFormView` to manage the form for creating or updating Google Meet meetings.
    Handles form validation, success, and failure responses. Displays success or error messages accordingly.

    Attributes:
        form_class (Form): The form class used to create or update Google Meet.
        model (Model): The model associated with the form (GoogleMeeting).
        new_display_title (str): The title shown when creating a new Google Meet.
        template_name (str): The template used to render the form view.
    """

    add_perm = "horilla_meet.add_googlemeeting"
    change_perm = "horilla_meet.change_googlemeeting"
    form_class = GoogleMeetingForm
    model = GoogleMeeting
    new_display_title = _("Create Google Meet")
    template_name = "gmeet/meet_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        instance = GoogleMeeting.objects.filter(pk=self.kwargs["pk"]).first()
        kwargs["instance"] = instance
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        return context

    def form_invalid(self, form: Any) -> HttpResponse:

        if not form.is_valid():
            errors = form.errors.as_data()
            return render(
                self.request, self.template_name, {"form": form, "errors": errors}
            )
        return super().form_invalid(form)

    def form_valid(self, form: GoogleMeetingForm):
        if form.is_valid():
            message = "Google cloud credential added"
            if form.instance.pk:
                message = "Google cloud credential updated"
            form.save()

            messages.success(self.request, _(message))
            return self.HttpResponse()

        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlemeeting"), name="dispatch"
)
class GmeetSectionView(HorillaSectionView):
    """
    View for displaying the Google Meet section.

    Inherits from `HorillaSectionView` to manage the section for Google Meet in the user interface.
    Provides context regarding the user's credentials and renders the associated template.

    Attributes:
        nav_url (str): URL for nav view to the Google Meet section.
        view_url (str): URL for the Google Meet section view.
        view_container_id (str): ID of the container that holds the view's list.
        template_name (str): Template used to render the Google Meet section view.
    """

    nav_url = reverse_lazy("gmeet-nav-view")
    view_url = reverse_lazy("gmeet-list-view")
    view_container_id = "listContainer"

    def get_context_data(self, **kwargs) -> dict:
        context = super().get_context_data(**kwargs)
        has_credentials = GoogleCredential.objects.filter(
            employee_id=self.request.user.employee_get
        ).exists()
        context["has_credentials"] = has_credentials
        return context

    template_name = "gmeet/gmeet_view.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlecloudcredential"), name="dispatch"
)
class GmeetSettingsTabView(HorillaTabView):
    """Tab view for the Google Meet settings page (Rules and Meetings)."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.tabs = [
            {
                "title": _("Google Meet Rules"),
                "url": f"{reverse_lazy('gmeet-settings-rules-tab')}",
            },
        ]

    def get_context_data(self, **kwargs):
        from base.models import IntegrationApps

        if IntegrationApps.objects.filter(
            app_label="horilla_meet", is_enabled=True
        ).exists() and self.request.user.has_perm("horilla_meet.view_googlemeeting"):
            self.tabs.append(
                {
                    "title": _("Meetings"),
                    "url": f"{reverse_lazy('gmeet-settings-meetings-tab')}",
                }
            )
        return super().get_context_data(**kwargs)


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlecloudcredential"), name="dispatch"
)
class GmeetRulesTab(TemplateView):
    """Rules tab body: integration toggle and Google Cloud credentials."""

    template_name = "gmeet_credentials/gmeet_rules_tab.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlemeeting"), name="dispatch"
)
class GmeetMeetingsTab(TemplateView):
    """Meetings tab body: embeds the existing Google Meet nav and list."""

    template_name = "gmeet/gmeet_meetings_tab.html"


@method_decorator(login_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlemeeting"), name="dispatch"
)
class GmeetNavView(HorillaNavView):
    """
    Nav view for Google Meet.

    Inherits from `HorillaNavView` to manage nav bar for Google Meet view. Handles dynamic attributes for creating
    a Google Meet based on whether the user has credentials.

    Attributes:
        nav_title (str): The title of the nav bar.
        search_url (str): URL for searching Google Meet items.
        search_swap_target (str): The target element to swap when performing searches.
        create_attrs (str): Dynamic attributes for handling the creation of Google Meet meetings.
    """

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        has_credentials = GoogleCredential.objects.filter(
            employee_id=self.request.user.employee_get
        ).exists()
        if has_credentials:
            self.create_attrs = f"""
                hx-get="{reverse_lazy('create-gmeet')}"
                hx-target="#genericModalBody"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
            """
        else:
            self.create_attrs = f"""
            href ="{reverse_lazy('create-google-meet')}"
            """
        context["create_attrs"] = self.create_attrs
        return context

    nav_title = _("Google Meet View")
    template_name = "generic/inline_nav.html"
    search_url = reverse_lazy("gmeet-list-view")
    filter_instance = GoogleMeetingFilter()
    filter_form_context_name = "form"
    filter_body_template = "gmeet/filter.html"
    search_swap_target = "#listContainer"


@method_decorator(login_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlemeeting"), name="dispatch"
)
class GmeetListView(HorillaListView):
    """
    View for listing Google Meetings.

    Inherits from `HorillaListView` to manage the listing of Google meetings with actions like edit, delete, and view meeting link.

    Attributes:
        model (Model): The model for Google Meetings.
        search_url (str): URL for searching Google Meetings.
        filter_class (Filter): The filter class for Google Meetings.
        columns (list): List of tuples defining the columns for the meeting list view.
        actions (list): List of dictionaries defining the actions available for each row (meeting link, edit, delete).
        header_attrs (dict): Attributes for the header in the list view.
        row_attrs (str): Attributes for the rows in the list view.
    """

    model = GoogleMeeting
    search_url = reverse_lazy("gmeet-list-view")
    filter_class = GoogleMeetingFilter
    columns = [
        ("Title", "title"),
        ("Employee", "employee_id"),
        ("Start Time", "start_time_str"),
        ("Duration", "duration"),
        ("Description", "description"),
        ("Attendees", "get_attendees_column"),
    ]

    actions = [
        {
            "action": _("Meeting Link"),
            "icon": "link-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg w-50"
                href={meet_url}
                target="_blank"
                """,
        },
        {
            "action": _("Edit"),
            "icon": "create-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg w-50"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-get="{get_update_url}"
                hx-target="#genericModalBody"
                """,
        },
        {
            "action": _("Delete"),
            "icon": "trash",
            "attrs": """
                class="oh-btn oh-btn--light-bkg w-50 text-danger"
                hx-confirm="Are you sure you want to delete this meeting?"
                hx-post="{get_delete_url}"
                hx-swap="outerHTML swap:0.5s"
                hx-target = "closest tr"
                hx-on-htmx-after-request="reloadMessage(this);"
                """,
        },
    ]

    header_attrs = {
        "duration": "style='width:100px;'",
        "action": "style='width:150px;'",
        "title": "style='width:200px !important;'",
    }

    row_attrs = """
        class = "fade-me-out"
        hx-get="{detailed_url}?instance_ids={ordered_ids}"
        hx-target="#genericModalBody"
        data-toggle="oh-modal-toggle"
        data-target="#genericModal"
    """


@method_decorator(login_required, name="dispatch")
@method_decorator(check_integration_enabled(app_name="horilla_meet"), name="dispatch")
@method_decorator(
    permission_required("horilla_meet.view_googlemeeting"), name="dispatch"
)
class GmeetDetailedView(HorillaDetailedView):
    """
    Detailed view for Google Meetings.

    Inherits from `HorillaDetailedView` to manage the detailed view of a specific Google Meeting.
    Displays information such as the meeting URL, event ID, start time, end time, and description.

    Attributes:
        model (Model): The model for Google Meetings.
        title (str): The title for the detailed view.
        template_name (str): The template used to render the detailed view.
        cols (dict): A dictionary defining the column span for the detailed view layout.
        body (list): A list of tuples defining the fields to display in the detailed view.
        actions (list): A list of dictionaries defining actions like edit, join meeting, and delete.
    """

    model = GoogleMeeting
    title = _("Details")
    header = {
        "title": "title",
        "subtitle": "detail_subtitle",
        "avatar": "get_avatar",
    }
    cols = {
        "meet_url": 12,
        "event_id": 12,
        "start_time": 12,
        "end_time": 12,
        "description": 12,
    }
    body = [
        (_("Meeting URL"), "meet_url"),
        (_("Event ID"), "event_id"),
        (_("Start Time"), "start_time"),
        (_("End Time"), "end_time"),
        (_("Description"), "description"),
    ]

    actions = [
        {
            "action": _("Join Meeting"),
            "icon": "link-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg px-4 py-2 rounded-md text-xs flex items-center justify-center gap-2 transition duration-300"
                href={meet_url}
                target="_blank"
            """,
        },
        {
            "action": _("Edit"),
            "icon": "create-outline",
            "attrs": """
                class="oh-btn oh-btn--light-bkg px-4 py-2 rounded-md text-xs flex items-center justify-center gap-2 transition duration-300"
                hx-get="{get_update_url}"
                hx-target="#genericModalBody"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
            """,
        },
        {
            "action": _("Delete"),
            "icon": "trash-outline",
            "attrs": """
                class="oh-btn oh-btn--danger px-4 py-2 rounded-md text-xs flex items-center justify-center gap-2 transition duration-300 delete_button"
                hx-confirm="Are you sure you want to delete this meeting?"
                hx-post="{get_delete_url}?detail_view=true"
                hx-target="#listContainer"
                hx-on-htmx-after-request="reloadMessage(this); nextButtonClick()"
            """,
        },
    ]
