import os
import re
from datetime import date, datetime

from django.db import models
from django.forms import ValidationError
from django.middleware.csrf import get_token
from django.urls import reverse_lazy
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from base.horilla_company_manager import CompanyRowsManager, HorillaCompanyManager
from base.models import Company, Department, JobPosition, Tags
from employee.models import Employee
from horilla import horilla_middlewares
from horilla.company_scope import holds_permission_on
from horilla.horilla_middlewares import _thread_locals
from horilla.models import HorillaModel, upload_path
from horilla_audit.methods import get_diff
from horilla_audit.models import HorillaAuditInfo, HorillaAuditLog
from horilla_views.cbv_methods import render_template

PRIORITY = [
    ("low", _("Low")),
    ("medium", _("Medium")),
    ("high", _("High")),
]
MANAGER_TYPES = [
    ("department", _("Department")),
    ("job_position", _("Job Position")),
]

TICKET_TYPES = [
    ("suggestion", _("Suggestion")),
    ("complaint", _("Complaint")),
    ("service_request", _("Service Request")),
    ("meeting_request", _("Meeting Request")),
    ("anounymous_complaint", _("Anonymous Complaint")),
    ("others", _("Others")),
]

TICKET_STATUS = [
    ("new", _("New")),
    ("in_progress", _("In Progress")),
    ("on_hold", _("On Hold")),
    ("resolved", _("Resolved")),
    ("canceled", _("Canceled")),
]


class DepartmentManager(HorillaModel):
    manager = models.ForeignKey(
        Employee,
        verbose_name=_("Manager"),
        related_name="dep_manager",
        on_delete=models.CASCADE,
    )
    department = models.ForeignKey(
        Department,
        verbose_name=_("Department"),
        related_name="dept_manager",
        on_delete=models.CASCADE,
    )
    company_id = models.ForeignKey(
        Company, null=True, editable=False, on_delete=models.PROTECT
    )

    objects = HorillaCompanyManager("manager__employee_work_info__company_id")

    def get_update_url(self):
        """
        This method to get update url
        """

        url = reverse_lazy("department-manager-update-view", kwargs={"pk": self.pk})
        return url

    def get_delete_url(self):
        """
        This method to get delete url
        """
        url = reverse_lazy("department-manager-delete", kwargs={"dep_id": self.pk})
        return url

    def get_instance_id(self):
        return self.id

    class Meta:
        unique_together = ("department", "manager")
        verbose_name = _("Department Manager")
        verbose_name_plural = _("Department Managers")

    def clean(self, *args, **kwargs):
        super().clean(*args, **kwargs)
        if not self.manager.get_department() == self.department:
            raise ValidationError(_(f"This employee is not from {self.department} ."))


class TicketType(HorillaModel):
    title = models.CharField(max_length=100, verbose_name=_("Title"))
    type = models.CharField(choices=TICKET_TYPES, max_length=50, verbose_name=_("Type"))
    prefix = models.CharField(max_length=3, verbose_name=_("Prefix"))
    company_id = models.ForeignKey(
        Company, null=True, editable=False, on_delete=models.PROTECT
    )
    objects = HorillaCompanyManager(related_company_field="company_id")

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        from base.auth_backends import stamp_company_on_create

        stamp_company_on_create(self)
        super().save(*args, **kwargs)

    def get_update_url(self):
        """
        This method to get update url
        """
        url = reverse_lazy("ticket-update-form", kwargs={"pk": self.pk})
        return url

    def get_delete_url(self):
        """
        This method to get delete url
        """
        url = reverse_lazy("generic-delete")
        return url

    def get_delete_instance(self):
        """
        to get instance for delete
        """

        return self.pk

    class Meta:
        verbose_name = _("Ticket Type")
        verbose_name_plural = _("Ticket Types")


