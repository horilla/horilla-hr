import calendar
import logging
import math
import operator
import re
import threading
from datetime import date, datetime, timedelta

from dateutil.relativedelta import relativedelta
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import models, transaction
from django.db.models import ProtectedError, Q, Sum
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from base.horilla_company_manager import (
    AttachmentManager,
    CompanyRowsManager,
    HorillaCompanyManager,
)
from base.models import (
    Company,
    Department,
    JobPosition,
    MultipleApprovalCondition,
    clear_messages,
)
from employee.models import Employee, EmployeeWorkInformation
from horilla import horilla_middlewares
from horilla.horilla_middlewares import _thread_locals
from horilla.methods import get_horilla_model_class
from horilla.models import HorillaModel, NoPermissionModel, upload_path
from horilla.own_request import may_decide
from horilla_audit.methods import get_diff
from horilla_audit.models import HorillaAuditInfo, HorillaAuditLog
from horilla_views.cbv_methods import render_template
from leave.methods import (
    calculate_requested_days,
    due_available_leaves,
    effective_requested_days,
    excluded_leave_dates,
    leave_too_long,
)
from leave.threading import LeaveClashThread

logger = logging.getLogger(__name__)

operator_mapping = {
    "equal": operator.eq,
    "notequal": operator.ne,
    "lt": operator.lt,
    "gt": operator.gt,
    "le": operator.le,
    "ge": operator.ge,
    "icontains": operator.contains,
}
# Create your models here.
BREAKDOWN = [
    ("full_day", _("Full Day")),
    ("first_half", _("First Half")),
    ("second_half", _("Second Half")),
]
CHOICES = [("yes", "Yes"), ("no", "No")]

RESET_BASED = [
    ("yearly", _("Yearly")),
    ("monthly", _("Monthly")),
    ("weekly", _("Weekly")),
    ("custom", _("Custom")),
]
MONTHS = [
    ("1", _("Jan")),
    ("2", _("Feb")),
    ("3", _("Mar")),
    ("4", _("Apr")),
    ("5", _("May")),
    ("6", _("Jun")),
    ("7", _("Jul")),
    ("8", _("Aug")),
    ("9", _("Sep")),
    ("10", _("Oct")),
    ("11", _("Nov")),
    ("12", _("Dec")),
]

DAYS = [
    ("last day", _("Last Day")),
    ("1", "1st"),
    ("2", "2nd"),
    ("3", "3rd"),
    ("4", "4th"),
    ("5", "5th"),
    ("6", "6th"),
    ("7", "7th"),
    ("8", "8th"),
    ("9", "9th"),
    ("10", "10th"),
    ("11", "11th"),
    ("12", "12th"),
    ("13", "13th"),
    ("14", "14th"),
    ("15", "15th"),
    ("16", "16th"),
    ("17", "17th"),
    ("18", "18th"),
    ("19", "19th"),
    ("20", "20th"),
    ("21", "21th"),
    ("22", "22th"),
    ("23", "23th"),
    ("24", "24th"),
    ("25", "25th"),
    ("26", "26th"),
    ("27", "27th"),
    ("28", "28th"),
    ("29", "29th"),
    ("30", "30th"),
    ("31", "31th"),
]


TIME_PERIOD = [("day", _("Day")), ("month", _("Month")), ("year", _("Year"))]

PAYMENT = [("paid", _("Paid")), ("unpaid", _("Unpaid"))]

PAYMENT_TYPE = [
    ("paid", _("Paid")),
    ("unpaid", _("Unpaid")),
    ("custom", _("Custom")),
]

LEAVE_CONDITION_TYPE = [
    ("gender", _("Gender")),
    ("once_per_employment", _("Once Per Employment")),
    ("marital_status", _("Marital Status")),
    ("nationality", _("Nationality")),
    ("department", _("Department")),
    ("employment_type", _("Employment Type")),
    ("grade", _("Grade")),
    ("service_duration", _("Service Duration")),
]

CARRYFORWARD_TYPE = [
    ("no carryforward", _("No Carry Forward")),
    ("carryforward", _("Carry Forward (No Expiry)")),
    ("carryforward expire", _("Carry Forward with Expiry")),
]

CARRYFORWARD_EXPIRY_METHOD = [
    ("first_expiry_date", _("First Expiry Date")),
    ("assignment_date", _("Employee Assignment Date")),
]

ACCRUAL_PLAN = [("job_position", _("Job Position")), ("job_role", _("Job Role"))]


LEAVE_STATUS = (
    ("requested", _("Requested")),
    ("approved", _("Approved")),
    ("cancel_requested", _("Cancel Requested")),
    ("cancelled", _("Cancelled")),
    ("rejected", _("Rejected")),
)

# An approved leave stays in force (balance deducted, attendance marked, on
# the calendar) until its cancellation is approved, so "Cancel Requested"
# counts wherever "approved" does.
LEAVE_IN_EFFECT_STATUSES = ["approved", "cancel_requested"]

LEAVE_ALLOCATION_STATUS = (
    ("requested", _("Requested")),
    ("approved", _("Approved")),
    ("rejected", _("Rejected")),
)

WEEKS = [
    ("0", _("First Week")),
    ("1", _("Second Week")),
    ("2", _("Third Week")),
    ("3", _("Fourth Week")),
    ("4", _("Fifth Week")),
]


WEEK_DAYS = [
    ("0", _("Monday")),
    ("1", _("Tuesday")),
    ("2", _("Wednesday")),
    ("3", _("Thursday")),
    ("4", _("Friday")),
    ("5", _("Saturday")),
    ("6", _("Sunday")),
]


class LeaveTypeCondition(HorillaModel):
    """
    Configurable conditions that restrict leave type assignment to eligible employees.
    Mirrors the allowance condition pattern for consistency.
    """

    condition_type = models.CharField(
        max_length=50,
        choices=LEAVE_CONDITION_TYPE,
        verbose_name=_("Condition Type"),
    )
    value = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        verbose_name=_("Value"),
        help_text=_("Required for value-based conditions such as gender"),
    )

    objects = models.Manager()

    class Meta:
        ordering = ["-id"]
        verbose_name = _("Leave Type Condition")
        verbose_name_plural = _("Leave Type Conditions")

    def __str__(self):
        label = dict(LEAVE_CONDITION_TYPE).get(self.condition_type, self.condition_type)
        if self.value:
            return f"{label}: {self.value}"
        return str(label)

    def clean(self):
        super().clean()
        value_required_types = {
            "gender",
            "marital_status",
            "nationality",
            "department",
            "employment_type",
            "grade",
            "service_duration",
        }
        if self.condition_type in value_required_types and not self.value:
            raise ValidationError(
                {"value": _("A value is required for the selected condition type.")}
            )


RESET_RULE_FIELDS = (
    "reset",
    "reset_based",
    "reset_month",
    "reset_day",
    "reset_weekend",
    "custom_reset_days",
)


