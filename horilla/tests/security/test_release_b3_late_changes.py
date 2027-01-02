"""A decision stands for what was decided: the person, the days and the hours."""

import datetime
from unittest import mock

from django.contrib.auth.models import Permission
from django.urls import reverse

from asset.models import AssetAssignment
from attendance.models import Attendance
from base import request_decisions
from base.methods import decided_request_locked
from base.models import Department, Roster, WorkTypeRequest
from employee.models import EmployeeWorkInformation
from helpdesk.models import DepartmentManager
from horilla.testkit import make_shift
from horilla.tests.security.test_release_b3_people_requests import DAY as ONE_DAY
from horilla.tests.security.test_release_b3_people_requests import TODAY, RequestCase
from horilla.tests.security.test_release_b3_shared_records import SharedRecordCase
from horilla.tests.security.test_release_b3_time_assets import AssetCase
from horilla.tests.security.test_release_b3_time_requests import DAY
from horilla.tests.security.test_release_b3_time_requests import RequestCase as TimeCase
from horilla_api.api_serializers.asset.serializers import AssetRequestSerializer
from horilla_api.api_serializers.base.serializers import (
    ShiftRequestSerializer,
    WorkTypeRequestSerializer,
)


def after_reading(serializer, decision):
    """Take ``decision`` between the check and the save of an edit through the API."""
    check = serializer.is_valid

    def is_valid(self, *args, **kwargs):
        valid = check(self, *args, **kwargs)
        decision()
        return valid

    return mock.patch.object(serializer, "is_valid", is_valid)


class SwapTests(RequestCase):
    def asked(self, answer="approve"):
        record = self.shift(self.report, reallocate_to=self.colleague)
        self.web("colleague", f"shift-allocation-request-{answer}", record.pk)
        record.refresh_from_db()
        self.assertTrue(record.reallocate_approved or record.reallocate_canceled)
        return record

    def edits(self, record, person, start=TODAY, shift=None):
        data = {
            "employee_id": self.report.pk,
            "shift_id": (shift or self.night).pk,
            "reallocate_to": person.pk,
            "description": "x",
            "requested_date": str(start),
            "requested_till": str(TODAY + 5 * ONE_DAY),
        }
        return {
            "api": lambda: self.api(
                "report", "put", f"/api/base/shift-requests/{record.pk}/", data
            ),
            "page": lambda: self.client_as("report").post(
                f"/shift-allocation-request-update/{record.pk}/", data, **self.HTMX
            ),
        }

    def rows(self, person):
        return (
            Roster.objects.entire()
            .filter(employee_id=person, source="request")
            .values_list("date", flat=True)
        )

    def test_the_answer_does_not_count_for_somebody_else(self):
        for way in ("api", "page"):
            with self.subTest(way):
                record = self.asked()
                self.edits(record, self.employee)[way]()
                record.refresh_from_db()
                self.assertEqual(record.reallocate_to, self.employee)
                self.assertFalse(record.reallocate_approved)
                record.delete()

    def test_the_answer_does_not_count_for_other_days(self):
        record = self.asked()
        self.edits(record, self.colleague, TODAY + ONE_DAY)["page"]()
        record.refresh_from_db()
        self.assertEqual(record.requested_date, TODAY + ONE_DAY)
        self.assertFalse(record.reallocate_approved)

    def test_the_answer_does_not_count_for_another_shift(self):
        late = make_shift(name="Late")
        for way in ("api", "page"):
            for answer in ("approve", "cancel"):
                with self.subTest(way=way, answer=answer):
                    record = self.asked(answer)
                    self.edits(record, self.colleague, shift=late)[way]()
                    record.refresh_from_db()
                    self.assertFalse(record.reallocate_approved)
                    self.assertEqual(record.reallocate_canceled, answer == "cancel")
                    if answer == "approve":
                        self.assertEqual(record.shift_id, late)
                    record.delete()

    def test_a_no_stays_when_the_days_change(self):
        record = self.asked("cancel")
        for way in ("api", "page"):
            with self.subTest(way):
                self.edits(record, self.colleague, TODAY + ONE_DAY)[way]()
                record.refresh_from_db()
                self.assertEqual(record.requested_date, TODAY + ONE_DAY)
                self.assertTrue(record.reallocate_canceled)

    def test_an_edit_is_not_saved_over_an_answer(self):
        locked = "base.cbv.shift_request.decided_request_locked"
        for way in ("api", "page"):
            with self.subTest(way):
                record = self.shift(self.report, reallocate_to=self.colleague)

                def say_no(record=record):
                    request_decisions.answer_reallocation(
                        self.users["colleague"], record, available=False
                    )

                def say_no_first(*args, **kwargs):
                    say_no()
                    return decided_request_locked(*args, **kwargs)

                late = (
                    after_reading(ShiftRequestSerializer, say_no)
                    if way == "api"
                    else mock.patch(locked, say_no_first)
                )
                with late:
                    self.edits(record, self.colleague)[way]()
                record.refresh_from_db()
                self.assertTrue(record.reallocate_canceled)
                record.delete()

    def test_control_the_answer_stays_with_an_unchanged_request(self):
        record = self.asked()
        self.edits(record, self.colleague)["page"]()
        record.refresh_from_db()
        self.assertTrue(record.reallocate_approved)

    def test_a_no_keeps_the_request_from_being_approved(self):
        record = self.asked("cancel")
        for way, approve in self.approvals(record):
            with self.subTest(way):
                approve("hr_manager")
                record.refresh_from_db()
                self.assertFalse(record.approved)
                self.assertEqual(len(self.rows(self.colleague)), 0)

    def test_control_a_yes_is_approved_and_planned(self):
        record = self.asked()
        self.web("hr_manager", "shift-request-approve", record.pk)
        record.refresh_from_db()
        self.assertTrue(record.approved)
        self.assertEqual(len(self.rows(self.colleague)), 6)

    def test_a_changed_request_leaves_no_earlier_days(self):
        record = self.shift(self.report)
        self.web("hr_manager", "shift-request-approve", record.pk)
        self.assertEqual(len(self.rows(self.report)), 6)
        first = TODAY + 10 * ONE_DAY
        self.client_as("hr_manager").post(
            f"/shift-request-update/{record.pk}/",
            {
                "employee_id": self.report.pk,
                "shift_id": self.night.pk,
                "description": "x",
                "requested_date": str(first),
                "requested_till": str(first + ONE_DAY),
            },
            **self.HTMX,
        )
        self.assertEqual(set(self.rows(self.report)), {first, first + ONE_DAY})
        self.web("hr_manager", "shift-request-cancel", record.pk)
        self.assertEqual(len(self.rows(self.report)), 0)


