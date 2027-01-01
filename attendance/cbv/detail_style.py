"""The look shared by the attendance detail dialogs: the day's figures as cards, the rest as a tidy grid."""

from django.utils.translation import gettext_lazy as _

from attendance.methods.punch_fix_summary import canvas


class AttendanceDetailStyle:
    """Mixin for the attendance detail views: renders ``featured`` (label, field) as cards above the other fields."""

    template_name = "cbv/attendances/attendance_detail.html"
    featured = [
        (_("Check-In"), "attendance_clock_in"),
        (_("Check-Out"), "attendance_clock_out"),
        (_("At Work"), "attendance_worked_hour"),
        (_("Overtime"), "attendance_overtime"),
    ]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["featured"] = self.featured
        context["featured_keys"] = [field for _label, field in self.featured]
        record = context.get("object")
        # the check-in and check-out dates are only worth a line when the attendance runs past its own day
        days = {
            getattr(record, name, None)
            for name in ("attendance_clock_in_date", "attendance_clock_out_date")
        }
        days.discard(None)
        context["cross_day"] = bool(record) and (
            len(days) > 1 or (bool(days) and days != {record.attendance_date})
        )
        context["canvas"] = None
        # with no activity or punch stored the timeline would only draw an empty shift band: the Activities
        # tab explains it instead
        if record is not None and (
            not hasattr(record, "has_activity_logs") or record.has_activity_logs()
        ):
            try:
                context["canvas"] = canvas(record.employee_id, record.attendance_date)
            except (
                Exception
            ):  # the picture is a courtesy: the dialog still opens without it
                pass
        return context