class LeaveType(HorillaModel):
    icon = models.ImageField(
        null=True, blank=True, upload_to=upload_path, verbose_name=_("Icon")
    )
    name = models.CharField(max_length=30, null=False, verbose_name=_("Name"))
    payment = models.CharField(
        max_length=30, choices=PAYMENT, default="unpaid", verbose_name=_("Paid")
    )
    count = models.FloatField(null=True, default=1)
    period_in = models.CharField(max_length=30, choices=TIME_PERIOD, default="day")
    limit_leave = models.BooleanField(default=True, verbose_name=_("Limit Leave Days"))
    total_days = models.FloatField(null=True, default=1)
    reset = models.BooleanField(default=False, verbose_name=_("Reset"))
    is_encashable = models.BooleanField(default=False, verbose_name=_("Encashable"))
    reset_based = models.CharField(
        max_length=30,
        choices=RESET_BASED,
        blank=True,
        null=True,
        verbose_name=_("Reset Period"),
    )
    reset_month = models.CharField(
        max_length=30, choices=MONTHS, blank=True, verbose_name=_("Reset Month")
    )
    reset_day = models.CharField(
        max_length=30, choices=DAYS, null=True, blank=True, verbose_name=_("Reset Day")
    )
    reset_weekend = models.CharField(
        max_length=10,
        null=True,
        blank=True,
        choices=WEEK_DAYS,
        verbose_name=_("Reset Weekday"),
    )
    custom_reset_days = models.FloatField(
        null=True, blank=True, help_text=_("Custom reset interval in days")
    )
    carryforward_type = models.CharField(
        max_length=30,
        choices=CARRYFORWARD_TYPE,
        default="no carryforward",
        verbose_name=_("Carryforward Type"),
    )
    carryforward_max = models.FloatField(
        null=True,
        blank=True,
        verbose_name=_("Carryforward Max"),
        help_text=_("Leave blank to carry forward without a maximum limit."),
    )
    carryforward_expire_in = models.IntegerField(
        null=True, blank=True, verbose_name=_("Carryforward Expire In")
    )
    carryforward_expire_period = models.CharField(
        max_length=30,
        choices=TIME_PERIOD,
        null=True,
        blank=True,
        verbose_name=_("Carryforward Expire Period"),
    )
    carryforward_expire_date = models.DateField(
        null=True, blank=True, verbose_name=_("Carryforward Expire Date")
    )
    carryforward_expiry_method = models.CharField(
        max_length=30,
        choices=CARRYFORWARD_EXPIRY_METHOD,
        default="first_expiry_date",
        verbose_name=_("Carryforward Expiry Method"),
    )
    require_approval = models.CharField(
        max_length=30,
        choices=CHOICES,
        null=True,
        blank=True,
        default="yes",
        verbose_name=_("Require Approval"),
    )
    require_attachment = models.CharField(
        max_length=30,
        choices=CHOICES,
        default="no",
        null=True,
        blank=True,
        verbose_name=_("Require Attachment"),
    )
    exclude_company_leave = models.CharField(
        max_length=30,
        choices=CHOICES,
        default="no",
        verbose_name=_("Exclude Company Weekoff"),
    )
    exclude_holiday = models.CharField(
        max_length=30, choices=CHOICES, default="no", verbose_name=_("Exclude Holidays")
    )
    is_compensatory_leave = models.BooleanField(default=False)
    company_id = models.ForeignKey(
        Company, null=True, blank=True, on_delete=models.PROTECT
    )
    payment_type = models.CharField(
        max_length=20,
        choices=PAYMENT_TYPE,
        null=True,
        blank=True,
        verbose_name=_("Payment Type"),
        help_text=_(
            "Specifies how leave days are paid: fully, half, unpaid, or custom percentage"
        ),
    )
    payment_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name=_("Payment Percentage"),
        help_text=_(
            "Percentage of salary paid during leave (0–100). Used only when Payment Type is Custom."
        ),
    )
    conditions = models.ManyToManyField(
        LeaveTypeCondition,
        blank=True,
        verbose_name=_("Conditions"),
        help_text=_(
            "Eligibility conditions evaluated before assigning this leave type to an employee"
        ),
    )
    objects = HorillaCompanyManager(related_company_field="company_id")

    class Meta:
        ordering = ["-id"]

    @classmethod
    def carryforward_in_use(cls):
        """
        True if any leave type carries leave forward, or any balance still
        holds carried-forward days. When neither is true, carryforward_days
        is always 0 and total_leave_days always equals available_days, so
        the balance screens leave both out.
        """
        return (
            cls.objects.exclude(carryforward_type="no carryforward").exists()
            or AvailableLeave.objects.filter(carryforward_days__gt=0).exists()
        )

    def get_avatar(self):
        """
        Method will retun the api to the avatar or path to the profile image
        """
        url = f"https://ui-avatars.com/api/?name={self.name}&background=random"
        if self.icon:
            full_filename = self.icon.name

            if default_storage.exists(full_filename):
                url = self.icon.url
        return url

    def leave_type_next_reset_date(self):
        today = datetime.now().date()

        if not self.reset:
            return None

        if self.reset_based == "custom":
            n = int(self.custom_reset_days or 1)
            return today + timedelta(days=n)

        def get_reset_day(month, day):
            return (
                calendar.monthrange(today.year, month)[1]
                if day == "last day"
                else int(day)
            )

        if self.reset_based == "yearly":

            if not self.reset_day:
                return None

            month, day = int(self.reset_month), get_reset_day(
                int(self.reset_month), self.reset_day
            )
            reset_date = datetime(
                today.year + (datetime(today.year, month, day).date() < today),
                month,
                day,
            ).date()

        elif self.reset_based == "monthly":

            if not self.reset_day:
                return None

            month = today.month
            reset_date = datetime(
                today.year, month, get_reset_day(month, self.reset_day)
            ).date()
            if reset_date < today:
                month = (month % 12) + 1
                year = today.year + (month == 1)
                reset_date = datetime(
                    year, month, get_reset_day(month, self.reset_day)
                ).date()

        elif self.reset_based == "weekly":
            # reset_weekend (not reset_day, which is day-of-month for
            # monthly/custom resets) holds the target weekday, already
            # "0"-"6" matching date.weekday()'s own Monday=0..Sunday=6
            # numbering -- no WEEK_DAYS choices lookup needed. Mirrors
            # set_reset_date()'s weekly branch, which already reads this
            # field correctly.
            target_weekday = int(self.reset_weekend)
            days_until_reset = (target_weekday - today.weekday()) % 7 or 7
            reset_date = today + timedelta(days=days_until_reset)

        else:
            reset_date = None

        return reset_date

    def _expiry_offset(self, multiplier=1):
        """
        The configured expiry duration (carryforward_expire_in, in
        carryforward_expire_period units) as a relativedelta scaled by
        `multiplier`. None if no positive duration is configured.
        """
        period = self.carryforward_expire_in
        if not period or period < 0:
            return None
        count = period * multiplier
        if self.carryforward_expire_period == "day":
            return relativedelta(days=count)
        if self.carryforward_expire_period == "month":
            return relativedelta(months=count)
        return relativedelta(years=count)

    def set_expired_date(self, assigned_date):
        offset = self._expiry_offset()
        if offset is None:
            return assigned_date
        return assigned_date + offset

    def assignment_expiry_date(self, assigned_date, today=None):
        """
        Employee Assignment Date method: the first expiry boundary after
        `today` (the assigned date itself when omitted, i.e. the very first
        expiry), where boundaries are assigned_date + n * duration.

        Each boundary is computed from the assigned date instead of
        chaining off the previous one, so month-end and leap-day anchors
        don't drift (Jan 31 + 1 month = Feb 28, but + 2 months = Mar 31).
        """
        if hasattr(assigned_date, "date") and callable(assigned_date.date):
            assigned_date = assigned_date.date()
        if hasattr(today, "date") and callable(today.date):
            today = today.date()
        today = today or assigned_date
        if self._expiry_offset() is None:
            return assigned_date
        n = 1
        expiry = assigned_date + self._expiry_offset(n)
        while expiry <= today:
            n += 1
            expiry = assigned_date + self._expiry_offset(n)
        return expiry

    def initial_expiry_date(self, assigned_date):
        """
        Expiry date a freshly assigned AvailableLeave starts with, or None
        if this leave type's carryforward never expires.
        """
        if self.carryforward_type != "carryforward expire":
            return None
        if self.carryforward_expiry_method == "assignment_date":
            return self.assignment_expiry_date(assigned_date)
        return self.carryforward_expire_date or assigned_date

    def capped_carryforward(self, days):
        """
        Return how many of ``days`` can be carried forward: all of them when
        no carryforward maximum is set.
        """
        if self.carryforward_max is None:
            return days
        return min(days, self.carryforward_max)

    def save(self, *args, **kwargs):
        from base.auth_backends import stamp_company_on_create

        stamp_company_on_create(self)

        # No maximum means unlimited carryforward and is stored as NULL, see
        # capped_carryforward(). Infinity, which was stored for it before,
        # is not valid JSON, so the audit log entry for the save failed.
        if self.carryforward_max is not None and math.isinf(self.carryforward_max):
            self.carryforward_max = None
        if self.pk and LeaveType.objects.get(id=self.pk).is_compensatory_leave:
            self.is_compensatory_leave = True

        previous_rule = None
        if self.pk:
            previous_rule = (
                LeaveType._base_manager.filter(pk=self.pk)
                .values(*RESET_RULE_FIELDS)
                .first()
            )

        previous_expire_date = None
        if self.pk:
            previous_expire_date = (
                LeaveType.objects.filter(pk=self.pk)
                .values_list("carryforward_expire_date", flat=True)
                .first()
            )

        uses_first_expiry_date = (
            self.carryforward_type == "carryforward expire"
            and self.carryforward_expiry_method == "first_expiry_date"
        )
        if uses_first_expiry_date:
            if not self.carryforward_expire_date:
                # created_at isn't populated yet on the very first save
                base_date = self.created_at or timezone.now()
                if hasattr(base_date, "date"):
                    base_date = base_date.date()
                self.carryforward_expire_date = self.set_expired_date(
                    assigned_date=base_date
                )
        else:
            # Per-employee dates (or no expiry at all): there is no shared
            # date to keep.
            self.carryforward_expire_date = None

        super().save()

        # A changed reset rule moves the next reset of the balances along with it.
        if (
            previous_rule
            and self.reset
            and any(
                previous_rule[name] != getattr(self, name) for name in RESET_RULE_FIELDS
            )
        ):
            self.resync_reset_dates()

        # An admin changing the shared first expiry date applies it to the
        # existing balances too, so every employee expires together.
        if (
            uses_first_expiry_date
            and previous_expire_date
            and previous_expire_date != self.carryforward_expire_date
        ):
            AvailableLeave.objects.filter(leave_type_id=self).update(
                expired_date=self.carryforward_expire_date
            )

    def resync_reset_dates(self, today=None):
        """
        Point the next reset of every balance of this type at the type's own schedule.

        A balance keeps its next reset date, so one assigned before the schedule was changed would keep resetting
        on the old dates. A balance whose reset is already due is left for the scheduler to apply first.
        Returns how many balances moved.
        """
        today = today or timezone.localdate()
        moved = 0
        # A balance brought forward at an approval has already had the resets up to its leave.
        ahead = LeaveRequest._base_manager.filter(
            leave_type_id=self,
            status__in=["approved", "cancel_requested"],
            provided_cycle__gt=today,
        ).values_list("employee_id", flat=True)
        balances = (
            AvailableLeave._base_manager.filter(leave_type_id=self)
            .filter(Q(reset_date__isnull=True) | Q(reset_date__gt=today))
            .exclude(employee_id__in=list(ahead))
        )
        for balance in balances:
            balance.leave_type_id = self
            try:
                following = balance.set_reset_date(
                    assigned_date=today, available_leave=balance
                )
            except (TypeError, ValueError):  # a schedule missing its month or day
                continue
            if following != balance.reset_date:
                AvailableLeave._base_manager.filter(pk=balance.pk).update(
                    reset_date=following
                )
                moved += 1
        return moved

    def __str__(self):
        return self.name

    def leave_list_actions(self):
        """
        actions for list view
        """

        return render_template(
            path="cbv/leave_types/leave_type_list_actions.html",
            context={"instance": self},
        )

    def has_due_resets(self):
        """
        Whether this type resets and any of its balances has a reset or expiry already due.
        """
        return bool(self.reset) and due_available_leaves(self).exists()

    def due_reset_count(self):
        """
        Number of this type's balances with a reset or expiry already due.
        """
        return due_available_leaves(self).count() if self.reset else 0

    def leave_detail_reset(self):
        """
        reset col in detail view
        """
        return render_template(
            path="cbv/leave_types/leave_detail_reset.html", context={"instance": self}
        )

    def leave_detail_carryforward(self):
        """
        carryforward col in detail view
        """
        return render_template(
            path="cbv/leave_types/leave_detail_carryforward.html",
            context={"instance": self},
        )

    def get_create_url(self):
        """
        This method to get create url
        """

        url = reverse_lazy("type-creation")
        return url

    def get_assign_url(self):
        """
        This method to get assign url
        """

        url = reverse_lazy("assign-one", kwargs={"pk": self.pk})
        return url

    def get_update_url(self):
        """
        for to get update url
        """

        url = reverse_lazy("type-update", kwargs={"id": self.pk})
        return url

    def get_delete_url(self):
        """
        This method to get delete url
        """
        url = reverse_lazy("generic-delete")

        return url

    # def get_delete_url(self):
    #     """
    #     for to get delete url
    #     """

    #     url = reverse_lazy("type-delete", kwargs={"obj_id": self.pk})
    #     message = "Are you sure you want to delete this leave type?"
    #     return f"'{url}'" + "," + f"'{message}'"

    def leave_detail_view(self):
        """
        detail view
        """

        url = reverse("leave-type-detail-view", kwargs={"pk": self.pk})
        return url

    def encashable(self):
        return _("Yes") if self.is_encashable else _("No")

    def approval_display(self):
        yes = str(_("Yes"))
        no = str(_("No"))
        if self.require_approval == "yes":
            return format_html('<span class="oh-badge oh-badge--info">{}</span>', yes)
        return format_html('<span class="oh-badge oh-badge--secondary">{}</span>', no)

    def carryforward_display(self):
        return dict(CARRYFORWARD_TYPE).get(self.carryforward_type, "—")

    def detail_view_actions(self):
        """
        detail view actions
        """
        return render_template(
            path="cbv/leave_types/detail_actions.html", context={"instance": self}
        )

    def get_payment_percentage(self):
        """
        Returns the effective payment percentage (0–100) based on payment_type.
        Falls back to legacy payment field for backward compatibility.
        """
        if self.payment_type:
            mapping = {"paid": 100.0, "unpaid": 0.0}
            if self.payment_type == "custom":
                return float(self.payment_percentage or 0)
            return mapping.get(self.payment_type, 0.0)
        # backward-compat: legacy paid/unpaid values
        return 100.0 if self.payment == "paid" else 0.0

    def payment_type_display(self):
        """
        Human-readable payment description; the percentage is shown only
        for Custom, so Paid and Unpaid read the same as legacy leave types.
        """
        if self.payment_type:
            label = dict(PAYMENT_TYPE).get(self.payment_type, self.payment_type)
            if self.payment_type == "custom":
                return f"{label} ({self.get_payment_percentage():.0f}%)"
            return label
        return dict(PAYMENT).get(self.payment, self.payment)

    def conditions_display(self):
        """
        Renders configured conditions as a template column for the detail view.
        """
        return render_template(
            path="cbv/leave_types/conditions_display.html",
            context={"instance": self},
        )

    def clean(self, *args, **kwargs):
        super().clean(self)
        if self.is_compensatory_leave:
            if (
                LeaveType.objects.filter(is_compensatory_leave=True)
                .exclude(pk=self.pk)
                .exists()
            ):
                raise ValidationError(
                    {"name": _("Compensatory Leave Request already exists.")}
                )
        if self.payment_type == "custom":
            if self.payment_percentage is None:
                raise ValidationError(
                    {
                        "payment_percentage": _(
                            "Payment percentage is required for Custom payment type."
                        )
                    }
                )
            if not (0 <= self.payment_percentage <= 100):
                raise ValidationError(
                    {
                        "payment_percentage": _(
                            "Payment percentage must be between 0 and 100."
                        )
                    }
                )
        elif self.payment_type and self.payment_type != "custom":
            self.payment_percentage = None


