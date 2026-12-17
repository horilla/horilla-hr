import os
from datetime import datetime

from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from base.backends import logger
from horilla.decorators import (
    check_integration_enabled,
    login_required,
    permission_required,
)
from horilla.http.response import HorillaRedirect
from horilla_meet.methods import get_google_credentials
from horilla_meet.models import *


def save_google_meeting(meeting_id, defaults):
    """
    Update the Google meeting with ``meeting_id`` or create a new one.

    ``update_or_create`` locks the row it reads (``SELECT ... FOR UPDATE``).
    GoogleMeeting's default manager joins the employee's work information, a
    nullable relation, and PostgreSQL refuses a row lock across the nullable
    side of an outer join. So the existing meeting is read through the plain
    base manager and saved normally.

    The base manager is used only to read the row. Whether the caller may see
    the meeting is still decided by the scoped default manager, as it was with
    ``update_or_create``: a meeting outside the caller's companies is refused,
    not updated.

    Returns ``(meeting, created)`` like ``update_or_create``.
    """
    meeting = None
    if meeting_id:
        if not GoogleMeeting.objects.filter(id=meeting_id).exists():
            raise PermissionDenied("Meeting is outside the caller's scope.")
        meeting = GoogleMeeting._base_manager.filter(id=meeting_id).first()
    if meeting is None:
        return GoogleMeeting.objects.create(**defaults), True
    for field, value in defaults.items():
        setattr(meeting, field, value)
    meeting.save()
    return meeting, False


@login_required
def google_authenticate(request):

    cred = GoogleCloudCredential.objects.filter(
        company_id=request.user.employee_get.get_company()
    ).first()
    if not cred:
        messages.error(request, _("Google Cloud Credential not found."))
        return redirect("gmeet-view")

    redirect_uri = request.build_absolute_uri("/meet/auth-callback/")
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": cred.client_id,
                "client_secret": cred.client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://accounts.google.com/o/oauth2/token",
                "redirect_uris": cred.redirect_uri_list,
            }
        },
        scopes=[
            "https://www.googleapis.com/auth/calendar",
            "https://www.googleapis.com/auth/meetings.space.created",
        ],
        redirect_uri=redirect_uri,
    )

    auth_url, state = flow.authorization_url(
        access_type="offline",
        prompt="consent",
        include_granted_scopes="true",
    )

    request.session["oauth_state"] = state
    request.session["oauth_code_verifier"] = flow.code_verifier
    return redirect(auth_url)


@login_required
def google_auth_callback(request):

    state = request.session.pop("oauth_state", None)
    if not state or state != request.GET.get("state"):
        messages.error(
            request, _("Invalid or expired Google sign-in. Please try again.")
        )
        return redirect("gmeet-view")
    if request.GET.get("error") or not request.GET.get("code"):
        messages.error(request, _("Google authentication was not completed."))
        return redirect("gmeet-view")

    cred = GoogleCloudCredential.objects.filter(
        company_id=request.user.employee_get.get_company()
    ).first()
    if not cred:
        messages.error(request, _("Google Cloud Credential not found."))
        return redirect("gmeet-view")

    redirect_uri = request.build_absolute_uri("/meet/auth-callback/")
    flow = Flow.from_client_config(
        {
            "web": {
                "client_id": cred.client_id,
                "client_secret": cred.client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://accounts.google.com/o/oauth2/token",
                "redirect_uris": cred.redirect_uri_list,
            }
        },
        scopes=[
            "https://www.googleapis.com/auth/calendar",
            "https://www.googleapis.com/auth/meetings.space.created",
        ],
        redirect_uri=redirect_uri,
    )

    if settings.DEBUG and not request.is_secure():
        os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")

    flow.code_verifier = request.session.pop("oauth_code_verifier", None)

    flow.fetch_token(authorization_response=request.build_absolute_uri())

    credentials = flow.credentials
    GoogleCredential.from_google_credentials(request.user.employee_get, credentials)
    messages.success(request, _("Successfully authenticated with Google credentials."))

    return redirect("gmeet-view")


@login_required
@permission_required("horilla_meet.delete_googlecloudcredential")
@require_POST
def delete_google_credentials(request, obj_id):
    try:
        GoogleCloudCredential.objects.get(id=obj_id).delete()
        messages.success(request, _("Google Cloud Credential deleted successfully."))
        return HorillaRedirect(request)
    except GoogleCloudCredential.DoesNotExist:
        messages.error(request, _("Google Cloud Credential not found."))
        return HorillaRedirect(request)
    except Exception as e:
        messages.error(
            request, _("Error deleting Google Cloud Credential: %(e)s") % {"e": e}
        )
        return HorillaRedirect(request)


@login_required
@permission_required("horilla_meet.add_googlemeeting")
@check_integration_enabled(app_name="horilla_meet")
def create_google_meet_link(request):
    google_credetial = GoogleCredential.objects.filter(
        employee_id=request.user.employee_get
    )
    if not google_credetial.exists():
        return redirect("authenticate-gmeet")
    messages.error(
        request, _("Google Credential not found. Please authenticate first.")
    )
    return HttpResponseRedirect(request.META.get("HTTP_REFERER", "/"))


