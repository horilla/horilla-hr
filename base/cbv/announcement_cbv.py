"""
Announcement page
"""

import os

from django.contrib import messages
from django.http import HttpResponse
from django.urls import resolve, reverse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop

from base.forms import AnnouncementForm
from base.methods import closest_numbers, visible_announcements
from base.models import Announcement, AnnouncementView, Attachment
from employee.models import Employee
from horilla.http.response import HorillaRedirect
from horilla_auth.models import HorillaUser
from horilla_views.cbv_methods import login_required, permission_required
from horilla_views.generic.cbv.views import (
    HorillaDetailedView,
    HorillaFormView,
    HorillaListView,
)
from notifications.signals import notify

BLOCKED_EXTENSIONS = {
    ".html",
    ".htm",
    ".js",
    ".svg",
    ".xml",
    ".php",
    ".py",
    ".sh",
    ".exe",
}


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required(perm="base.add_announcement"), name="dispatch")
class AnnouncementFormView(HorillaFormView):
    """
    form view for create button
    """

    form_class = AnnouncementForm
    model = Announcement
    new_display_title = _("Create Announcements.")
    template_name = "cbv/announcement/announcement_form.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.form.instance.pk:
            self.form_class.verbose_name = _("Edit Announcement.")

        return context

    def form_valid(self, form: AnnouncementForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                message = _("Announcement updated successfully.")
            else:
                message = _("Announcement created successfully.")

            anou, unused_attachment_ids = form.save(commit=False)

            employees = form.cleaned_data["employees"]
            departments = form.cleaned_data["department"]
            job_positions = form.cleaned_data["job_position"]
            company = form.cleaned_data.get(
                "company_id", [self.request.user.employee_get.get_company()]
            )

            if form.cleaned_data.get("is_visible_to_all"):
                employees = Employee.objects.filter(
                    employee_work_info__company_id__in=company, is_active=True
                )
                departments = departments.none()
                job_positions = job_positions.none()
                message = _(
                    f"Announcement created successfully to all employees in "
                    f"{', '.join(company.values_list('company', flat=True))}."
                )

            # Attachment validation
            files = self.request.FILES.getlist("attachments")
            safe_attachment_ids = []

            for file in files:
                ext = os.path.splitext(file.name)[1].lower()

                if ext in BLOCKED_EXTENSIONS:
                    messages.error(
                        self.request,
                        _("File type %(ext)s is not allowed for security reasons.")
                        % {"ext": ext},
                    )
                    continue

                attachment = Attachment.objects.create(file=file)
                safe_attachment_ids.append(attachment.id)

            anou.save()
            anou.attachments.set(safe_attachment_ids)  # IMPORTANT FIX
            anou.department.set(departments)
            anou.job_position.set(job_positions)

            emp_dep = HorillaUser.objects.filter(
                employee_get__employee_work_info__department_id__in=departments
            )
            emp_jobs = HorillaUser.objects.filter(
                employee_get__employee_work_info__job_position_id__in=job_positions
            )

            employees = employees | Employee.objects.filter(
                employee_work_info__department_id__in=departments
            )
            employees = employees | Employee.objects.filter(
                employee_work_info__job_position_id__in=job_positions
            )

            # set(), not add(): when an announcement is edited, an employee taken
            # out of the field (and not covered by a selected department or job
            # position) has to be removed, or they come back when it is reopened.
            anou.employees.set(employees)

            notify.send(
                self.request.user.employee_get,
                recipient=emp_dep,
                verb=gettext_noop("Your department was mentioned in a post."),
                redirect="/",
                icon="chatbox-ellipses",
            )

            notify.send(
                self.request.user.employee_get,
                recipient=emp_jobs,
                verb=gettext_noop("Your job position was mentioned in a post."),
                redirect="/",
                icon="chatbox-ellipses",
            )

            messages.success(self.request, message)
            return HorillaRedirect(self.request)

        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
class AnnouncementDetailView(HorillaDetailedView):

    model = Announcement
    template_name = "announcement/announcement_one.html"

    def get_object(self, queryset=None):
        # Only an announcement the viewer is an audience of: an id outside it
        # reads as "no record", not as the announcement.
        if queryset is None:
            queryset = visible_announcements(self.request.user)
        return super().get_object(queryset)

    def get_context_data(self, **kwargs):
        import ast

        from horilla.horilla_middlewares import _thread_locals

        context = super().get_context_data(**kwargs)

        # Guard: if object was deleted or not found, close the modal gracefully
        if not self.instance:
            context["not_found"] = True
            context["extra_query"] = ""
            return context

        instance_ids = ast.literal_eval(self.request.GET.get("instance_ids", "[]"))
        url_info = resolve(self.request.path)
        url_name = url_info.url_name
        key = next(iter(url_info.kwargs), "pk")

        announcement_view_obj, _ = AnnouncementView.objects.get_or_create(
            user=self.request.user, announcement=self.instance
        )
        announcement_view_obj.viewed = True
        announcement_view_obj.save()

        context["announcement"] = self.instance

        if instance_ids:
            prev_id, next_id = closest_numbers(instance_ids, self.instance.pk)

            context.update(
                {
                    "instance_ids": str(instance_ids),
                    "ids_key": self.ids_key,
                    "next_url": reverse(url_name, kwargs={key: next_id}),
                    "previous_url": reverse(url_name, kwargs={key: prev_id}),
                }
            )

            get_params = self.request.GET.copy()
            get_params.pop(self.ids_key, None)
            context["extra_query"] = get_params.urlencode()
        else:
            context["extra_query"] = ""

        return context