class AvailableLeave(HorillaModel):
    employee_id = models.ForeignKey(
        Employee,
        on_delete=models.CASCADE,
        related_name="available_leave",
        verbose_name=_("Employee"),
    )
    leave_type_id = models.ForeignKey(
        LeaveType,
        on_delete=models.PROTECT,
        related_name="employee_available_leave",
        blank=True,
        null=True,
        verbose_name=_("Leave type"),
    )
    available_days = models.FloatField(default=0, verbose_name=_("Available Days"))
    carryforward_days = models.FloatField(
        default=0, verbose_name=_("Carryforward Days")
    )
    total_leave_days = models.FloatField(default=0, verbose_name=_("Total Leave Days"))
    assigned_date = models.DateField(
        default=timezone.now, verbose_name=_("Assigned Date")
    )
    reset_date = models.DateField(
        blank=True, null=True, verbose_name=_("Leave Reset Date")
    )
    expired_date = models.DateField(
        blank=True, null=True, verbose_name=_("CarryForward Expired Date")
    )
    objects = HorillaCompanyManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )
    history = HorillaAuditLog(
        related_name="history_set",
        bases=[
            HorillaAuditInfo,
        ],
    )

    # Read by DynamicBulkUpdateForm.save(). A bulk update is otherwise one SQL
    # UPDATE, which skips save(): total_leave_days kept the old figure and no
    # history row was written, so the change was missing from the leave
    # ledger (build_ledger) and the audit log.
    bulk_update_with_save = True

    class Meta:
        unique_together = ("leave_type_id", "employee_id")

    def __str__(self):
        return f"{self.employee_id} | {self.leave_type_id}"

    def assigned_leave_actions(self):
        """
        method for edit and delete actions coloumn
        """
        return render_template(
            path="cbv/assigned_leave/assigned_leave_actions.html",
            context={"instance": self},
        )

    def assigned_leave_detail_actions(self):
        """
        method for detail view edit and delete actions
        """
        return render_template(
            path="cbv/assigned_leave/assigned_leave_detail_actions.html",
            context={"instance": self},
        )

    def assigned_leave_detail_view(self):
        """
        detail view
        """
        url = reverse("available-leave-single-view", kwargs={"pk": self.pk})
        return url

    def assigned_leave_detail_name_subtitle(self):
        """
        Return subtitle containing both name and emp id.
        """
        return f"{self.employee_id}"

    def assigned_leave_detail_postion_subtitle(self):
        """
        Return subtitle containing both department and job position information.
        """
        return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

    def available_days_display(self):
        """
        Available days, or "No Limit" for a leave type without a limit (its
        balance is stored as a large placeholder number).
        """
        if self.leave_type_id.limit_leave:
            return self.available_days
        return _("No Limit")

    def total_leave_days_display(self):
        """
        Total leave days, or "No Limit" for a leave type without a limit.
        """
        if self.leave_type_id.limit_leave:
            return self.total_leave_days
        return _("No Limit")

    def forcasted_leaves(self, date):
        if isinstance(date, str):
            date = datetime.strptime(date, "%Y-%m-%d").date()
        next_reset_date = self.leave_type_id.leave_type_next_reset_date()
        if next_reset_date and next_reset_date <= date:
            return self.leave_type_id.total_days

        return 0

    # Resetting carryforward days

    def update_carryforward(self):
        if self.leave_type_id.carryforward_type != "no carryforward":
            self.carryforward_days = self.leave_type_id.capped_carryforward(
                self.total_leave_days
            )
        else:
            # Otherwise a stale carryforward_days value (e.g. left over
            # from before the policy was switched to "no carryforward")
            # would survive every future reset -- same "no carryforward"
            # semantics already used for balance validation, see the local
            # (non-persisted) computation in LeaveRequest's clean().
            self.carryforward_days = 0
        self.available_days = self.leave_type_id.total_days

    # Setting the reset date for carryforward leaves

    def set_reset_date(self, assigned_date, available_leave):
        if available_leave.leave_type_id.reset_based == "monthly":
            reset_day = available_leave.leave_type_id.reset_day
            if reset_day == "last day":
                temp_date = assigned_date + relativedelta(months=0, day=31)
                if assigned_date < temp_date:
                    reset_date = temp_date
                else:
                    reset_date = assigned_date + relativedelta(months=1, day=31)

            else:
                temp_date = assigned_date + relativedelta(months=0, day=int(reset_day))
                if assigned_date < temp_date:
                    reset_date = temp_date
                else:
                    reset_date = assigned_date + relativedelta(
                        months=1, day=int(reset_day)
                    )

        elif available_leave.leave_type_id.reset_based == "weekly":
            temp = 7 - (
                assigned_date.isoweekday()
                - int(available_leave.leave_type_id.reset_weekend)
                - 1
            )
            if temp != 7:
                reset_date = assigned_date + relativedelta(days=(temp % 7))
            else:
                reset_date = assigned_date + relativedelta(days=7)
        elif available_leave.leave_type_id.reset_based == "custom":
            n = int(available_leave.leave_type_id.custom_reset_days or 1)
            reset_date = assigned_date + timedelta(days=n)
        else:
            reset_month = int(available_leave.leave_type_id.reset_month)
            reset_day = available_leave.leave_type_id.reset_day

            if reset_day == "last day":
                temp_date = assigned_date + relativedelta(
                    years=0, month=reset_month, day=31
                )
                if assigned_date < temp_date:
                    reset_date = temp_date
                else:
                    reset_date = assigned_date + relativedelta(
                        years=1, month=reset_month, day=31
                    )
            else:
                temp_date = assigned_date + relativedelta(
                    years=0, month=reset_month, day=int(reset_day)
                )
                if assigned_date < temp_date:
                    reset_date = temp_date
                else:
                    # nth_day = int(reset_day)
                    reset_date = assigned_date + relativedelta(
                        years=1, month=reset_month, day=int(reset_day)
                    )

        return reset_date

    def leave_taken(self):
        leave_taken = LeaveRequest.objects.filter(
            leave_type_id=self.leave_type_id,
            employee_id=self.employee_id,
            start_date__gte=self.assigned_date,  # Considering leaves taken after assigned date
            status__in=["approved", "cancel_requested"],
        ).aggregate(total_sum=Sum("requested_days"))

        return leave_taken["total_sum"] if leave_taken["total_sum"] else 0

    def build_ledger(self):
        """
        Chronological running-balance ledger combining this AvailableLeave's
        own history (assignment, reset, carryforward expiry, manual edits,
        and any approval that itself decremented available_days/
        carryforward_days -- every one of them ends in a `.save()`, so
        every real balance change already has a history row) with every
        approved LeaveRequest taken against it.

        A given approved LeaveRequest is represented exactly once: if its
        approval already shows up as a matching negative delta in this
        history (matched by date -- see approved_by_date below), that
        delta's row is labeled from the request instead of a generic
        "Balance updated", and the request is *not* added again (adding it
        separately would double-count the same deduction, since some
        approval code paths -- LeaveRequest.no_approval(), the
        compensatory-leave paths -- already decrement the balance and
        save() before this method ever runs). If the approval never
        touched this AvailableLeave's own fields at all (a LeaveRequest
        created/approved through some other path -- bulk import, admin
        edit, demo fixtures -- that never called those methods), it gets
        its own debit row instead, dated by when it was actually approved,
        so it isn't silently invisible just because the balance field
        itself was never adjusted. In that case the running balance will
        not equal the live available_days + carryforward_days -- that's
        the underlying data being genuinely inconsistent (approved leave
        that was never deducted), not a bug in this method.

        Returns a list of dicts: {date, label, credit, debit, balance},
        newest first (matching how the ledger sidebar displays it).
        """
        from leave.services import (
            PROVIDED_EXPIRY,
            PROVIDED_RESET,
            PROVIDED_TAKEN,
            PROVIDED_UNDONE,
        )

        history_rows = []
        for row in self.history.order_by("history_date", "history_id"):
            reason = row.history_change_reason or ""
            if reason.startswith(PROVIDED_UNDONE):
                # An approval that was undone (the balance went back to how it was): the resets it brought
                # forward, its leave row and this row cancel out, so none of them is listed.
                if history_rows and (
                    history_rows[-1].history_change_reason or ""
                ).startswith(PROVIDED_TAKEN):
                    history_rows.pop()
                while history_rows and (
                    history_rows[-1].history_change_reason or ""
                ).startswith((PROVIDED_RESET, PROVIDED_EXPIRY)):
                    history_rows.pop()
                continue
            history_rows.append(row)
        if not history_rows:
            return []

        def as_date(value):
            # Datetimes here are tz-aware UTC: history_date always, and
            # assigned_date until the instance round-trips through the DB
            # (its default is timezone.now). .date() on those gives the UTC
            # day -- a day behind the user's calendar for UTC+ zones until
            # UTC midnight -- so convert to TIME_ZONE first.
            if isinstance(value, datetime):
                return (
                    timezone.localdate(value)
                    if timezone.is_aware(value)
                    else value.date()
                )
            return value

        def reason_source(history_row):
            """
            Who applied a reset/expiry row: ("manual", name) or ("scheduler", None).
            """
            if not history_row.history_change_reason:
                return None, None
            user = history_row.history_user
            if not user:
                return "scheduler", None
            employee = getattr(user, "employee_get", None)
            name = employee.get_full_name() if employee else user.get_username()
            return "manual", name

        # For labeling debits only (see docstring). Keyed by the date the
        # request's OWN history shows it actually became "approved" -- not
        # start_date, since a leave is very commonly approved on a
        # different day than the leave itself falls on (e.g. approved
        # today for a request starting next week). The approval save() and
        # this AvailableLeave's own save() happen together, so their dates
        # line up; start_date and the save date generally do not.
        approved_by_date = {}
        for request in LeaveRequest.objects.filter(
            leave_type_id=self.leave_type_id,
            employee_id=self.employee_id,
            start_date__gte=self.assigned_date,
            status__in=["approved", "cancel_requested"],
            provided_cycle__isnull=True,  # brought forward at approval: its own "Forecasted leave taken" row
        ):
            approved_snapshot = (
                request.history.filter(status="approved")
                .order_by("history_date")
                .first()
            )
            approval_date = (
                as_date(approved_snapshot.history_date)
                if approved_snapshot
                else request.start_date
            )
            approved_by_date.setdefault(approval_date, []).append(request)

        # Leaves approved ahead of their cycle (the balance was brought forward to it), oldest first.
        applied_bookings = list(
            LeaveRequest._base_manager.filter(
                leave_type_id=self.leave_type_id,
                employee_id=self.employee_id,
                provided_cycle__isnull=False,
            ).order_by("provided_cycle", "start_date", "pk")
        )

        entries = []
        first = history_rows[0]
        # Split out any starting carryforward as its own row instead of
        # lumping it into "Initial assignment" -- otherwise, for an
        # AvailableLeave created with a pre-existing carryforward balance
        # (e.g. imported from an older system, or backdated data), that
        # portion is invisible; every later change already gets its own
        # distinctly-labeled row, so the opening balance should too.
        opening_available = round(first.available_days or 0, 2)
        opening_carryforward = round(first.carryforward_days or 0, 2)
        if opening_available:
            entries.append(
                {
                    "date": as_date(self.assigned_date),
                    "label": _("Initial assignment"),
                    "kind": "allocation",
                    "credit": opening_available,
                    "debit": 0,
                    "carryforward_amount": 0,
                }
            )
        if opening_carryforward:
            entries.append(
                {
                    "date": as_date(self.assigned_date),
                    "label": _("Initial carryforward"),
                    "kind": "carryforward",
                    "credit": opening_carryforward,
                    "debit": 0,
                    "carryforward_amount": 0,
                }
            )
        for previous, current in zip(history_rows, history_rows[1:]):
            # Round before comparing to zero and before display -- adding
            # two independently-stored floats (e.g. 3.9 + 2.7) routinely
            # reintroduces binary floating-point noise past the 2nd
            # decimal (6.6 becomes 6.6000000000000005), which would both
            # show ugly long decimals AND, worse, create a spurious
            # near-zero "phantom" row if left unrounded before this check.
            delta = round(
                ((current.available_days or 0) + (current.carryforward_days or 0))
                - ((previous.available_days or 0) + (previous.carryforward_days or 0)),
                2,
            )
            kind = self._ledger_kind(current.history_change_reason)
            available_before = round(previous.available_days or 0, 2)
            available_after = round(current.available_days or 0, 2)
            carryforward_before = round(previous.carryforward_days or 0, 2)
            carryforward_after = round(current.carryforward_days or 0, 2)
            # A reset/expiry always belongs in the ledger, even when the two
            # buckets moved in opposite directions and netted to zero.
            if delta == 0 and not (
                kind in ("reset", "carryforward_expired")
                and (
                    available_before != available_after
                    or carryforward_before != carryforward_after
                )
            ):
                continue
            reason = current.history_change_reason or ""
            provided_on = provided_date(
                reason
            )  # a reset, expiry or leave brought forward at approval
            entry_date = provided_on or as_date(current.history_date)
            source, by = (None, None) if provided_on else reason_source(current)
            provided_label = None
            if provided_on and kind == "reset":
                provided_label = _("Leave Reset")
            elif provided_on and kind == "carryforward_expired":
                provided_label = _("Carryforward Expired")
            elif provided_on and reason.startswith("Forecasted leave refunded"):
                kind = "refund"
                provided_label = _("Leave Refunded")
            breakdown = {
                "available_before": available_before,
                "available_after": available_after,
                "carryforward_before": carryforward_before,
                "carryforward_after": carryforward_after,
            }
            if kind == "reset":
                # What the reset carried over into the new period.
                breakdown["carried_forward"] = carryforward_after
            elif kind == "carryforward_expired":
                breakdown["expired_amount"] = carryforward_before
            if delta >= 0:
                entries.append(
                    {
                        **breakdown,
                        "kind": kind if kind != "other" else "allocation",
                        "date": entry_date,
                        "label": provided_label
                        or (
                            _(current.history_change_reason)
                            if current.history_change_reason
                            else _("Balance updated")
                        ),
                        "provided": bool(provided_label),
                        "credit": delta,
                        "debit": 0,
                        "carryforward_amount": 0,
                        "source": source,
                        "by": by,
                    }
                )
            else:
                label = provided_label or (
                    _(current.history_change_reason)
                    if current.history_change_reason
                    else None
                )
                carryforward_amount = 0
                if reason.startswith("Forecasted leave taken"):
                    # The leave charged to that cycle: the one whose days match, else the first. A leave
                    # cancelled since has its days zeroed, so the cycle is what identifies it.
                    same_cycle = [
                        r for r in applied_bookings if r.provided_cycle == provided_on
                    ]
                    booking = next(
                        (
                            r
                            for r in same_cycle
                            if round(
                                r.approved_available_days
                                + r.approved_carryforward_days,
                                2,
                            )
                            == -delta
                        ),
                        same_cycle[0] if same_cycle else None,
                    )
                    if booking:
                        applied_bookings.remove(booking)
                        label = _("Leave taken (%(start)s - %(end)s)") % {
                            "start": booking.start_date,
                            "end": booking.end_date or booking.start_date,
                        }
                        carryforward_amount = round(
                            booking.approved_carryforward_days or 0, 2
                        )
                    else:
                        label = _("Leave taken")
                if not label:
                    matches = approved_by_date.get(entry_date)
                    if matches:
                        request = matches.pop(0)
                        label = _("Leave taken (%(start)s - %(end)s)") % {
                            "start": request.start_date,
                            "end": request.end_date or request.start_date,
                        }
                        carryforward_amount = round(
                            request.approved_carryforward_days or 0, 2
                        )
                    else:
                        label = _("Balance updated")
                entries.append(
                    {
                        **breakdown,
                        "kind": kind if kind != "other" else "taken",
                        "provided": bool(provided_label)
                        or reason.startswith("Forecasted leave taken"),
                        "date": entry_date,
                        "label": label,
                        "credit": 0,
                        "debit": -delta,
                        "carryforward_amount": carryforward_amount,
                        "source": source,
                        "by": by,
                    }
                )

        # Any request left in approved_by_date was never claimed above --
        # its approval never actually decremented available_days/
        # carryforward_days (see docstring), so it would otherwise be
        # completely invisible here despite being "taken". Give it its own
        # row rather than silently dropping it.
        for unclaimed_requests in approved_by_date.values():
            for request in unclaimed_requests:
                entries.append(
                    {
                        "kind": "taken",
                        "date": request.start_date,
                        "label": _("Leave taken (%(start)s - %(end)s)")
                        % {
                            "start": request.start_date,
                            "end": request.end_date or request.start_date,
                        },
                        "credit": 0,
                        "debit": round(request.requested_days or 0, 2),
                        "carryforward_amount": round(
                            request.approved_carryforward_days or 0, 2
                        ),
                    }
                )

        # Unclaimed-request rows appended above aren't necessarily in
        # order relative to the history-derived rows already collected --
        # re-sort chronologically (stable, so same-day ties keep the order
        # they were appended in) before accumulating the running balance.
        entries.sort(key=lambda entry: entry["date"])

        balance = 0
        ledger = []
        for entry in entries:
            balance = round(balance + entry["credit"] - entry["debit"], 2)
            ledger.append({**entry, "balance": balance})
        # The running balance must be accumulated oldest-to-newest (each
        # row depends on the one before it) -- reverse only the final,
        # already-computed list so callers see newest first.
        ledger.reverse()
        return ledger

    @staticmethod
    def _ledger_kind(change_reason):
        """
        Category of a history row, from the reason the reset/expiry code
        stamps on it ("Leave reset[ manually]", "Carryforward expired[ manually]").
        """
        reason = (change_reason or "").lower()
        if reason.startswith("leave reset"):
            return "reset"
        if reason.startswith("carryforward expired"):
            return "carryforward_expired"
        return "other"

    def forecast_carryforward_expiry(self):
        """
        Upcoming expiry of this balance's carryforward -- {date, amount} --
        or None if the leave type's carryforward never expires. The amount
        is 0 when nothing is currently carried forward.
        """
        if (
            self.leave_type_id.carryforward_type != "carryforward expire"
            or not self.expired_date
        ):
            return None
        expired_date = self.expired_date
        if hasattr(expired_date, "date") and callable(expired_date.date):
            expired_date = expired_date.date()
        return {"date": expired_date, "amount": round(self.carryforward_days or 0, 2)}

    def forecast_next_reset(self):
        """
        Preview of the next reset, if one is scheduled -- computed the
        same way update_carryforward() would, but without saving anything
        or waiting for the scheduler to actually run it. Returns None if
        this leave type doesn't reset, or no reset_date is set.
        """
        if not self.leave_type_id.reset or not self.reset_date:
            return None

        current_total = round(
            (self.available_days or 0) + (self.carryforward_days or 0), 2
        )
        if self.leave_type_id.carryforward_type != "no carryforward":
            forecasted_carryforward = self.leave_type_id.capped_carryforward(
                current_total
            )
        else:
            forecasted_carryforward = 0
        forecasted_available = self.leave_type_id.total_days or 0
        forecasted_total = round(forecasted_available + forecasted_carryforward, 2)

        reset_date = self.reset_date
        if hasattr(reset_date, "date") and callable(reset_date.date):
            # Same DateField-holding-a-raw-datetime quirk as assigned_date
            # in build_ledger() -- reset_date is auto-computed at save()
            # time and can still be a full datetime in memory until the
            # instance round-trips through the DB.
            reset_date = reset_date.date()

        return {
            "date": reset_date,
            "credit": round(forecasted_total - current_total, 2),
            "balance": forecasted_total,
        }

    def provided_ahead_days(self):
        """Days of approved leaves charged to cycles that have not started yet (the balance was brought forward)."""
        today = timezone.localdate()
        return round(
            sum(
                (approved_available or 0) + (approved_carryforward or 0)
                for approved_available, approved_carryforward in LeaveRequest._base_manager.filter(
                    employee_id=self.employee_id_id,
                    leave_type_id=self.leave_type_id_id,
                    status__in=["approved", "cancel_requested"],
                    provided_cycle__gt=today,
                ).values_list(
                    "approved_available_days", "approved_carryforward_days"
                )
            ),
            2,
        )

    def is_reset_due(self, today_date=None):
        """
        Whether this balance's reset or carryforward expiry date has already passed.
        """
        if not self.leave_type_id.reset:
            return False
        today_date = today_date or timezone.localdate()
        return bool(
            (self.reset_date and self.reset_date <= today_date)
            or (self.expired_date and self.expired_date <= today_date)
        )

    # Setting the expiration date for carryforward leaves
    def set_expired_date(self, available_leave, assigned_date):
        expired_date = available_leave.leave_type_id.set_expired_date(assigned_date)
        available_leave.carryforward_days = 0
        available_leave.available_days = available_leave.leave_type_id.total_days
        return expired_date

    def next_expiry_date(self, today):
        """
        The expiry date to move to once the current one has passed, per the
        leave type's expiry method.
        """
        leave_type = self.leave_type_id
        if leave_type.carryforward_expiry_method == "assignment_date":
            return leave_type.assignment_expiry_date(self.assigned_date, today)
        shared = leave_type.carryforward_expire_date
        if shared and shared > today:
            return shared
        return leave_type.set_expired_date(today)

    def expire_carryforward(self, today, reason="Carryforward expired"):
        """
        Expire this balance's carryforward if its expiry date has been
        reached. Returns True if it did anything.

        Idempotent: the expiry date moves past `today` in the same save,
        so the balance can't be deducted a second time on a later run.
        """
        if (
            self.leave_type_id.carryforward_type != "carryforward expire"
            or not self.expired_date
            or self.expired_date > today
        ):
            return False
        new_expired_date = self.next_expiry_date(today)
        self.carryforward_days = 0
        self.available_days = self.leave_type_id.total_days
        self.expired_date = new_expired_date
        self._change_reason = reason
        self.save()
        return True

    def pre_save_processing(self):
        """
        Reusable method to compute fields normally set in save().
        """
        # Logic for reset_date
        if self.reset_date is None and self.leave_type_id.reset:
            self.reset_date = self.set_reset_date(
                assigned_date=self.assigned_date, available_leave=self
            )

        # Logic for expired_date. Only seeded when empty: a date that was
        # already calculated (per employee, or by the scheduler) is kept.
        if self.expired_date is None:
            self.expired_date = self.leave_type_id.initial_expiry_date(
                self.assigned_date
            )

        # Compute total_leave_days and ensure carryforward_days >= 0
        self.total_leave_days = round(
            max(self.available_days + self.carryforward_days, 0), 3
        )
        self.carryforward_days = round(max(self.carryforward_days, 0), 3)

    def save(self, *args, **kwargs):
        steps = self.__dict__.pop("_provided_steps", None)
        if steps:
            # Resets brought forward at an approval (see services.provide_resets): one history row each, then the
            # balance goes on to be saved as it is now.
            final = (
                self.available_days,
                self.carryforward_days,
                getattr(self, "_change_reason", None),
            )
            for step in steps:
                self.available_days = step["available"]
                self.carryforward_days = step["carryforward"]
                self._change_reason = step["reason"]
                self.pre_save_processing()
                super().save()
            self.available_days, self.carryforward_days, self._change_reason = final
            if self._change_reason is None:
                del self._change_reason
        self.pre_save_processing()
        super().save(*args, **kwargs)