class LateEditTests(RequestCase):
    def test_an_edit_is_not_saved_over_an_approval(self):
        cases = (
            (self.shift, ShiftRequestSerializer, "shift-requests", "shift_id"),
            (
                self.work_type,
                WorkTypeRequestSerializer,
                "worktype-requests",
                "work_type_id",
            ),
        )
        for make, serializer, path, field in cases:
            with self.subTest(path):
                record = make(self.report)
                model = type(record)

                def approve(model=model, record=record):
                    request_decisions.approve(
                        self.users["hr_manager"], model._base_manager.get(pk=record.pk)
                    )

                with after_reading(serializer, approve):
                    response = self.api(
                        "report",
                        "put",
                        f"/api/base/{path}/{record.pk}/",
                        {
                            "employee_id": self.report.pk,
                            field: getattr(record, field).pk,
                            "description": "edited",
                            "requested_date": str(TODAY + ONE_DAY),
                            "requested_till": str(TODAY + 5 * ONE_DAY),
                        },
                    )
                record.refresh_from_db()
                self.assertEqual(response.status_code, 400)
                self.assertTrue(record.approved)
                self.assertEqual(record.requested_date, TODAY)
                if model is WorkTypeRequest:
                    self.assertEqual(record.previous_work_type_id, self.office)

    def test_a_page_edit_is_not_saved_over_an_approval(self):
        for make, name, view, field in (
            (self.shift, "shift-request", "base.cbv.shift_request", "shift_id"),
            (
                self.work_type,
                "work-type-request",
                "base.cbv.work_type_request",
                "work_type_id",
            ),
        ):
            with self.subTest(name):
                record = make(self.report)
                model = type(record)
                locked = __import__(view, fromlist=["x"]).decided_request_locked

                def approve_first(
                    *args, model=model, record=record, locked=locked, **kwargs
                ):
                    request_decisions.approve(
                        self.users["hr_manager"], model._base_manager.get(pk=record.pk)
                    )
                    return locked(*args, **kwargs)

                data = {
                    "employee_id": self.report.pk,
                    field: getattr(record, field).pk,
                    "description": "edited",
                    "requested_date": str(TODAY + ONE_DAY),
                    "requested_till": str(TODAY + 5 * ONE_DAY),
                }
                # Also for somebody who may change a decided request.
                with mock.patch(f"{view}.decided_request_locked", approve_first):
                    self.client_as("hr_manager").post(
                        f"/{name}-update/{record.pk}/", data, **self.HTMX
                    )
                record.refresh_from_db()
                self.assertTrue(record.approved)
                self.assertEqual(record.requested_date, TODAY)