class Ticket(HorillaModel):

    title = models.CharField(max_length=50)
    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        related_name="ticket",
        verbose_name=_("Owner"),
    )
    ticket_type = models.ForeignKey(
        TicketType,
        on_delete=models.PROTECT,
        verbose_name=_("Ticket Type"),
    )
    description = models.TextField(max_length=255)
    priority = models.CharField(
        choices=PRIORITY, max_length=100, default="low", verbose_name=_("Priority")
    )
    created_date = models.DateField(auto_now_add=True)
    resolved_date = models.DateField(blank=True, null=True)
    assigning_type = models.CharField(
        choices=MANAGER_TYPES, max_length=100, verbose_name=_("Assigning Type")
    )
    raised_on = models.CharField(max_length=100, verbose_name=_("Forward To"))
    assigned_to = models.ManyToManyField(
        Employee, blank=True, related_name="ticket_assigned_to"
    )
    deadline = models.DateField(null=True, blank=True)
    tags = models.ManyToManyField(Tags, blank=True, related_name="ticket_tags")
    status = models.CharField(choices=TICKET_STATUS, default="new", max_length=50)
    history = HorillaAuditLog(
        related_name="history_set",
        bases=[
            HorillaAuditInfo,
        ],
    )
    objects = HorillaCompanyManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )

    class Meta:
        ordering = ["-created_date"]
        verbose_name = _("Ticket")
        verbose_name_plural = _("Tickets")

    # The department / job position / employee a ticket is forwarded to. These
    # use ``_base_manager`` on purpose: ``Model.objects`` is filtered to the
    # company selected in the header, but a ticket's target belongs to the
    # ticket, not to whichever company the viewer has picked. Going through
    # ``objects`` made a ticket forwarded to another company's department raise
    # DoesNotExist, which failed the whole ticket list (and the page's loader
    # then never settled).
    def _raised_on_model(self):
        return {
            "department": Department,
            "job_position": JobPosition,
            "individual": Employee,
        }.get(self.assigning_type)

    def get_raised_on(self):
        """Display name of who the ticket is forwarded to ("" if it is gone)."""
        model = self._raised_on_model()
        obj = model._base_manager.filter(id=self.raised_on).first() if model else None
        if obj is None:
            return ""
        if self.assigning_type == "department":
            return obj.department
        if self.assigning_type == "job_position":
            return obj.job_position
        return obj.get_full_name()

    def get_raised_on_object(self):
        model = self._raised_on_model()
        if model is None:
            return None
        return model._base_manager.get(id=self.raised_on)

    def get_ticket_id_col(self):
        """
        This method is used to get the ticket id
        """
        today = date.today()
        ticket_id = f"{self.ticket_type.prefix}-{self.pk:03d}"

        if self.status == "resolved" or self.status == "canceled":
            return ticket_id

        if self.deadline is None:
            return ticket_id

        if self.deadline == today:
            due_text = _("Due today")
        else:
            days_diff = (self.deadline - today).days
            if days_diff < 0:
                days_diff = abs(days_diff)
                due_text = format_lazy(
                    _("Overdue by {} days"),
                    days_diff,
                )
            else:
                due_text = format_lazy(
                    _("Due in {} days"),
                    days_diff,
                )

        if self.deadline < today:
            icon_class = "danger"
        elif self.deadline == today:
            icon_class = "warning"
        else:
            icon_class = "success"

        col = f"""
            <span
                class='
                    d-flex
                    justify-content-between
                    align-items-center
                '
            >
                {ticket_id}
                <span title='{due_text}'>
                    <ion-icon
                        class="text-{icon_class}"
                        name="time-sharp"
                    >
                    </ion-icon>
                </span>
            </span>
        """
        return col

    def get_ticket_detail_url(self):
        """
        This method is used to get the ticket detail url
        """
        return reverse_lazy("ticket-detail", kwargs={"ticket_id": self.pk})

    def get_assigned_to(self):
        """
        This method is used to get the assigned to
        """
        return ", ".join(emp.get_full_name() for emp in self.assigned_to.all())

    @staticmethod
    def clean_tag_color(color):
        """
        Return a colour value that is safe to place in a style attribute

        Parameters:
            color (str): the colour stored on a tag

        Returns:
            str: the colour without a trailing semicolon, or a neutral grey when
            the stored value is not a plain hex, named or rgb colour
        """
        value = str(color or "").strip().rstrip(";").strip()
        if re.match(
            r"^(#[0-9a-fA-F]{3,8}|[a-zA-Z]{3,20}|rgba?\(\s*\d{1,3}\s*(?:,\s*\d{1,3}\s*){2}(?:,\s*[\d.]+\s*)?\))$",
            value,
        ):
            return value
        return "#6b7280"

    @staticmethod
    def get_tag_pill_style(color):
        """
        Build the background and text colour of a tag pill

        Parameters:
            color (str): the colour stored on a tag

        Returns:
            str: style declarations with the tag colour as the background and a
            light or dark text colour chosen for readability
        """
        color = Ticket.clean_tag_color(color)
        text = "#ffffff"
        hex_value = color.lstrip("#")
        if color.startswith("#") and len(hex_value) in (3, 6):
            if len(hex_value) == 3:
                hex_value = "".join(char * 2 for char in hex_value)
            red, green, blue = (int(hex_value[i : i + 2], 16) for i in (0, 2, 4))
            if (red * 299 + green * 587 + blue * 114) / 1000 > 160:
                text = "#1f2937"
        return f"background: {color}; color: {text};"

    def get_tags_col(self):
        """
        This method is used to get the tags column as coloured pills
        """
        tags = list(self.tags.all())
        if not tags:
            return ""
        pills = format_html_join(
            "",
            '<span style="display: inline-block; padding: 1px 10px; border-radius: 9999px; font-size: 12px; font-weight: 500; line-height: 1.5; white-space: nowrap; {}">{}</span>',
            ((self.get_tag_pill_style(tag.color), tag.title) for tag in tags),
        )
        return format_html(
            '<div style="display: flex; flex-wrap: wrap; gap: 4px;" title="{}">{}</div>',
            ", ".join(tag.title for tag in tags),
            pills,
        )

    def can_manage_priority(self):
        """
        Only managers and assignees may change the priority and deadline
        after the ticket is created.
        """
        request = getattr(_thread_locals, "request", None)
        user = getattr(request, "user", None)
        employee = getattr(user, "employee_get", None)

        if employee and holds_permission_on(user, "helpdesk.change_ticket", self):
            return True

        if self.pk and self.assigned_to.filter(pk=employee.pk).exists():
            return True

        if self.employee_id and self.employee_id.get_reporting_manager() == employee:
            return True

        from helpdesk.methods import manages_department_of

        return manages_department_of(employee, self)

    def get_priority_stars(self):
        """
        This method is used to get the priority stars
        """
        request = getattr(_thread_locals, "request", None)
        csrf_token = get_token(request)
        rating_inputs = ""
        checked_value = {"low": "1", "medium": "2", "high": "3"}.get(self.priority, "1")
        editable = self.can_manage_priority()

        for i in "321":
            checked = "checked" if i == checked_value else ""
            title = {"1": _("Low"), "2": _("Medium"), "3": _("High")}[i]

            rating_inputs += f"""
                <input type="radio" id="star{i}{self.id}" name="rating" class="rating-radio" value="{i}" {checked} {"" if editable else "disabled"} />
                <label for="star{i}{self.id}" title="{title}"></label>
            """

        # built only from ids, translated titles and the CSRF token, so it is trusted markup
        if not editable:
            return mark_safe(
                f"""
                <div class="d-flex">
                    <div class="oh-rate" style="pointer-events: none" onclick="event.stopPropagation()">
                        {rating_inputs}
                    </div>
                </div>
            """
            )

        html = f"""
            <form hx-swap="none" hx-post="{reverse_lazy('update-priority', kwargs = {'ticket_id' : self.id})}" method="post">
                <input type="hidden" name="csrfmiddlewaretoken" value="{csrf_token}">
                <div class="d-flex">
                    <div class="oh-rate" onclick="event.stopPropagation()">
                        {rating_inputs}
                    </div>
                    <button type="submit" hidden="true" onclick="event.stopPropagation()"></button>
                </div>
            </form>
        """
        return mark_safe(html)

    def row_colors(self):
        """
        This method is used to get the row colors
        """
        if self.status == "new":
            return "row-status--blue"
        elif self.status == "in_progress":
            return "row-status--orange"
        elif self.status == "on_hold":
            return "row-status--red"
        elif self.status == "resolved":
            return "row-status--yellowgreen"
        elif self.status == "canceled":
            return "row-status--gray"

    def ticket_action_col(self):
        """
        This method is used to get the ticket actions
        """
        request = getattr(_thread_locals, "request", None)
        tab_name = request.GET.get("ticket_tab", "my_tickets")
        claim_request = self.claimrequest_set.filter(
            employee_id=request.user.employee_get
        ).first()
        return render_template(
            "cbv/pipeline/pipeline_action_col.html",
            {"ticket": self, "tab": tab_name, "claim_request": claim_request},
        )

    def kanban_action_method(self):
        """
        This method is used to get the ticket kanban actions
        """
        request = getattr(_thread_locals, "request", None)
        tab_name = request.GET.get("ticket_tab", "my_tickets")
        claim_request = self.claimrequest_set.filter(
            employee_id=request.user.employee_get
        ).first()
        return render_template(
            "cbv/pipeline/kanban_action_method.html",
            {"ticket": self, "tab": tab_name, "claim_request": claim_request},
        )

    def get_status_col(self):
        """
        This method is used to get the status column
        """

        from helpdesk.methods import is_department_manager, status_options

        request = getattr(_thread_locals, "request", None)
        options = ""
        for status, name in status_options(request.user, self):
            selected = "selected" if status == self.status else ""
            options += f"""
                <option value="{status}" {selected}>
                    {name}
                </option>
            """

        col = self.get_status_display()
        if (
            request.user.employee_get == self.employee_id
            or holds_permission_on(request.user, "helpdesk.change_ticket", self)
            or request.user.employee_get in self.assigned_to.all()
            or is_department_manager(request, self)
        ):
            col = f"""
                <div onclick="event.stopPropagation()" >
                    <select
                        hx-post="{reverse_lazy('ticket-status-change', kwargs={'ticket_id': self.id})}"
                        name="status"
                        id="status"
                        hx-swap="none"
                        hx-on-htmx-after-request="$('#reloadMessagesButton').click();$(`#offboardingStageContainer{{instance.stage_id.pk}}`).find('.reload-record').click()"
                        name="status"
                        class="w-100"
                        style="
                            border: 1px solid hsl(213deg, 22%, 84%);
                            padding: 0.3rem 0.8rem 0.3rem 0.3rem;
                            border-radius: 0rem;
                        "
                    >
                        {options}
                    </select>
                </div>
            """
            return mark_safe(col)
        return col

    def __str__(self):
        return self.title

    def tracking(self):
        """
        This method is used to return the tracked history of the instance
        """
        return get_diff(self)