PROVIDED_REASON = re.compile(
    r"^(?:Leave reset provided|Carryforward expired provided|Forecasted leave taken|Forecasted leave refunded)"
    r": (\d{4}-\d{2}-\d{2})$"
)


def provided_date(reason):
    """The reset date a history row's reason names when it was brought forward at an approval, or ``None``."""
    found = PROVIDED_REASON.match(reason or "")
    return datetime.strptime(found.group(1), "%Y-%m-%d").date() if found else None


def restrict_leaves(restri):

    restricted_dates = []
    restricted_days = RestrictLeave.objects.filter(id=restri)
    for i in restricted_days:
        restrict_start_date = i.start_date
        restrict_end_date = i.end_date
        total_days = restrict_end_date - restrict_start_date
        for i in range(total_days.days + 1):
            date = restrict_start_date + timedelta(i)
            restricted_dates.append(date)
    return restricted_dates


def leave_requested_dates(start_date, end_date):
    """
    Returns a list of dates from the start date to the end date.
    """
    if end_date is None:
        end_date = start_date
    return [start_date + timedelta(i) for i in range((end_date - start_date).days + 1)]


def cal_effective_requested_days(
    start_date,
    end_date,
    leave_type_id,
    requested_days,
    employee=None,
    start_date_breakdown="full_day",
    end_date_breakdown="full_day",
):
    """
    The requested leave days less the holidays and week-offs the leave type excludes.

    Parameters:
        start_date: first date of the leave.
        end_date: last date of the leave, or None for a single day.
        leave_type_id: the LeaveType; its exclude_holiday and exclude_company_leave decide.
        requested_days: the days requested before any exclusion.
        employee: an Employee instance or id, or None for the company-wide days off.
        start_date_breakdown: "full_day" or a half day, for the first date.
        end_date_breakdown: "full_day" or a half day, for the last date.

    Returns:
        the requested days less one day for each excluded date, or half a day for an
        excluded first or last date that is a half day.
    """
    last_date = end_date or start_date
    for leave_date in excluded_leave_dates(
        employee, start_date, last_date, leave_type_id
    ):
        half = (leave_date == start_date and start_date_breakdown != "full_day") or (
            leave_date == last_date and end_date_breakdown != "full_day"
        )
        requested_days -= 0.5 if half else 1
    return requested_days


