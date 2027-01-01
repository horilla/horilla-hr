"""The Resolve Conflict tab: conflicts first, then open days, every open day whatever its age, a warning instead of Validate."""

from datetime import date, time, timedelta

from django.urls import reverse

from attendance.methods.punch_pairing import pair_employee
from attendance.models import Attendance, PunchLog
from attendance.tests.test_punch_log import TODAY, stamp
from geofencing.tests.test_legacy_contract import LegacyBase
from horilla.testkit import make_employee


class ResolveConflictTabTests(LegacyBase):
    def setUp(self):
        super().setUp()
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        self.fine = make_employee(company=self.acme, email="tab-fine@test.horilla")
        self.open = make_employee(company=self.acme, email="tab-open@test.horilla")
        self.clash = make_employee(company=self.acme, email="tab-clash@test.horilla")
        Attendance.objects.create(
            employee_id=self.fine,
            attendance_date=TODAY,
            attendance_clock_in=time(9, 0),
            attendance_clock_out=time(17, 0),
            minimum_hour="08:00",
            attendance_validated=False,
        )
        Attendance.objects.create(
            employee_id=self.open,
            attendance_date=TODAY,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )
        for hour in (9, 10):
            PunchLog.record(
                self.clash, stamp(hour), PunchLog.IN, source="web"
            )  # the first check in never got its check out
        PunchLog.record(self.clash, stamp(17), PunchLog.OUT, source="web")
        pair_employee(self.clash, attendance=True)

    def tab(self, **params):
        return self.client.get(
            reverse("validate-attendance-tab"), params, HTTP_HX_REQUEST="true"
        )

    def test_conflicts_come_first_then_open_days_then_the_rest(self):
        order = [a.employee_id_id for a in self.tab().context["queryset"]]
        self.assertEqual(order, [self.clash.pk, self.open.pk, self.fine.pk])

    def test_the_tab_lists_every_open_day_whatever_its_age(self):
        old = make_employee(company=self.acme, email="tab-old@test.horilla")
        Attendance.objects.create(
            employee_id=old,
            attendance_date=TODAY - timedelta(days=10),
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )
        for params in ({}, {"default_filter": "on"}):
            self.assertIn(
                old.pk,
                [a.employee_id_id for a in self.tab(**params).context["queryset"]],
            )
        narrow = self.tab(attendance_date__gte=(TODAY - timedelta(days=6)).isoformat())
        self.assertNotIn(old.pk, [a.employee_id_id for a in narrow.context["queryset"]])
        cleared = self.tab(attendance_date__gte="", attendance_date__lte="")
        self.assertIn(old.pk, [a.employee_id_id for a in cleared.context["queryset"]])

    def test_a_row_with_a_conflict_offers_the_warning_in_place_of_validate(self):
        page = self.tab()
        self.assertContains(page, "Resolve The Conflict")
        self.assertContains(page, "warning-outline")

    def test_validate_is_disabled_for_an_open_day(self):
        page = self.tab()
        self.assertContains(
            page, "Still Open, Nothing To Validate Until It Has A Check Out", count=1
        )  # only the open day, not the finished one

    def test_a_corrected_day_is_listed_under_validated_and_not_under_resolve_conflict(
        self,
    ):
        done = make_employee(company=self.acme, email="tab-done@test.horilla")
        record = Attendance.objects.create(
            employee_id=done,
            attendance_date=TODAY,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
            attendance_validated=True,
            punch_locked=True,
        )
        validated = self.client.get(
            reverse("validated-attendance-tab"), HTTP_HX_REQUEST="true"
        ).context["queryset"]
        self.assertIn(record.pk, [a.pk for a in validated])
        self.assertNotIn(record.pk, [a.pk for a in self.tab().context["queryset"]])
        Attendance.objects.filter(pk=record.pk).update(
            punch_locked=False
        )  # validated but still open: not a finished day
        validated = self.client.get(
            reverse("validated-attendance-tab"), HTTP_HX_REQUEST="true"
        ).context["queryset"]
        self.assertNotIn(record.pk, [a.pk for a in validated])

    def test_the_filter_dates_open_empty(self):
        nav = self.client.get(
            reverse("validate-attendance-nav"), HTTP_HX_REQUEST="true"
        )
        self.assertNotContains(nav, (TODAY - timedelta(days=6)).isoformat())
