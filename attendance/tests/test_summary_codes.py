"""The calendar's overtime codes (HO, WO, OT) are translatable, like the rest of its labels."""

import datetime
from datetime import time

from django.test import TestCase
from django.urls import reverse
from django.utils.translation import pgettext

from attendance.models import Attendance
from horilla.testkit import make_company, make_employee, make_user

DAY = datetime.date(2026, 9, 2)  # a Wednesday


class CalendarCodesTests(TestCase):
    def setUp(self):
        company = make_company("Codes Co")
        self.employee = make_employee(company=company, email="codes@test.horilla")
        user = make_user("codes-admin", is_superuser=True)
        make_employee(company=company, email="codes-admin@test.horilla", user=user)
        self.client.force_login(user)
        Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=DAY,
            attendance_clock_in_date=DAY,
            attendance_clock_in=time(8, 0),
            attendance_clock_out_date=DAY,
            attendance_clock_out=time(20, 0),
            attendance_worked_hour="12:00",
            minimum_hour="08:00",
            overtime_second=4 * 3600,
            attendance_overtime_approve=True,
            attendance_validated=True,
        )

    def calendar(self):
        return self.client.get(
            reverse("attendance-monthly-summary-calendar"),
            {
                "employee_id": self.employee.pk,
                "from_date": DAY.isoformat(),
                "to_date": DAY.isoformat(),
            },
            HTTP_HX_REQUEST="true",
        )

    def test_untouched_they_read_as_translated(self):
        response = self.calendar()
        self.assertContains(response, f">{pgettext('summary code', 'OT')}</div>")
        self.assertContains(response, f"{pgettext('summary code', 'HO')}</span>")