class LeaveRequest(HorillaModel):
    employee_id = models.ForeignKey(
        Employee, on_delete=models.CASCADE, verbose_name=_("Employee")
    )
    leave_type_id = models.ForeignKey(
        LeaveType, on_delete=models.PROTECT, verbose_name=_("Leave Type")
    )
    start_date = models.DateField(null=False, verbose_name=_("Start Date"))
    start_date_breakdown = models.CharField(
        max_length=30,
        choices=BREAKDOWN,
        default="full_day",
        verbose_name=_("Start Date Breakdown"),
    )
    end_date = models.DateField(null=True, blank=True, verbose_name=_("End Date"))
    end_date_breakdown = models.CharField(
        max_length=30,
        choices=BREAKDOWN,
        default="full_day",
        verbose_name=_("End Date Breakdown"),
    )
    requested_days = models.FloatField(
        blank=True, null=True, verbose_name=_("Requested Days")
    )
    leave_clashes_count = models.IntegerField(
        default=0, verbose_name=_("Leave Clashes Count")
    )
    description = models.TextField(verbose_name=_("Description"))
    attachment = models.FileField(
        null=True,
        blank=True,
        upload_to=upload_path,
        verbose_name=_("Attachment"),
    )
    status = models.CharField(
        max_length=30,
        choices=LEAVE_STATUS,
        default="requested",
        verbose_name=_("Status"),
    )
    cancellation_requested = models.BooleanField(
        default=False,
        editable=False,
        verbose_name=_("Cancellation Requested"),
        help_text=_(
            "Set once the employee has asked to cancel this approved leave. "
            "It stays set if the request is rejected, so it can't be asked twice."
        ),
    )
    requested_date = models.DateField(
        default=timezone.now, verbose_name=_("Created Date")
    )
    approved_available_days = models.FloatField(default=0)
    approved_carryforward_days = models.FloatField(default=0)
    provided_cycle = models.DateField(
        null=True,
        blank=True,
        editable=False,
        help_text=_(
            "The reset that starts the cycle this leave was charged to, when the balance was brought forward "
            "to it at approval."
        ),
    )
    reject_reason = models.TextField(
        blank=True, verbose_name=_("Rejection Reason"), max_length=255
    )
    history = HorillaAuditLog(
        related_name="history_set",
        bases=[
            HorillaAuditInfo,
        ],
    )
    created_by = models.ForeignKey(
        Employee,
        on_delete=models.PROTECT,
        null=True,
        related_name="leave_request_created",
        verbose_name=_("Created By"),
    )
    objects = HorillaCompanyManager(
        related_company_field="employee_id__employee_work_info__company_id"
    )

    class Meta:
        ordering = ["-id"]
        verbose_name = _("Leave Request")
        verbose_name_plural = _("Leave Requests")
        permissions = (("can_view_on_leave", "Can View On Leave"),)
        # Leave is queried as "who is off between these dates" and "what is
        # pending", both across all employees -- neither of which the FK
        # indexes Django creates can serve.
        indexes = [
            models.Index(
                fields=["start_date", "end_date"],
                name="leaverequest_dates_idx",
            ),
            models.Index(
                fields=["status", "start_date"],
                name="leaverequest_status_date_idx",
            ),
        ]

    def comment_action(self):
        """
        method for rendering comment action
        """

        return render_template(
            path="cbv/my_leave_request/comment.html",
            context={"instance": self},
        )

    def cancel_confirmation_action(self):
        """
        method for rendering cancel action
        """

        current_date = date.today()
        return render_template(
            path="cbv/my_leave_request/confirm_cancel.html",
            context={"instance": self, "current_date": current_date},
        )

    def leave_actions(self):
        """
        method for rendering cancel/edit/delete actions
        """

        current_date = date.today()
        return render_template(
            path="cbv/my_leave_request/leave_actions.html",
            context={"instance": self, "current_date": current_date},
        )

    def detail_leave_actions(self):
        """
        method for rendering detail view action
        """

        current_date = date.today()
        return render_template(
            path="cbv/my_leave_request/detail_leave_actions.html",
            context={"instance": self, "current_date": current_date},
        )

    def get_period(self):

        return f"{self.start_date} to {self.end_date}"

    def clashed_due_to(self):
        """
        method for rendering clashed_due_to col in clashes

        Each row is a request that clashes with the one whose clash list is
        open (the pk in the view-clashes URL), so compare the row's employee
        against that reference request's employee.
        """
        reference = self
        request = getattr(_thread_locals, "request", None)
        match = getattr(request, "resolver_match", None)
        if match and match.url_name == "view-clashes":
            reference = (
                LeaveRequest.objects.filter(pk=match.kwargs.get("pk")).first() or self
            )
        same_department = (
            self.employee_id.get_department() == reference.employee_id.get_department()
        )
        same_job_position = (
            self.employee_id.get_job_position()
            == reference.employee_id.get_job_position()
        )

        return render_template(
            path="cbv/leave_requests/clashed_due_to.html",
            context={
                "instance": self,
                "same_department": same_department,
                "same_job_position": same_job_position,
            },
        )

    def leave_type_custom(self):
        """
        leave type custom col
        """
        leave_requests_with_interview = []
        context = {"instance": self}
        if apps.is_installed("recruitment"):
            Schedule = get_horilla_model_class(
                app_label="recruitment", model="interviewschedule"
            )
            interviews = Schedule.objects.filter(
                employee_id=self.employee_id,
                interview_date__range=[
                    self.start_date,
                    self.end_date,
                ],
            )
            if interviews:
                leave_requests_with_interview.append(interviews)

            context = {
                "instance": self,
                "leave_requests_with_interview": leave_requests_with_interview,
            }
        return render_template(
            path="cbv/my_leave_request/leave_type_col.html", context=context
        )

    def is_rejected(self):
        """
        method to change background if they are rejected
        """

        if self.status == "rejected":
            return 'style="background-color: rgba(255, 166, 0, 0.158);"'

    def my_leave_request_detail_subtitle(self):
        """
        Return subtitle containing both department and job position information.
        """
        return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

    def my_leave_request_detail_view(self):
        """
        detail view
        """
        url = reverse("my-leave-request-detail-view", kwargs={"pk": self.pk})
        return url

    def rejected_action(self):
        """
        method for rendering rejected action
        """

        return render_template(
            path="cbv/my_leave_request/rejected_action.html",
            context={"instance": self},
        )

    def cancelled_action(self):
        """
        method for rendering cancelled action
        """

        return render_template(
            path="cbv/my_leave_request/cancelled_action.html",
            context={"instance": self},
        )

    def attachment_action(self):
        """
        method for rendering attachment action
        """

        return render_template(
            path="cbv/my_leave_request/attachment_action.html",
            context={"instance": self},
        )

    def multiple_approval_action(self):
        """
        method for rendering multiple approval action
        """

        return render_template(
            path="cbv/leave_requests/multiple_approval_action.html",
            context={"instance": self},
        )

    def custom_status_col(self):
        """
        method for rendering custom status col
        """
        return render_template(
            path="cbv/leave_requests/custom_status_col.html",
            context={"instance": self},
        )

    def leave_request_detail_action(self):
        """
        method for rendering detail view action
        """

        return render_template(
            path="cbv/leave_requests/leave_request_detail_actions.html",
            context={"instance": self},
        )

    def comment_sidebar(self):
        """
        method for comment sidebar
        """
        return render_template(
            path="cbv/leave_requests/comment_action.html",
            context={"instance": self},
        )

    def leave_clash_col(self):
        """
        method for leave clash coloumn
        """
        return render_template(
            path="cbv/leave_requests/leave_clash.html",
            context={"instance": self},
        )

    def available_balance_col(self):
        """
        Available balance for the employee/leave type. Uses the value annotated
        by the list view; falls back to a single lookup elsewhere.
        """
        balance = getattr(self, "available_balance", None)
        if balance is None:
            balance = (
                AvailableLeave.objects.filter(
                    employee_id=self.employee_id_id, leave_type_id=self.leave_type_id_id
                )
                .values_list("total_leave_days", flat=True)
                .first()
            )
        if balance is None:
            return "-"
        if not self.leave_type_id.limit_leave:
            return _("No Limit")
        return f"{round(balance, 2):g}"

    def penalty_col(self):
        """
        method for penalty coloumn
        """
        return render_template(
            path="cbv/leave_requests/penalty.html",
            context={"instance": self},
        )

    def get_penalty_tab_url(self):

        return (
            reverse("policies-discipline-view")
            + f"?tab=penalty&leave_request_id={self.id}"
        )

    def penalty_detail_col(self):
        """
        penalty count with label for the detail view
        """
        return render_template(
            path="cbv/leave_requests/penalty_detail.html",
            context={"instance": self},
        )

    def actions_col(self):
        """
        method for actions coloumn
        """
        current_date = date.today()
        return render_template(
            path="cbv/leave_requests/actions_col.html",
            context={
                "instance": self,
                "current_date": current_date,
            },
        )

    def leave_tab_actions(self):
        """
        combined actions column: penalty/edit/delete + approve/reject
        """
        current_date = date.today()

        return render_template(
            path="cbv/leave_requests/leave_request_tab_actions.html",
            context={
                "instance": self,
                "current_date": current_date,
                "end_date": self.end_date,
            },
        )

    def confirmation_col(self):
        """
        method for confirmation button coloumn
        """
        current_date = date.today()

        return render_template(
            path="cbv/leave_requests/confirmation.html",
            context={
                "instance": self,
                "current_date": current_date,
                "end_date": self.end_date,
            },
        )

    def is_attendance_request_cancelled(self):
        """
        row attribute hook for cancelled requests; cancelled rows are not
        highlighted, so there is nothing to add
        """

        return ""

    def leave_requests_detail_view(self):
        """
        detail view
        """
        url = reverse("leave-requests-detail-view", kwargs={"pk": self.pk})
        return url

    def leave_requests_detail_view_actions(self):
        """
        method for detail view actions coloumn
        """
        current_date = date.today()
        return render_template(
            path="cbv/leave_requests/leave_request_detail_actions.html",
            context={"instance": self, "current_date": current_date},
        )

    def leave_requests_custom_emp_col(self):
        """
        custom emp col in leave requests
        """
        leave_requests_with_interview = []
        context = {"instance": self}
        if apps.is_installed("recruitment"):
            cache_key = (self.employee_id_id, self.start_date, self.end_date)
            request = getattr(_thread_locals, "request", None)
            cache = None
            if request is not None:
                cache = getattr(request, "_horilla_interview_clash_cache", None)
                if cache is None:
                    cache = request._horilla_interview_clash_cache = {}

            if cache is not None and cache_key in cache:
                has_interview = cache[cache_key]
            else:
                Schedule = get_horilla_model_class(
                    app_label="recruitment", model="interviewschedule"
                )
                has_interview = Schedule.objects.filter(
                    employee_id=self.employee_id,
                    interview_date__range=[
                        self.start_date,
                        self.end_date,
                    ],
                ).exists()
                if cache is not None:
                    cache[cache_key] = has_interview

            if has_interview:
                leave_requests_with_interview.append(True)
            context = {
                "instance": self,
                "leave_requests_with_interview": leave_requests_with_interview,
            }

        return render_template(
            path="cbv/leave_requests/leave_request_emp_col.html", context=context
        )

    def leave_requests_detail_subtitle(self):
        """
        Return subtitle containing both name and emp id.
        """
        return f"{self.employee_id}"

    def tracking(self):
        return get_diff(self)

    def __str__(self):
        return f"{self.employee_id} | {self.leave_type_id} | {self.status}"

    def employees_on_leave_today(today=None, status=None):
        """
        Retrieve employees who are on leave on a given date (default is today).

        Args:
            today (date, optional): The date to check. Defaults to the current date
                                    in the server's local timezone.
            status (str, optional): The status to filter leave requests. If None, no filtering by status is applied.

        Returns:
            QuerySet: A queryset of LeaveRequest instances where employees are on leave on the specified date.
        """
        today = date.today() if today is None else today
        queryset = LeaveRequest.objects.filter(
            start_date__lte=today, end_date__gte=today, is_active=True
        )

        if isinstance(status, (list, tuple)):
            queryset = queryset.filter(status__in=status)
        elif status is not None:
            queryset = queryset.filter(status=status)

        return queryset

    def get_penalties_count(self):
        """
        Total penalties on this leave request. Uses the value annotated by the
        list view; falls back to a single count elsewhere.
        """
        count = getattr(self, "penalties_count", None)
        if count is None:
            count = self.penaltyaccounts_set.count()
        return count

    def requested_dates(self):
        """
        :return: this functions returns a list of dates from start date to end date.
        """
        request_start_date = self.start_date
        request_end_date = self.end_date
        if request_end_date is None:
            request_end_date = self.start_date
        requested_days = request_end_date - request_start_date
        requested_dates = []
        for i in range(requested_days.days + 1):
            date = request_start_date + timedelta(i)
            requested_dates.append(date)
        return requested_dates

    def leaveoverlapping(self):
        """
        Checks for overlapping leave requests based on the current instance's dates and employee.
        """
        overlapping_requests = LeaveRequest.objects.filter(
            employee_id=self.employee_id,
            start_date__lte=self.end_date,
            end_date__gte=self.start_date,
        ).exclude(id=self.id)

        if overlapping_requests.exists():
            existing_leave = overlapping_requests.first()

            # Handle specific start_date_breakdown and end_date_breakdown mismatch
            if (
                existing_leave.start_date == self.start_date
                and existing_leave.start_date_breakdown != "full_day"
                and self.start_date_breakdown != "full_day"
                and existing_leave.start_date_breakdown != self.start_date_breakdown
                and existing_leave.end_date_breakdown != self.end_date_breakdown
            ):
                return LeaveRequest.objects.none()

        return overlapping_requests

    def calculate_effective_requested_days(self):
        """
        Effective requested days for this request, exactly as ``save()``
        will store them in ``requested_days`` -- without writing to the
        database.

        This reuses the same calculation ``save()`` performs (raw days from
        the date breakdowns, minus excluded holidays and company days off,
        including the half-day adjustment for an endpoint that is itself
        an off day), so a caller that needs the days before the first
        save -- the self-service auto-approval paths, where
        ``requested_days`` is still ``None`` on the unsaved instance
        (horilla/horilla-hr#1415) -- charges exactly what the saved
        request will carry. Sets ``self.requested_days`` in memory;
        nothing is saved.
        """
        self.requested_days = effective_requested_days(
            self.employee_id,
            self.start_date,
            self.end_date,
            self.leave_type_id,
            self.start_date_breakdown,
            self.end_date_breakdown,
        )
        return self.requested_days

    # What a decision on a leave is about. An approval counts for these and no others, and the days follow them.
    DECIDED_ON = (
        "employee_id_id",
        "leave_type_id_id",
        "start_date",
        "end_date",
        "start_date_breakdown",
        "end_date_breakdown",
    )

    def differs_from(self, stored):
        """Does this request ask for something else than ``stored``, the same request as it was?"""
        return any(
            getattr(stored, name) != getattr(self, name) for name in self.DECIDED_ON
        )

    def save(self, *args, **kwargs):
        self.calculate_effective_requested_days()
        stored = (
            LeaveRequest._base_manager.filter(pk=self.pk).first() if self.pk else None
        )
        # An approval given for another person, type or dates does not count for this request.
        asks_again = stored is not None and (
            self.differs_from(stored) or stored.requested_days != self.requested_days
        )

        if self.status in ["cancelled", "rejected"]:
            self.leave_clashes_count = 0
        else:
            self.leave_clashes_count = self.count_leave_clashes()

        super().save(*args, **kwargs)

        self.update_leave_clashes_count()
        work_info = EmployeeWorkInformation.objects.filter(employee_id=self.employee_id)
        department_id = None
        conditions = None
        if work_info.exists():
            department_id = self.employee_id.employee_work_info.department_id
            emp_comp_id = self.employee_id.employee_work_info.company_id
        requested_days = self.requested_days
        applicable_condition = False
        if department_id != None and emp_comp_id != None:
            conditions = MultipleApprovalCondition.objects.filter(
                department=department_id, company_id=emp_comp_id
            ).order_by("condition_value")
        if conditions != None:
            for condition in conditions:
                operator = condition.condition_operator
                if operator == "range":
                    start_value = float(condition.condition_start_value)
                    end_value = float(condition.condition_end_value)
                    if start_value <= requested_days <= end_value:
                        applicable_condition = condition
                        break
                else:
                    operator_func = operator_mapping.get(condition.condition_operator)
                    condition_value = type(requested_days)(condition.condition_value)
                    if operator_func(requested_days, condition_value):
                        applicable_condition = condition
                        break

        if self.status != "requested":
            return
        stages = LeaveRequestConditionApproval.objects.filter(leave_request_id=self)
        if asks_again:
            stages.delete()
        if applicable_condition and not stages.exists():
            sequence = 0
            managers = applicable_condition.approval_managers()
            for manager in managers:
                if not isinstance(manager, Employee):
                    manager = getattr(self.employee_id.employee_work_info, manager)
                if manager:
                    sequence += 1
                    LeaveRequestConditionApproval.objects.create(
                        sequence=sequence,
                        leave_request_id=self,
                        manager_id=manager,
                    )

    @property
    def approves_ahead(self):
        """A waiting request the balance now falls short of: approving it brings the balance forward."""
        if self.status != "requested" or not self.end_date:
            return False
        from leave import forecast

        available = AvailableLeave.objects.filter(
            employee_id=self.employee_id_id, leave_type_id=self.leave_type_id_id
        ).first()
        if not available:
            return False
        return forecast.check(
            available, self.end_date, self.requested_days, exclude=self
        ).ahead

    def clean(self):
        cleaned_data = super().clean()
        leave_type = getattr(self, "leave_type_id", None)
        if not leave_type:  # 836
            return
        attachment = getattr(self, "attachment", None)
        too_long = leave_too_long(self.start_date, self.end_date)
        if too_long:
            raise ValidationError(too_long)
        requ_days = set(self.requested_dates())
        restricted_leaves = RestrictLeave.objects.all()
        request = getattr(horilla_middlewares._thread_locals, "request", None)

        # Check if leave type is assigned to employee
        if not AvailableLeave.objects.filter(
            employee_id=self.employee_id, leave_type_id=leave_type
        ).exists():
            raise ValidationError(
                {
                    "leave_type_id": _(
                        "The selected leave type is not assigned to this employee."
                    )
                }
            )

        # Date validations
        if self.start_date > self.end_date:
            raise ValidationError(_("End date should not be less than start date."))

        if (
            self.start_date == self.end_date
            and self.start_date_breakdown != self.end_date_breakdown
        ):
            raise ValidationError(
                _("Mismatch in the breakdown of the start and end date.")
            )

        # Attachment requirement
        if leave_type and leave_type.require_attachment == "yes" and not attachment:
            raise ValidationError(
                {"attachment": _("An attachment is required for this leave request")}
            )

        # Overlapping leave check
        if self.start_date and self.end_date:
            overlapping_requests = self.leaveoverlapping().exclude(id=self.id)
            if overlapping_requests.exclude(
                status__in=["cancelled", "rejected"]
            ).exists():
                raise ValidationError(
                    _("Employee already has a leave request for this date range.")
                )

        # Past date restriction
        from base.methods import check_manager

        requester = getattr(request.user, "employee_get", None)
        is_exempt = request.user.is_superuser or (
            requester is not None
            and requester != self.employee_id
            and check_manager(requester, self)
        )
        if not is_exempt:
            emp_company = getattr(
                getattr(self.employee_id, "employee_work_info", None),
                "company_id",
                None,
            )
            restrict = EmployeePastLeaveRestrict.objects.filter(
                enabled=True, company_id=emp_company
            ).first()
            if restrict and self.start_date < date.today():
                raise ValidationError(_("Requests cannot be made for past dates."))

        # Avaialable leave days and requested leave days checking
        available_leave = AvailableLeave.objects.get(
            employee_id=self.employee_id, leave_type_id=leave_type
        )

        requested_days = calculate_requested_days(
            self.start_date,
            self.end_date,
            self.start_date_breakdown,
            self.end_date_breakdown,
        )
        effective_requested_days = cal_effective_requested_days(
            start_date=self.start_date,
            end_date=self.end_date,
            leave_type_id=leave_type,
            requested_days=requested_days,
            employee=self.employee_id,
            start_date_breakdown=self.start_date_breakdown,
            end_date_breakdown=self.end_date_breakdown,
        )

        if effective_requested_days <= 0:
            raise ValidationError(
                _(
                    "The requested days for this leave type is zero. Please check the "
                    "selected dates, breakdown and the leave type's holiday/company "
                    "leave exclusion settings."
                )
            )

        # The balance of the day the leave ends counts, after any reset before it.
        # Other requests still waiting for a decision are held against it too.
        from leave import forecast

        # What an approved leave took already is there for its own correction.
        taken = LeaveRequest._base_manager.filter(
            pk=self.pk,
            status="approved",
            employee_id=self.employee_id,
            leave_type_id=leave_type,
        ).first()
        if taken:
            from leave.compensatory_credits import refundable

            available_leave.available_days += refundable(
                taken, self.end_date or self.start_date
            )
            available_leave.carryforward_days += taken.approved_carryforward_days or 0

        if not forecast.check(
            available_leave,
            self.end_date,
            effective_requested_days,
            exclude=self,
            include_pending=True,
        ).ok:
            raise ValidationError(
                _("Does not have sufficient leave balance for the requested dates.")
            )

        # Get employee department and job if available
        work_info = EmployeeWorkInformation.objects.filter(
            employee_id=self.employee_id
        ).first()
        emp_dep = work_info.department_id if work_info else None
        emp_job = work_info.job_position_id if work_info else None

        # Skip further checks for superusers
        if request.user.is_superuser:
            return cleaned_data

        # Restricted leave checks
        for restrict in restricted_leaves:
            exclued_types = set(restrict.exclued_leave_types.all())
            specific_types = set(restrict.spesific_leave_types.all())

            is_restricted = False

            # Determine if the current leave type is restricted
            if restrict.include_all and not exclued_types:
                is_restricted = True
            elif exclued_types and leave_type not in exclued_types:
                is_restricted = True
            elif leave_type in specific_types:
                is_restricted = True

            if not is_restricted:
                continue

            restri_days = set(restrict_leaves(restrict.id))
            if not restri_days:
                continue

            # Check if requested days intersect with restricted days
            if requ_days & restri_days:
                if (
                    emp_dep
                    and restrict.department.filter(pk=emp_dep.pk).exists()
                    and not restrict.job_position.exists()
                ) or (emp_job and emp_job in restrict.job_position.all()):
                    raise ValidationError(
                        _(
                            "You cannot request leave for this date range. The requested dates are restricted. Please contact admin."
                        )
                    )

        return cleaned_data

    def no_approval(self):
        """
        Take the days of this request from the balance and mark it approved.
        The caller saves the request. Dated credits also need the request saved
        here so the charge and the reference to it commit together.
        """
        from leave.compensatory_credits import tracked
        from leave.services import (
            approve_without_decision,
            charge_leave_request,
            lock_balance,
        )

        with transaction.atomic():
            available_leave = lock_balance(self)
            if available_leave is None:
                raise AvailableLeave.DoesNotExist
            # A dated charge needs a saved request in this transaction.
            if (
                tracked(self.leave_type_id)
                and available_leave.compensatorycredit_set.exists()
            ):
                if not approve_without_decision(self):
                    raise ValidationError(_("Insufficient compensatory leave."))
                return
            charge_leave_request(self, available_leave)
            self.status = "approved"
            available_leave.save()

    def multiple_approvals(self, *args, **kwargs):
        if hasattr(self, "_multiple_approvals_cache"):
            return self._multiple_approvals_cache

        approvals = list(
            LeaveRequestConditionApproval.objects.filter(leave_request_id=self)
            .select_related("manager_id")
            .order_by("sequence")
        )
        if not approvals:
            self._multiple_approvals_cache = False
            return False
        managers = [approval.manager_id for approval in approvals]
        requested_query = sorted(
            (a for a in approvals if not a.is_approved), key=lambda a: a.sequence
        )
        approved_query = sorted(
            (a for a in approvals if a.is_approved), key=lambda a: a.sequence
        )
        result = {
            "managers": managers,
            "approved": approved_query,
            "requested": requested_query,
            "approvals": approvals,
        }
        self._multiple_approvals_cache = result
        return result

    def is_approved(self):
        """
        Is the approve button for the signed-in user? Not on an own request (a superuser may), and in an approval
        chain only when it is their turn: every earlier stage is approved and theirs is not.
        """
        request = getattr(horilla_middlewares._thread_locals, "request", None)
        if request:
            if not may_decide(request.user, self):
                return False
            if not hasattr(request.user, "_horilla_employee_cache"):
                request.user._horilla_employee_cache = Employee.objects.filter(
                    employee_user_id=request.user
                ).first()
            employee = request.user._horilla_employee_cache

            multiple_approvals = self.multiple_approvals()
            condition_approval = None
            if multiple_approvals and employee:
                for approval in multiple_approvals["approvals"]:
                    if approval.manager_id_id == employee.id:
                        condition_approval = approval
                        break

            if condition_approval and not request.user.is_superuser:
                waiting = multiple_approvals["requested"]
                if waiting:
                    return waiting[0].manager_id_id == employee.id
            return True

    def delete(self, *args, **kwargs):
        # The state that counts is the stored one: the request may have been decided since it was read.
        with transaction.atomic():
            stored = (
                LeaveRequest._base_manager.select_for_update()
                .filter(pk=self.pk)
                .values_list("status", flat=True)
                .first()
            )
            waiting = (stored or self.status) == "requested"
            if waiting:
                super().delete(*args, **kwargs)

                # Update the leave clashes count for all relevant leave requests
                self.update_leave_clashes_count()
        if not waiting:
            self.status = stored or self.status
            request = getattr(horilla_middlewares._thread_locals, "request", None)
            if request:
                clear_messages(request)
                messages.warning(
                    request,
                    _("The {} leave request cannot be deleted !").format(self.status),
                )

    def update_leave_clashes_count(self):
        """
        Update the leave clashes count for all leave requests.
        """
        leave_requests_to_update = LeaveRequest.objects.exclude(
            Q(id=self.id) | Q(status="cancelled") | Q(status="rejected")
        ).filter(
            Q(start_date__lte=self.end_date)
            & (Q(end_date__gte=self.start_date) | Q(end_date__isnull=True))
        )

        for leave_request in leave_requests_to_update:
            leave_request.leave_clashes_count = leave_request.count_leave_clashes()

        # Bulk update leave clashes count for all leave requests
        LeaveRequest.objects.bulk_update(
            leave_requests_to_update, ["leave_clashes_count"]
        )

    def count_leave_clashes(self):
        """
        Method to count leave clashes where this employee's leave request overlaps
        with other employees' requested dates.
        """
        if self.status in ["cancelled", "rejected"] or not self.employee_id.is_active:
            return 0
        work_info = EmployeeWorkInformation.objects.filter(employee_id=self.employee_id)
        if work_info.exists() and self.status not in ["cancelled", "rejected"]:
            overlapping_requests = (
                LeaveRequest.objects.exclude(id=self.id)
                .filter(
                    (
                        Q(
                            employee_id__employee_work_info__department_id=self.employee_id.get_department()
                        )
                        | Q(
                            employee_id__employee_work_info__job_position_id=self.employee_id.get_job_position()
                        )
                    ),
                    # same scope as the clash list (LeaveClashListView)
                    employee_id__employee_work_info__company_id=work_info.first().company_id,
                    employee_id__is_active=True,
                    start_date__lte=self.end_date,
                    end_date__gte=self.start_date,
                )
                .exclude(Q(status="cancelled") | Q(status="rejected"))
            )

            return overlapping_requests.count()
        return 0

    def clashing_requests(self):
        """
        Active requests from the same company and the same department or job
        position whose dates overlap this request.
        """
        work_info = getattr(self.employee_id, "employee_work_info", None)
        if (
            not work_info
            or self.status in ["cancelled", "rejected"]
            or not self.employee_id.is_active
        ):
            return LeaveRequest.objects.none()
        return (
            LeaveRequest.objects.exclude(id=self.id)
            .filter(
                Q(
                    employee_id__employee_work_info__department_id=work_info.department_id_id
                )
                | Q(
                    employee_id__employee_work_info__job_position_id=work_info.job_position_id_id
                ),
                employee_id__employee_work_info__company_id=work_info.company_id_id,
                employee_id__is_active=True,
                start_date__lte=self.end_date,
                end_date__gte=self.start_date,
            )
            .exclude(Q(status="cancelled") | Q(status="rejected"))
            .distinct()
        )

    def get_leave_clash_count(self):
        """
        Live number of active requests clashing with this one.
        """
        return self.clashing_requests().count()


