"""What an administrator of one company may read and change of another, and of all."""

import datetime
import json

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.core import signing
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from additional_info.models import AdditionalInfoField
from asset.models import AssetGeneralSetting
from attendance.models import AttendanceGeneralSetting
from base.models import (
    AllowedNetwork,
    AttendanceAllowedIP,
    Company,
    CompanyLeaves,
    Department,
    Holidays,
    PunchTreatment,
)
from employee.models import Actiontype, Employee, EmployeeWorkInformation
from helpdesk.models import Ticket, TicketType
from horilla.tests.security.test_release_a_company_roles import CompanyRoleCase
from horilla_audit.models import HistoryTrackingFields
from horilla_auth.models import HorillaUser
from payroll.models.models import Allowance, Deduction
from payroll.models.payroll_batch import PayPeriodSettings

TODAY = datetime.date(2027, 3, 1)


class CompanyAdminCase(CompanyRoleCase):
    """``adm`` holds every permission in company A and none in company B."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        everything = Group.objects.create(name="everything")
        everything.permissions.add(*Permission.objects.all())
        cls.assign(cls.company_a, everything)
        cls.assign(cls.company_b, Group.objects.create(name="nothing"))

    def api(self, persona, method, path, data=None):
        token = RefreshToken.for_user(self.users[persona]).access_token
        return getattr(self.client_as(None), method)(
            path,
            data=json.dumps(data or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )


# The settings that are kept per company: address, what is posted, and the model.
SETTINGS = {
    "enable-timerunner": ({"time_runner": "on"}, "attendance.AttendanceGeneralSetting"),
    "gps-location-settings-save": (
        {"gps_form_submit": "1", "enable_gps_tracking": "on"},
        "attendance.AttendanceGeneralSetting",
    ),
    "gps-location-toggle": ({}, "attendance.AttendanceGeneralSetting"),
    "enable-ip-restriction": ({"is_enabled": "on"}, "base.AttendanceAllowedIP"),
    "enable-disable-tracking-late-come-early-out": (
        {"is_enable": "on"},
        "base.TrackLateComeEarlyOut",
    ),
    "candidate-self-tracking": (
        {"candidate_self_tracking": "true"},
        "recruitment.RecruitmentGeneralSetting",
    ),
    "default-probation-period": (
        {"default_probation_period": "77"},
        "recruitment.RecruitmentGeneralSetting",
    ),
    "enable-resignation-request": (
        {"resignation_request": "on"},
        "offboarding.OffboardingGeneralSetting",
    ),
    "enable-compensatory-leave": (
        {"compensatory_leave": "on"},
        "leave.LeaveGeneralSetting",
    ),
    "initial-prefix": (
        {"badge_id_prefix": "ZZQ"},
        "employee.EmployeeGeneralSetting",
    ),
    "enable-default-export-access": ({}, "base.DefaultExportPermission"),
    "enable-force-password-change": ({}, "base.ForcePasswordChangeSetting"),
    "update-language-settings": (
        {"enabled_languages": ["en"]},
        "base.CompanyLanguageSetting",
    ),
    "history-field-settings": (
        {"update_tracking_fields": "1", "work_info_track": "on"},
        "horilla_audit.HistoryTrackingFields",
    ),
}


class SettingsTests(CompanyAdminCase):
    def of_everybody(self, model):
        """The settings of all companies and of B, without the time of the change."""
        rows = model._base_manager.exclude(company_id=self.company_a)
        return [
            {k: v for k, v in row.items() if not k.endswith("_at")}
            for row in rows.order_by("pk").values()
        ]

    def test_a_setting_of_all_companies_takes_a_role_in_all_of_them(self):
        client = self.selected("all")
        for name, (data, label) in SETTINGS.items():
            with self.subTest(setting=name):
                model = apps.get_model(label)
                before = self.of_everybody(model)
                client.post(reverse(name), data, **self.HTMX)
                self.assertEqual(self.of_everybody(model), before)

    def test_control_the_setting_of_the_selected_company_is_saved(self):
        client = self.selected(self.company_a)
        for name, (data, label) in SETTINGS.items():
            with self.subTest(setting=name):
                model = apps.get_model(label)
                before = self.of_everybody(model)
                client.post(reverse(name), data, **self.HTMX)
                own = model._base_manager.filter(company_id=self.company_a)
                self.assertTrue(own.exists())
                self.assertEqual(self.of_everybody(model), before)

    def test_control_a_superuser_saves_it_for_all_companies(self):
        client = self.selected("all", "superuser")
        client.post(reverse("enable-ip-restriction"), {"is_enabled": "on"}, **self.HTMX)
        self.assertTrue(
            AttendanceAllowedIP.objects.get(company_id__isnull=True).is_enabled
        )

    def test_a_setting_named_by_its_id(self):
        shared, _made = AttendanceGeneralSetting.objects.get_or_create(company_id=None)
        AttendanceGeneralSetting.objects.filter(pk=shared.pk).update(
            enable_check_in=True
        )
        fine = AssetGeneralSetting.objects.create(
            company_id=None, enable_asset_fine=False
        )
        client = self.selected("all")
        client.post(
            reverse("enable-disable-check-in"),
            {"setting_Id": shared.pk},
            **self.HTMX,
        )
        client.post(
            reverse("enable-disable-asset-fine"),
            {"setting_Id": fine.pk, "isChecked": "true"},
            **self.HTMX,
        )
        shared.refresh_from_db()
        fine.refresh_from_db()
        self.assertTrue(shared.enable_check_in)
        self.assertFalse(fine.enable_asset_fine)

    def test_the_tracking_default_of_all_companies(self):
        default = HistoryTrackingFields.objects.filter(company_id=None).first()
        before = default.tracked_field_names()
        self.selected("all").post(
            reverse("history-field-settings"),
            {"update_tracking_fields": "1", "tracking_fields": ["job_position_id"]},
            **self.HTMX,
        )
        default.refresh_from_db()
        self.assertEqual(default.tracked_field_names(), before)


class PunchRestrictionTests(CompanyAdminCase):
    def setUp(self):
        self.rules = {
            company.company: AllowedNetwork._base_manager.create(
                company_id=company, label=f"Net {company.company}", network=network
            )
            for company, network in (
                (self.company_a, "10.1.0.0/16"),
                (self.company_b, "10.2.0.0/16"),
            )
        }
        self.shared = AttendanceAllowedIP.objects.create(
            company_id=None,
            is_enabled=True,
            additional_data={"allowed_ips": ["10.9.9.9"]},
        )

    def active(self):
        return {
            name: AllowedNetwork._base_manager.filter(
                pk=rule.pk, is_active=True
            ).exists()
            for name, rule in self.rules.items()
        }

    def test_the_list_shows_the_rules_of_the_companies_with_the_permission(self):
        page = self.selected("all").get(
            reverse("punch-rule-list", args=["network"]), **self.HTMX
        )
        self.assertContains(page, "Net Company A")
        self.assertNotContains(page, "Net Company B")

    def test_a_rule_of_the_other_company_is_not_found(self):
        client = self.selected("all")
        there, here = self.rules["Company B"], self.rules["Company A"]
        form, remove = "punch-rule-form", "punch-rule-delete"
        for name, method in ((form, "get"), (remove, "post")):
            with self.subTest(route=name):
                url = reverse(name, args=["network", there.pk])
                page = getattr(client, method)(url, **self.HTMX)
                self.assertEqual(page.status_code, 404)
        self.assertTrue(self.active()["Company B"])
        page = client.get(reverse(form, args=["network", here.pk]), **self.HTMX)
        self.assertEqual(page.status_code, 200)

    def test_the_bulk_status_leaves_out_the_other_company(self):
        from horilla_views.generic.cbv import views

        token = signing.dumps(
            {
                "view": "attendance.cbv.punch_restrictions.NetworkList",
                "id": "x",
                "kwargs": {},
                "selected": "x",
            },
            salt=views._LIST_ROUTE_SALT,
            serializer=views._RouteJSON,
            compress=True,
        )
        ids = [rule.pk for rule in self.rules.values()] + [f"default-{self.shared.pk}"]
        self.selected("all").post(
            f"/post-bulk-update-{token}/",
            {"instance_ids": json.dumps(ids), "is_active": "false"},
            **self.HTMX,
        )
        self.assertEqual(self.active(), {"Company A": False, "Company B": True})
        self.shared.refresh_from_db()
        self.assertTrue(self.shared.is_enabled)

    def test_the_default_of_all_companies_is_not_removed(self):
        for selected in ("all", self.company_a):
            with self.subTest(selected=str(selected)):
                self.selected(selected).post(
                    reverse("punch-default-delete", args=["network", self.shared.pk]),
                    **self.HTMX,
                )
                self.shared.refresh_from_db()
                self.assertTrue(self.shared.is_enabled)

    def test_the_treatment_of_an_employee_of_the_other_company(self):
        client = self.selected("all")
        for employee, status in ((self.other, 404), (self.colleague, 200)):
            with self.subTest(employee=str(employee)):
                page = client.post(
                    reverse("punch-treatment-set", args=[employee.pk]),
                    {"mode": PunchTreatment.NONE},
                    **self.HTMX,
                )
                if status == 404:
                    self.assertEqual(page.status_code, 404)
                else:
                    self.assertNotEqual(page.status_code, 404)


class BulkUpdateTests(CompanyRoleCase):
    """Both companies may be looked at, the people of A may be changed."""

    def test_a_bulk_update_works_where_the_change_permission_is_held(self):
        from horilla_views.generic.cbv import views

        reached = []
        real = views.HorillaListView.bulk_scoped_ids

        def note(view, ids):
            reached.extend(real(view, ids))
            return []

        views.HorillaListView.bulk_scoped_ids = note
        self.addCleanup(setattr, views.HorillaListView, "bulk_scoped_ids", real)
        token = signing.dumps(
            {
                "view": "employee.cbv.employees.EmployeesList",
                "id": "x",
                "kwargs": {},
                "selected": "x",
            },
            salt=views._LIST_ROUTE_SALT,
            serializer=views._RouteJSON,
            compress=True,
        )
        ids = json.dumps([self.colleague.pk, self.other.pk])
        self.selected("all").post(
            f"/post-bulk-update-{token}/", {"instance_ids": ids}, **self.HTMX
        )
        self.assertEqual(reached, [self.colleague.pk])


class SharedRecordTests(CompanyAdminCase):
    """Records that count for every company, or for several."""

    def holiday(self, company=None):
        return Holidays.objects.create(
            name=f"Day {company}",
            start_date=TODAY,
            end_date=TODAY,
            company_id=company,
        )

    def test_a_holiday_of_all_companies_is_kept(self):
        for selected in ("all", self.company_a):
            holiday = self.holiday()
            client = self.selected(selected)
            with self.subTest(selected=str(selected)):
                client.post(
                    reverse("holiday-update", args=[holiday.pk]),
                    {"name": "Changed", "start_date": TODAY, "end_date": TODAY},
                    **self.HTMX,
                )
                client.post(reverse("holiday-delete", args=[holiday.pk]), **self.HTMX)
                client.post(
                    reverse("holidays-bulk-delete"),
                    {"ids": json.dumps([str(holiday.pk)])},
                    **self.HTMX,
                )
                left = Holidays._base_manager.filter(pk=holiday.pk).first()
                self.assertIsNotNone(left)
                self.assertEqual(left.name, "Day None")
            Holidays._base_manager.filter(pk=holiday.pk).delete()

    def test_control_the_own_holiday_is_deleted(self):
        holiday = self.holiday(self.company_a)
        self.selected(self.company_a).post(
            reverse("holiday-delete", args=[holiday.pk]), **self.HTMX
        )
        self.assertFalse(Holidays._base_manager.filter(pk=holiday.pk).exists())

    def test_the_api_keeps_to_the_company_of_the_caller(self):
        shared = self.holiday()
        path = "/api/v1/leave/holiday/"
        answers = [
            self.api("adm", "put", f"{path}{shared.pk}/", {"name": "Changed"}),
            self.api("adm", "delete", f"{path}{shared.pk}/"),
        ]
        self.assertEqual([a.status_code for a in answers], [403, 403])
        made = self.api(
            "adm",
            "post",
            path,
            {"name": "New", "start_date": "2027-05-01", "end_date": "2027-05-01"},
        )
        self.assertEqual(made.status_code, 201)
        self.assertEqual(
            Holidays._base_manager.get(name="New").company_id, self.company_a
        )

    def test_a_weekly_off_day_of_all_companies_is_kept(self):
        row = CompanyLeaves.objects.create(based_on_week="1", based_on_week_day="1")
        client = self.selected("all")
        client.post(reverse("company-leave-delete", args=[row.pk]), **self.HTMX)
        self.assertTrue(CompanyLeaves._base_manager.filter(pk=row.pk).exists())

    def test_the_pay_period_of_another_company_and_of_all(self):
        there = PayPeriodSettings._base_manager.create(
            company_id=self.company_b, cycle_start_day=1
        )
        everybody = PayPeriodSettings._base_manager.create(
            company_id=None, cycle_start_day=1
        )
        own = PayPeriodSettings._base_manager.create(
            company_id=self.company_a, cycle_start_day=1
        )
        client = self.selected("all")
        for row in (there, everybody, own):
            client.post(reverse("pay-period-delete", args=[row.pk]), **self.HTMX)
        left = set(PayPeriodSettings._base_manager.values_list("pk", flat=True))
        self.assertLessEqual({there.pk, everybody.pk}, left)

    def test_a_shared_department_keeps_the_other_company(self):
        department = Department.objects.create(department="Shared")
        department.company_id.set([self.company_a, self.company_b])
        self.selected(self.company_a).post(
            reverse("settings-department-update", args=[department.pk]),
            {"department": "Shared 2", "company_id": [self.company_a.pk]},
            **self.HTMX,
        )
        self.assertEqual(
            set(department.company_id.values_list("pk", flat=True)),
            {self.company_a.pk, self.company_b.pk},
        )

    def test_a_field_and_an_action_type_of_all_companies(self):
        field = AdditionalInfoField.objects.create(
            label="Blood", key="blood", field_type="text"
        )
        action = Actiontype._base_manager.create(title="Warn", action_type="warning")
        client = self.selected("all")
        client.post(
            reverse("additional-info-field-delete", args=[field.pk]), **self.HTMX
        )
        answer = self.api(
            "adm", "delete", f"/api/v1/employee/disciplinary-action-type/{action.pk}/"
        )
        self.assertTrue(AdditionalInfoField.objects.filter(pk=field.pk).exists())
        self.assertNotIn(answer.status_code, (200, 204, 500))
        self.assertTrue(Actiontype._base_manager.filter(pk=action.pk).exists())


class PeopleAndPayrollTests(CompanyAdminCase):
    def test_a_bonus_for_an_employee_of_the_other_company(self):
        client = self.selected(self.company_a)
        for employee, made in ((self.other, 0), (self.colleague, 1)):
            with self.subTest(employee=str(employee)):
                client.post(
                    reverse("add-bonus")
                    + f"?employee_id={employee.pk}&payslip_id=None",
                    {
                        "title": "Bonus",
                        "employee_id": employee.pk,
                        "amount": "10",
                        "is_fixed": "on",
                    },
                    **self.HTMX,
                )
                bonuses = Allowance._base_manager.filter(specific_employees=employee)
                self.assertEqual(bonuses.count(), made)

    def test_the_title_of_a_component_of_the_other_company(self):
        client = self.selected(self.company_a)
        for company, status in ((self.company_b, 404), (self.company_a, 200)):
            allowance = Allowance._base_manager.create(
                title=f"Perk {company}", company_id=company, amount=1
            )
            deduction = Deduction._base_manager.create(
                title=f"Cut {company}", company_id=company, amount=1
            )
            for url in (
                reverse(
                    "payroll-component-report-detail", args=["allowance", allowance.pk]
                ),
                reverse("payroll-contribution-detail", args=[deduction.pk]),
            ):
                with self.subTest(company=str(company), url=url):
                    page = client.get(url, **self.HTMX)
                    self.assertEqual(page.status_code, status)

    def test_the_own_work_information_is_not_changed_by_the_api(self):
        own = self.adm.employee_work_info
        path = f"/api/v1/employee/employee-work-information/{own.pk}/"
        answer = self.api("adm", "put", path, {"company_id": self.company_b.pk})
        self.assertEqual(answer.status_code, 403)
        row = EmployeeWorkInformation._base_manager.get(pk=own.pk)
        self.assertEqual(row.company_id, self.company_a)

    def test_a_colleague_stays_in_a_company_of_the_caller(self):
        info = self.colleague.employee_work_info
        path = f"/api/v1/employee/employee-work-information/{info.pk}/"
        for company in (self.company_b.pk, None):
            with self.subTest(company=company):
                answer = self.api("adm", "put", path, {"company_id": company})
                self.assertEqual(answer.status_code, 400)
        row = EmployeeWorkInformation._base_manager.get(pk=info.pk)
        self.assertEqual(row.company_id, self.company_a)
        answer = self.api("adm", "put", path, {"location": "Kochi"})
        self.assertEqual(answer.status_code, 200)

    def test_the_company_search_lists_the_own_companies(self):
        third = Company.objects.create(company="Company Third")
        from horilla.readable_rows import readable_rows

        class Request:
            user = HorillaUser.objects.get(pk=self.employee_user.pk)
            session = {"selected_company": str(self.company_a.pk)}

        found = set(readable_rows(Request, Company.objects.all()))
        self.assertIn(self.company_a, found)
        self.assertNotIn(third, found)
        self.assertNotIn(self.company_b, found)

    def test_who_works_on_a_new_ticket_is_not_up_to_the_raiser(self):
        kind = TicketType.objects.create(title="IT", type="complaint", prefix="IT")
        department = Department.objects.create(department="IT")
        department.company_id.add(self.company_a)
        answer = self.api(
            "employee",
            "post",
            "/api/v1/helpdesk/ticket/",
            {
                "title": "Laptop",
                "description": "Broken",
                "ticket_type_id": kind.pk,
                "priority": "low",
                "assigning_type": "department",
                "raised_on": str(department.pk),
                "assigned_to_ids": [self.colleague.pk],
                "deadline": "2027-05-01",
                "is_active": False,
            },
        )
        self.assertEqual(answer.status_code, 201, answer.content[:300])
        ticket = Ticket._base_manager.get(title="Laptop")
        self.assertEqual(ticket.assigned_to.count(), 0)
        self.assertIsNone(ticket.deadline)
        self.assertTrue(ticket.is_active)


class CompanyRecordTests(CompanyAdminCase):
    def test_companies_are_opened_where_the_permission_is_held(self):
        client = self.selected("all")
        page = client.get(reverse("company-list"), **self.HTMX)
        self.assertContains(page, "Company A")
        self.assertNotContains(page, "Company B")
        url = reverse("company-update", args=[self.company_b.pk])
        self.assertNotContains(client.get(url, **self.HTMX), "Company B")
        client.post(url, {"company": "Taken over"}, **self.HTMX)
        self.company_b.refresh_from_db()
        self.assertEqual(self.company_b.company, "Company B")


class EveryApiSerializerTests(CompanyAdminCase):
    def test_related_fields_ask_for_the_company_in_each_request(self):
        """A new serializer extends ScopedModelSerializer, a new field is a
        ScopedRelatedField."""
        from rest_framework.serializers import (
            ManyRelatedField,
            ModelSerializer,
            PrimaryKeyRelatedField,
        )

        from horilla.urls import urlpatterns  # noqa: F401  loads every API module
        from horilla_api.api_serializers.scoped import (
            ScopedModelSerializer,
            ScopedRelatedField,
        )

        def below(cls):
            for sub in cls.__subclasses__():
                yield sub
                yield from below(sub)

        ours = [
            cls
            for cls in set(below(ModelSerializer))
            if not cls.__module__.startswith(
                ("rest_framework", "drf_", "horilla.tests")
            )
            and cls is not ScopedModelSerializer
        ]
        self.assertGreater(len(ours), 60)
        wrong = []
        for cls in ours:
            name = f"{cls.__module__}.{cls.__name__}"
            if not issubclass(cls, ScopedModelSerializer):
                wrong.append(name)
            for field_name, field in cls._declared_fields.items():
                if isinstance(field, ManyRelatedField):
                    field = field.child_relation
                if isinstance(field, PrimaryKeyRelatedField) and not (
                    field.read_only or isinstance(field, ScopedRelatedField)
                ):
                    wrong.append(f"{name}.{field_name}")
        self.assertEqual(wrong, [])

    def test_a_record_of_the_other_company_is_not_accepted(self):
        from horilla.horilla_middlewares import set_selected_company
        from horilla_api.api_serializers.employee.serializers import (
            EmployeeBankDetailsSerializer,
        )

        set_selected_company(self.company_a.pk)
        field = EmployeeBankDetailsSerializer().fields["employee_id"]
        people = field.get_queryset()
        self.assertFalse(people.filter(pk=self.other.pk).exists())
        self.assertTrue(people.filter(pk=self.colleague.pk).exists())
        self.assertTrue(Employee._base_manager.filter(pk=self.other.pk).exists())