class ClaimRequest(HorillaModel):
    ticket_id = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    is_approved = models.BooleanField(default=False)
    is_rejected = models.BooleanField(default=False)
    objects = CompanyRowsManager(
        "ticket_id__employee_id__employee_work_info__company_id"
    )

    class Meta:
        unique_together = ("ticket_id", "employee_id")

    def __str__(self) -> str:
        return f"{self.ticket_id}|{self.employee_id}"

    def clean(self, *args, **kwargs):
        super().clean(*args, **kwargs)
        if not self.ticket_id:
            raise ValidationError({"ticket_id": _("This field is required.")})
        if not self.employee_id:
            raise ValidationError({"employee_id": _("This field is required.")})


class Comment(HorillaModel):
    comment = models.TextField(null=True, blank=True)
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="comment")
    employee_id = models.ForeignKey(
        Employee, on_delete=models.DO_NOTHING, related_name="employee_comment"
    )
    date = models.DateTimeField(auto_now_add=True)
    objects = CompanyRowsManager("ticket__employee_id__employee_work_info__company_id")

    def __str__(self):
        return self.comment


class Attachment(HorillaModel):
    file = models.FileField(upload_to=upload_path)
    description = models.CharField(max_length=100, blank=True, null=True)
    format = models.CharField(max_length=50, blank=True, null=True)
    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="ticket_attachment",
    )
    comment = models.ForeignKey(
        Comment,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="comment_attachment",
    )
    objects = CompanyRowsManager("ticket__employee_id__employee_work_info__company_id")

    def get_file_format(self):
        image_format = [".jpg", ".jpeg", ".png", ".svg"]
        audio_format = [".m4a", ".mp3"]
        file_extension = os.path.splitext(self.file.url)[1].lower()
        if file_extension in audio_format:
            self.format = "audio"
        elif file_extension in image_format:
            self.format = "image"
        else:
            self.format = "file"

    def save(self, *args, **kwargs):
        self.get_file_format()

        super().save(*args, **kwargs)

    def __str__(self):
        return os.path.basename(self.file.name)


class FAQCategory(HorillaModel):
    title = models.CharField(max_length=30)
    description = models.TextField(blank=True, null=True, max_length=255)
    company_id = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        editable=False,
        verbose_name=_("Company"),
        on_delete=models.CASCADE,
    )
    objects = HorillaCompanyManager()

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        from base.auth_backends import stamp_company_on_create

        stamp_company_on_create(self)
        super().save()

    class Meta:
        verbose_name = _("FAQ Category")
        verbose_name_plural = _("FAQ Categories")


class FAQ(HorillaModel):
    question = models.CharField(max_length=255)
    answer = models.TextField()
    tags = models.ManyToManyField(Tags, blank=True)
    category = models.ForeignKey(FAQCategory, on_delete=models.PROTECT)
    company_id = models.ForeignKey(
        Company, null=True, editable=False, on_delete=models.PROTECT
    )
    objects = HorillaCompanyManager()

    def __str__(self):
        return self.question

    def save(self, *args, **kwargs):
        from base.auth_backends import stamp_company_on_create

        stamp_company_on_create(self)
        super().save()

    class Meta:
        verbose_name = _("FAQ")
        verbose_name_plural = _("FAQs")