class LeaverequestFile(models.Model):
    file = models.FileField(upload_to=upload_path)
    objects = AttachmentManager()


class LeaverequestComment(HorillaModel):
    """
    LeaverequestComment Model
    """

    request_id = models.ForeignKey(LeaveRequest, on_delete=models.CASCADE)
    employee_id = models.ForeignKey(Employee, on_delete=models.CASCADE)
    files = models.ManyToManyField(LeaverequestFile, blank=True)
    comment = models.TextField(null=True, verbose_name=_("Comment"), max_length=255)
    objects = CompanyRowsManager(
        "request_id__employee_id__employee_work_info__company_id"
    )

    def __str__(self) -> str:
        return f"{self.comment}"


class KeptOnceApproved:
    """
    A request whose days are in the balance is not deleted: rejecting it takes the days back first. The state that
    counts is the stored one, the request may have been decided since it was read.
    """

    def delete(self, *args, **kwargs):
        with transaction.atomic():
            stored = (
                type(self)
                ._base_manager.select_for_update()
                .filter(pk=self.pk)
                .values_list("status", flat=True)
                .first()
            )
            if stored == "approved":
                raise ProtectedError(_("Approved request can't be deleted."), {self})
            return super().delete(*args, **kwargs)


class LeaveAllocationRequest(KeptOnceApproved, HorillaModel):
    leave_type_id = models.ForeignKey(
        LeaveType, on_delete=models.PROTECT, verbose_name=_("Leave type")
    )
    employee_id = models.ForeignKey(
        Employee, on_delete=models.CASCADE, verbose_name=_("Employee")
    )
    requested_days = models.FloatField(
        blank=True, null=True, verbose_name=_("Requested days")
    )
    requested_date = models.DateField(default=timezone.now)
    attachment = models.FileField(
        null=True,
        blank=True,
        upload_to=upload_path,
        verbose_name=_("Attachment"),
    )
    description = models.TextField(verbose_name=_("Description"))
    status = models.CharField(
        max_length=30, choices=LEAVE_ALLOCATION_STATUS, default="requested"
    )
    reject_reason = models.TextField(blank=True)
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
        ordering = ["-id"]
        verbose_name = _("Leave Allocation Request")
        verbose_name_plural = _("Leave Allocation Requests")

    def __str__(self):
        return f"{self.employee_id}| {self.leave_type_id}| {self.id}"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)

    def clean(self, *args, **kwargs):
        if self.status != "requested":
            raise ValidationError(
                _(
                    "This form cannot be edited because the status is Requested / Rejected."
                )
            )
        days = self.requested_days
        if days is None or not 0 < days < float("inf"):
            raise ValidationError(
                {"requested_days": _("The requested days must be more than zero.")}
            )
        leave_type = LeaveType._base_manager.filter(pk=self.leave_type_id_id).first()
        if leave_type and leave_type.is_compensatory_leave:
            # Earned through a compensatory request. One saved with such a type before keeps it.
            stored = LeaveAllocationRequest._base_manager.filter(pk=self.pk).first()
            if stored is None or stored.leave_type_id_id != leave_type.pk:
                raise ValidationError(
                    {
                        "leave_type_id": _(
                            "Compensatory leave is earned with a compensatory leave request."
                        )
                    }
                )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.skip_history = False

    def tracking(self):
        return get_diff(self)

    def allocate_tracking(self):
        """
        This method is used to return the tracked history of the instance
        """

        try:
            histories = get_diff(self)[:2]
            for history in histories:
                if history["type"] == "Changes":
                    for update in history["changes"]:
                        if update["field_name"] == "requested_days":
                            return update
        except:
            return None

    def get_status(self):
        """
        Display status
        """
        return dict(LEAVE_ALLOCATION_STATUS).get(self.status)

    def comment(self):
        """
        For comment column
        """

        return render_template(
            path="cbv/leave_allocation_request/comment.html",
            context={"instance": self},
        )

    def action_col(self):
        """
        For action column
        """

        return render_template(
            path="cbv/leave_allocation_request/action_column.html",
            context={"instance": self},
        )

    def detail_action(self):
        """
        For action column
        """

        return render_template(
            path="cbv/leave_allocation_request/detail_action.html",
            context={"instance": self},
        )

    def leave_detail_action(self):
        """
        For action column
        """

        return render_template(
            path="cbv/leave_allocation_request/leave_detail_action.html",
            context={"instance": self},
        )

    def attachment_col(self):
        """
        For attachment column
        """

        return render_template(
            path="cbv/leave_allocation_request/attachment.html",
            context={"instance": self},
        )

    def history_col(self):
        """
        For history column
        """

        return render_template(
            path="cbv/leave_allocation_request/history.html",
            context={"instance": self},
        )

    def reject_col(self):
        """
        For rejeect column
        """

        return render_template(
            path="cbv/leave_allocation_request/reject.html",
            context={"instance": self},
        )

    def confirm_col(self):
        """
        For action column
        """

        return render_template(
            path="cbv/leave_allocation_request/confirmations.html",
            context={"instance": self},
        )

    def allocation_tab_actions(self):
        """
        combined actions column: edit/delete + approve/reject
        """

        return render_template(
            path="cbv/leave_allocation_request/allocation_tab_actions.html",
            context={"instance": self},
        )

    def diff_cell(self):
        """
        row attribute hook; rejected allocation requests are no longer
        highlighted, so there is nothing to add
        """
        return ""

    def leave_request_allocation_detail_subtitle(self):
        """
        Return subtitle containing both department and job position information.
        """
        return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

    def leave_request_allocation_detail_view(self):
        """
        detail view
        """
        url = reverse("detail-leave-allocation-request", kwargs={"pk": self.pk})
        return url

    def detail_view_leave_request_allocation(self):
        """
        detail view
        """
        url = reverse("leave-allocation-request-detail-view", kwargs={"pk": self.pk})
        return url