@login_required
@permission_required("horilla_meet.delete_googlemeeting")
@check_integration_enabled(app_name="horilla_meet")
@require_POST
def delete_google_meet(request, id):
    meeting = get_object_or_404(GoogleMeeting, id=id)
    try:
        event_id = meeting.event_id
        if event_id:
            credentials = get_google_credentials(request)

            service = build("calendar", "v3", credentials=credentials)
            service.events().delete(calendarId="primary", eventId=event_id).execute()

        meeting.delete()
        messages.success(request, _("Google Meet deleted successfully."))
        if request.GET.get("detail_view", False):
            return redirect("gmeet-list-view")
        return HttpResponse("")
    except GoogleMeeting.DoesNotExist:
        messages.error(request, _("Google Meeting not found."))
        return HttpResponse("")
    except Exception as e:
        messages.error(request, _("Error deleting Google Meeting: %(e)s") % {"e": e})
        return HttpResponse("")


if apps.is_installed("recruitment"):
    from recruitment.models import InterviewSchedule

    @login_required
    @check_integration_enabled(app_name="horilla_meet")
    def create_inteview_google_meeting(request):
        """
        Create or update the Google meeting linked to an interview. Only an
        interviewer or a user with the change interview schedule permission may
        do so.

        Parameters:
            request (HttpRequest): GET request carrying the interview ``id``.

        Returns:
            JsonResponse: success payload, or an error payload with a 400, 403,
            404 or 500 status.
        """
        id = request.GET.get("id")
        if not id or not str(id).isdigit():
            return JsonResponse({"error": _("Invalid interview id.")}, status=400)

        interview = InterviewSchedule.objects.filter(id=id).first()
        if interview is None:
            return JsonResponse({"error": _("Interview not found.")}, status=404)

        user = request.user
        if not (
            user.has_perm("recruitment.change_interviewschedule")
            or user.employee_get in interview.employee_id.all()
        ):
            return JsonResponse(
                {"error": _("You don't have permission to schedule this meeting.")},
                status=403,
            )

        title = f"Interview for {interview.candidate_id}"
        description = interview.description or f"Interview for {interview.candidate_id}"
        start_time = datetime.combine(
            interview.interview_date, interview.interview_time
        )
        attendees = [
            employee.get_mail()
            for employee in interview.employee_id.all()
            if employee.get_mail()
        ]
        attendees.append(interview.candidate_id.get_email())

        interview_meeting_link = InterviewMeetingLink.objects.filter(
            interview=interview
        ).first()
        if interview_meeting_link:
            meeting_id = interview_meeting_link.meeting.id
        else:
            meeting_id = None

        try:
            meeting, created = save_google_meeting(
                meeting_id,
                {
                    "title": title,
                    "start_time": start_time,
                    "description": description,
                    "attendees": attendees,
                },
            )

            meeting.refresh_from_db()
            if not interview_meeting_link:
                InterviewMeetingLink.objects.create(
                    interview=interview, meeting=meeting
                )

            if created:
                messages.success(request, _("Meeting created successfully"))
            else:
                messages.success(request, _("Meeting updated successfully"))

            return JsonResponse({"success": "true"})

        except Exception as e:
            logger.error(f"Error creating/updating Google Meeting: {e}")
            messages.error(request, _("Error creating/updating Google Meeting."))
            return JsonResponse(
                {"error": _("Error creating/updating Google Meeting.")}, status=500
            )


if apps.is_installed("pms"):
    from pms.models import Meetings

    @login_required
    @check_integration_enabled(app_name="horilla_meet")
    def create_pms_google_meeting(request):
        """
        Create or update the Google meeting linked to a PMS meeting. Only a
        manager of the meeting or a user with the change meetings permission may
        do so.

        Parameters:
            request (HttpRequest): GET request carrying the PMS meeting ``id``.

        Returns:
            JsonResponse: success payload, or an error payload with a 400, 403,
            404 or 500 status.
        """
        id = request.GET.get("id")
        if not id or not str(id).isdigit():
            return JsonResponse({"error": _("Invalid meeting id.")}, status=400)

        meeting = Meetings.objects.filter(id=id).first()
        if meeting is None:
            return JsonResponse({"error": _("Meeting not found.")}, status=404)

        user = request.user
        if not (
            user.has_perm("pms.change_meetings")
            or user.employee_get in meeting.manager.all()
        ):
            return JsonResponse(
                {"error": _("You don't have permission to schedule this meeting.")},
                status=403,
            )

        title = meeting.title
        start_time = meeting.date
        description = f"Meeting for {meeting.title}"
        employees = meeting.employee_id.all() | meeting.manager.all()
        attendees = [
            employee.get_mail() for employee in employees if employee.get_mail()
        ]

        pms_meeting_link = PmsMeetingLink.objects.filter(meeting=meeting).first()

        if pms_meeting_link:
            meeting_id = pms_meeting_link.google_meeting.id
        else:
            meeting_id = None

        try:
            Gmeeting, created = save_google_meeting(
                meeting_id,
                {
                    "title": title,
                    "start_time": start_time,
                    "description": description,
                    "attendees": attendees,
                },
            )

            Gmeeting.refresh_from_db()
            if not pms_meeting_link:
                PmsMeetingLink.objects.create(meeting=meeting, google_meeting=Gmeeting)

            if created:
                messages.success(request, _("Meeting created successfully"))
            else:
                messages.success(request, _("Meeting updated successfully"))

            return JsonResponse({"success": "true"})

        except Exception as e:
            logger.error(f"Error creating/updating Google Meeting: {e}")
            messages.error(request, _("Error creating/updating Google Meeting."))
            return JsonResponse(
                {"error": _("Error creating/updating Google Meeting.")}, status=500
            )