class LateAssetEditTests(AssetCase):
    def test_an_edit_does_not_open_an_approved_request(self):
        first, second = self.asset("One"), self.asset("Two")
        request = self.ask(self.report)

        def approve(asset):
            return self.api("superuser").put(
                f"/api/asset/asset-approve/{request.pk}",
                {"asset_id": asset.pk},
                format="json",
            )

        with after_reading(AssetRequestSerializer, lambda: approve(first)):
            response = self.api("hr_manager").put(
                f"/api/asset/asset-requests/{request.pk}",
                {
                    "requested_employee_id": self.report.pk,
                    "asset_category_id": self.category.pk,
                    "description": "edited",
                },
                format="json",
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.request_status(request), "Approved")
        approve(second)
        self.assertEqual(
            AssetAssignment.objects.filter(assigned_to_employee_id=self.report).count(),
            1,
        )


class ValidatedDayTests(TimeCase):
    def ask_for_a_change(self, row):
        response = self.api("report").put(
            f"/api/attendance/attendance-request/{row.pk}",
            {
                "attendance_date": str(DAY),
                "attendance_clock_in_date": str(DAY),
                "attendance_clock_in": "09:00",
                "attendance_clock_out_date": str(DAY),
                "attendance_clock_out": "22:00",
                "attendance_worked_hour": "13:00",
                "minimum_hour": "08:00",
                "shift_id": self.shift.pk,
                "work_type_id": self.work_type.pk,
                "request_description": "later",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)

    def validated(self):
        return self.day(
            self.report, attendance_validated=True, attendance_overtime_approve=True
        )

    def test_a_rejected_change_leaves_the_validated_hours(self):
        for cancel in self.cancels:
            for times in (1, 2):  # changed again while it waits
                with self.subTest(cancel.__name__, times=times):
                    row = self.validated()
                    before = self.account(self.report)
                    self.assertGreater(before[0], 0)
                    for _ in range(times):
                        self.ask_for_a_change(row)
                    self.assertFalse(self.stored(row).attendance_validated)
                    cancel("manager_of_one", row)
                    self.assertTrue(self.stored(row).attendance_validated)
                    self.assertEqual(self.account(self.report), before)

    def test_a_day_that_was_not_validated_is_not_validated_by_a_rejection(self):
        for cancel in self.cancels:
            with self.subTest(cancel.__name__):
                row = self.day(self.report)
                self.ask_for_a_change(row)
                cancel("manager_of_one", row)
                self.assertFalse(self.stored(row).attendance_validated)

    def test_hours_that_changed_since_are_not_validated(self):
        row = self.validated()
        self.ask_for_a_change(row)
        stored = self.stored(row)
        stored.attendance_worked_hour = "14:00"
        stored.save()
        self.cancel_page("manager_of_one", row)
        self.assertFalse(self.stored(row).attendance_validated)


class AdminSiteTests(RequestCase):
    """Somebody with every permission on the admin site who is not a superuser."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr_user.is_staff = True
        cls.hr_user.save()
        cls.hr_user.user_permissions.add(*Permission.objects.all())

    def url(self, record, action="change"):
        opts = record._meta
        return reverse(
            f"admin:{opts.app_label}_{opts.model_name}_{action}", args=[record.pk]
        )

    def test_the_own_request_is_neither_changed_nor_deleted(self):
        attendance = Attendance.objects.create(
            employee_id=self.hr,
            attendance_date=TODAY - ONE_DAY,
            shift_id=self.day,
            attendance_clock_in_date=TODAY - ONE_DAY,
            attendance_clock_in=datetime.time(9),
            attendance_worked_hour="09:00",
            minimum_hour="08:00",
        )
        client = self.client_as("hr_manager")
        for record in (self.shift(self.hr), self.work_type(self.hr), attendance):
            with self.subTest(record._meta.model_name):
                for action in ("change", "delete"):
                    response = client.post(self.url(record, action), {"post": "yes"})
                    self.assertEqual(response.status_code, 403)
                self.assertTrue(
                    type(record)._base_manager.filter(pk=record.pk).exists()
                )

    def test_the_state_of_another_request_is_only_read(self):
        from django.contrib import admin
        from django.test import RequestFactory

        request = RequestFactory().get("/")
        request.user = self.hr_user
        for label, fields in {
            "base.ShiftRequest": {"approved", "canceled", "reallocate_approved"},
            "base.WorkTypeRequest": {"approved", "canceled"},
            "asset.AssetRequest": {"asset_request_status"},
            "attendance.Attendance": {
                "attendance_validated",
                "attendance_overtime_approve",
            },
            "horilla_documents.Document": {"status"},
            "helpdesk.ClaimRequest": {"is_approved", "is_rejected"},
            "offboarding.ResignationLetter": {"status"},
        }.items():
            with self.subTest(label):
                model = __import__("django.apps", fromlist=["apps"]).apps.get_model(
                    label
                )
                page = admin.site.get_model_admin(model)
                form = page.get_form(request)
                self.assertFalse(fields & set(form.base_fields))
                person = form.base_fields[page.person_field]
                self.assertNotIn(self.hr, person.queryset)
                self.assertIn(self.report, person.queryset)

    def test_control_another_request_is_still_edited(self):
        record = self.shift(self.report)
        self.client_as("hr_manager").post(
            self.url(record),
            {
                "employee_id": self.report.pk,
                "shift_id": self.night.pk,
                "requested_date": str(TODAY),
                "requested_till": str(TODAY + ONE_DAY),
                "description": "edited",
                "approved": "on",
                "is_active": "on",
            },
        )
        record.refresh_from_db()
        self.assertEqual(record.description, "edited")
        self.assertFalse(record.approved)


class DepartmentManagerTests(SharedRecordCase):
    """A department of two companies has a manager in each."""

    def test_the_other_company_keeps_its_manager(self):
        self.hr_role.permissions.add(
            *Permission.objects.filter(codename__in=["change_department"])
        )
        department = Department.objects.create(department="Shared")
        department.company_id.set([self.company_a, self.company_b])
        for person in (self.colleague, self.other):
            DepartmentManager.objects.create(department=department, manager=person)
        for selected in (self.company_a, "all"):
            for person in (self.adm, self.colleague):
                with self.subTest(selected=str(selected), manager=str(person)):
                    self.selected(selected).post(
                        reverse("settings-department-update", args=[department.pk]),
                        {
                            "department": "Shared",
                            "company_id": [self.company_a.pk],
                            "manager": person.pk,
                        },
                        **self.HTMX,
                    )
                    self.assertEqual(
                        set(
                            DepartmentManager._base_manager.filter(
                                department=department
                            ).values_list("manager", flat=True)
                        ),
                        {person.pk, self.other.pk},
                    )

    def test_a_manager_without_a_company_is_replaced(self):
        self.hr_role.permissions.add(
            *Permission.objects.filter(codename__in=["change_department"])
        )
        department = Department.objects.create(department="Own")
        department.company_id.set([self.company_a])
        for selected in (self.company_a, "all"):
            with self.subTest(selected=str(selected)):
                DepartmentManager._base_manager.all().delete()
                EmployeeWorkInformation._base_manager.filter(
                    employee_id=self.colleague
                ).update(company_id=None)
                DepartmentManager.objects.create(
                    department=department, manager=self.colleague
                )
                self.selected(selected).post(
                    reverse("settings-department-update", args=[department.pk]),
                    {
                        "department": "Own",
                        "company_id": [self.company_a.pk],
                        "manager": self.adm.pk,
                    },
                    **self.HTMX,
                )
                managers = DepartmentManager.objects.entire().filter(
                    department=department
                )
                self.assertIn(self.adm.pk, managers.values_list("manager", flat=True))