class LeaveallocationrequestComment(HorillaModel):
    """
    LeaveallocationrequestComment Model
    """

    request_id = models.ForeignKey(LeaveAllocationRequest, on_delete=models.CASCADE)
    employee_id = models.ForeignKey(Employee, on_delete=models.CASCADE)
    files = models.ManyToManyField(LeaverequestFile, blank=True)
    comment = models.TextField(null=True, verbose_name=_("Comment"), max_length=255)
    objects = CompanyRowsManager(
        "request_id__employee_id__employee_work_info__company_id"
    )

    def __str__(self) -> str:
        return f"{self.comment}"


class LeaveRequestConditionApproval(models.Model):
    sequence = models.IntegerField()
    is_approved = models.BooleanField(default=False)
    is_rejected = models.BooleanField(default=False)
    leave_request_id = models.ForeignKey(LeaveRequest, on_delete=models.CASCADE)
    manager_id = models.ForeignKey(Employee, on_delete=models.CASCADE)


class RestrictLeave(HorillaModel):
    title = models.CharField(max_length=200, verbose_name=_("Title"))
    start_date = models.DateField(verbose_name=_("Start Date"))
    end_date = models.DateField(verbose_name=_("End Date"))
    department = models.ManyToManyField(
        Department, verbose_name=_("Department"), related_name="restrict_leaves"
    )
    job_position = models.ManyToManyField(
        JobPosition,
        verbose_name=_("Job Position"),
        blank=True,
        help_text=_(
            "If no job positions are specifically selected, the system will consider all job positions under the selected department."
        ),
    )
    include_all = models.BooleanField(
        default=True,
        help_text=_("Enable to select all Leave types."),
        verbose_name=_("Include All"),
    )
    spesific_leave_types = models.ManyToManyField(
        LeaveType,
        verbose_name=_("Specific Leave Types"),
        related_name="spesific_leave_type",
        blank=True,
        help_text=_("Choose specific leave types to restrict."),
    )
    exclued_leave_types = models.ManyToManyField(
        LeaveType,
        verbose_name=_("Exclude Leave Types"),
        related_name="excluded_leave_type",
        blank=True,
        help_text=_("Choose leave types to exclude from restriction."),
    )

    description = models.TextField(null=True, verbose_name=_("Description"))
    company_id = models.ForeignKey(
        Company,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        verbose_name=_("Company"),
    )
    objects = HorillaCompanyManager(related_company_field="company_id")

    def __str__(self) -> str:
        return f"{self.title}"

    def department_col(self):
        """
        For department column
        """

        return ", ".join(str(dep) for dep in self.department.all()) or "-"

    def job_position_col(self):
        """
        For job position column
        """

        return render_template(
            path="cbv/restricted_days/job_position.html",
            context={"instance": self},
        )

    def actions_col(self):
        """
        For action column
        """

        return render_template(
            path="cbv/restricted_days/actions.html",
            context={"instance": self},
        )

    def detail_action(self):
        """
        For action column
        """

        return render_template(
            path="cbv/restricted_days/detail_action.html",
            context={"instance": self},
        )

    def get_avatar(self):
        """
        Method will retun the api to the avatar or path to the profile image
        """
        url = f"https://ui-avatars.com/api/?name={self.title}&background=random"
        return url

    def restricted_days_detail_view(self):
        """
        detail view
        """
        url = reverse("restricted-days-detail-view", kwargs={"pk": self.pk})
        return url


if apps.is_installed("attendance"):

    class CompensatoryLeaveRequest(KeptOnceApproved, HorillaModel):
        leave_type_id = models.ForeignKey(
            LeaveType, on_delete=models.PROTECT, verbose_name="Leave type"
        )
        employee_id = models.ForeignKey(
            Employee, on_delete=models.CASCADE, verbose_name="Employee"
        )
        attendance_id = models.ManyToManyField(
            "attendance.Attendance",
            verbose_name="Attendance",
        )
        requested_days = models.FloatField(blank=True, null=True)
        requested_date = models.DateField(default=timezone.now)
        description = models.TextField(max_length=255)
        status = models.CharField(
            max_length=30, choices=LEAVE_ALLOCATION_STATUS, default="requested"
        )
        reject_reason = models.TextField(blank=True, max_length=255)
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
            ordering = ["-id"]

        def status_display(self):
            """
            status
            """
            return dict(LEAVE_ALLOCATION_STATUS).get(self.status)

        def compensatory_comment(self):
            """
            comment sidebar col
            """
            return render_template(
                path="cbv/compensatory_leave/compensatory_comment.html",
                context={"instance": self},
            )

        def compensatory_date(self):
            """
            date col
            """
            return render_template(
                path="cbv/compensatory_leave/custom_date.html",
                context={"instance": self},
            )

        def compensatory_options(self):
            """
            edit and delete options
            """
            return render_template(
                path="cbv/compensatory_leave/compensatory_actions.html",
                context={"instance": self},
            )

        def compensatory_confirm_actions(self):
            """
            approve and reject options
            """
            return render_template(
                path="cbv/compensatory_leave/compensatory_confirmation.html",
                context={"instance": self},
            )

        def compensatory_tab_actions(self):
            """
            combined actions column: approve/reject + edit/delete
            """
            return render_template(
                path="cbv/compensatory_leave/compensatory_tab_actions.html",
                context={"instance": self},
            )

        def compensatory_detail_name_subtitle(self):
            """
            Return subtitle containing both name and emp id.
            """
            return f"{self.employee_id}"

        def compensatory_detail_subtitle(self):
            """
            Return subtitle containing both department and job position information.
            """
            return f"{self.employee_id.get_department()} / {self.employee_id.get_job_position()}"

        def my_compensatory_detail_actions(self):
            """
            my compensatory detail view actions
            """
            return render_template(
                path="cbv/compensatory_leave/my_compensatory_detail_action.html",
                context={"instance": self},
            )

        def compensatory_detail_actions(self):
            """
            compensatory detail view actions
            """
            return render_template(
                path="cbv/compensatory_leave/compensatory_detail_actions.html",
                context={"instance": self},
            )

        def compensatory_detail_reject_reason(self):
            """
            compensatory reject reason in detail view
            """
            return render_template(
                path="cbv/compensatory_leave/detail_reject_reason.html",
                context={"instance": self},
            )

        def my_compensatory_detail_view(self):
            """
            detail view of my compensatory tab
            """
            url = reverse("my-compensatory-detail-view", kwargs={"pk": self.pk})
            return url

        def compensatory_detail_view(self):
            """
            detail view of compensatory tab
            """
            url = reverse("compensatory-detail-view", kwargs={"pk": self.pk})
            return url

        def is_compensatory_request_rejected(self):
            """
            method to change background if they are rejected
            """
            hovering = "lightgrey"
            if self.status == "rejected":
                return (
                    f'style="background-color: rgba(255, 166, 0, 0.158);"'
                    f"onmouseover=\"this.style.backgroundColor='{hovering}';\" "
                    f"onmouseout=\"this.style.backgroundColor='rgba(255, 166, 0, 0.158)';\""
                )

        def __str__(self):
            return f"{self.employee_id}| {self.leave_type_id}| {self.id}"

        def save(self, *args, **kwargs):
            self.leave_type_id = LeaveType.objects.filter(
                is_compensatory_leave=True
            ).first()
            super().save(*args, **kwargs)

    class CompensatoryCredit(models.Model, NoPermissionModel):
        """Unspent part of one award. The first invalid day is fixed at approval."""

        claim = models.OneToOneField(
            CompensatoryLeaveRequest, on_delete=models.CASCADE, related_name="credit"
        )
        balance = models.ForeignKey(AvailableLeave, on_delete=models.CASCADE)
        expires_on = models.DateField(db_index=True)
        remaining = models.FloatField()

        class Meta:
            default_permissions = ()

    class CompensatoryDebit(models.Model, NoPermissionModel):
        """The part of a leave request charged to one dated award."""

        credit = models.ForeignKey(CompensatoryCredit, on_delete=models.CASCADE)
        request = models.ForeignKey(LeaveRequest, on_delete=models.CASCADE)
        days = models.FloatField()

        class Meta:
            default_permissions = ()
            constraints = [
                models.UniqueConstraint(
                    fields=("credit", "request"), name="unique_compensatory_debit"
                )
            ]


class LeaveGeneralSetting(HorillaModel):
    """
    LeaveGeneralSettings
    """

    compensatory_leave = models.BooleanField(default=True)
    objects = HorillaCompanyManager(related_company_field="company_id")
    company_id = models.ForeignKey(Company, on_delete=models.CASCADE, null=True)


if apps.is_installed("attendance"):

    class CompensatoryLeaverequestComment(HorillaModel):
        """
        CompensatoryLeaverequestComment Model
        """

        request_id = models.ForeignKey(
            CompensatoryLeaveRequest, on_delete=models.CASCADE
        )
        employee_id = models.ForeignKey(Employee, on_delete=models.CASCADE)
        files = models.ManyToManyField(LeaverequestFile, blank=True)
        comment = models.TextField(null=True, verbose_name=_("Comment"), max_length=255)
        objects = CompanyRowsManager(
            "request_id__employee_id__employee_work_info__company_id"
        )

        def __str__(self) -> str:
            return f"{self.comment}"


class EmployeePastLeaveRestrict(HorillaModel):
    enabled = models.BooleanField(default=True)
    company_id = models.ForeignKey(
        Company, null=True, blank=True, on_delete=models.CASCADE
    )
    objects = HorillaCompanyManager(related_company_field="company_id")


if apps.is_installed("attendance"):

    class OverrideLeaveRequests(LeaveRequest):
        """
        Class to override Attendance model save method
        """

        pass
        # Additional fields and methods specific to AnotherModel
        # @receiver(pre_save, sender=LeaveRequest)
        # def leaverequest_pre_save(sender, instance, **_kwargs):
        #     """
        #     Overriding LeaveRequest model save method
        #     """
        #     WorkRecords = get_horilla_model_class(
        #         app_label="attendance", model="workrecords"
        #     )
        #     if (
        #         instance.start_date == instance.end_date
        #         and instance.end_date_breakdown != instance.start_date_breakdown
        #     ):
        #         instance.end_date_breakdown = instance.start_date_breakdown
        #         super(LeaveRequest, instance).save()

        #     period_dates = get_date_range(instance.start_date, instance.end_date)
        #     if instance.status == "approved":
        #         for date in period_dates:
        #             try:
        #                 work_entry = (
        #                     WorkRecords.objects.filter(
        #                         date=date,
        #                         employee_id=instance.employee_id,
        #                     )
        #                     if WorkRecords.objects.filter(
        #                         date=date,
        #                         employee_id=instance.employee_id,
        #                     ).exists()
        #                     else WorkRecords()
        #                 )
        #                 work_entry.employee_id = instance.employee_id
        #                 work_entry.is_leave_record = True
        #                 work_entry.day_percentage = (
        #                     0.50
        #                     if instance.start_date == date
        #                     and instance.start_date_breakdown == "first_half"
        #                     or instance.end_date == date
        #                     and instance.end_date_breakdown == "second_half"
        #                     else 0.00
        #                 )
        #                 status = (
        #                     "CONF"
        #                     if instance.start_date == date
        #                     and instance.start_date_breakdown == "first_half"
        #                     or instance.end_date == date
        #                     and instance.end_date_breakdown == "second_half"
        #                     else "ABS"
        #                 )
        #                 work_entry.work_record_type = status
        #                 work_entry.date = date
        #                 work_entry.message = (
        #                     "Absent"
        #                     if status == "ABS"
        #                     else _("Half day Attendance need to validate")
        #                 )
        #                 work_entry.save()
        #             except:
        #                 pass

        #     else:
        #         for date in period_dates:
        #             WorkRecords.objects.filter(
        #                 is_leave_record=True,
        #                 date=date,
        #                 employee_id=instance.employee_id,
        #             ).delete()


# @receiver(post_save, sender=LeaveRequest)
# def update_available(sender, instance, **kwargs):
#     """
#     post save method to update the available leaves
#     """

#     _sender = sender

#     def update_leaves():
#         try:
#             if instance.leave_type_id:
#                 available_leaves = instance.employee_id.available_leave.filter(
#                     leave_type_id=instance.leave_type_id
#                 )
#                 for assigned in available_leaves:
#                     assigned.save()
#         except Exception as e:
#             pass

#     thread = threading.Thread(target=update_leaves)
#     thread.start()
