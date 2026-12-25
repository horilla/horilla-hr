"""
The permission for the action, not for the page.

A write passes with ``add_<model>`` (create) or ``change_<model>`` (edit) or
with the rule the view declares. A ``view_`` permission, a login alone or the
add permission on an edit do not pass. Each refusal has a control: the user
with the right permission still does the job.
"""

from datetime import date, timedelta
from unittest import mock

from django.apps import apps
from django.contrib.auth.models import Permission
from django.test import RequestFactory
from django.urls import reverse

from horilla.tests.security.base import SecurityProofCase

HX = {"HTTP_HX_REQUEST": "true"}


def perms(*names):
    return [
        Permission.objects.get(
            content_type__app_label=name.split(".")[0], codename=name.split(".")[1]
        )
        for name in names
    ]


class Base(SecurityProofCase):
    def grant(self, persona, *names):
        """A client for ``persona`` who holds exactly the named permissions."""
        self.users[persona].user_permissions.set(perms(*names))
        return self.client_as(persona)

    def body(self, response):
        return response.content.decode(errors="ignore")


class WriteRuleTest(Base):
    """The shared rule itself, on the job position form of the settings."""

    def setUp(self):
        from base.models import Department, JobPosition

        self.JobPosition = JobPosition
        self.department = Department.objects.create(department="Rule Dept")
        self.department.company_id.add(self.company_a)
        self.data = {
            "department_id": self.department.id,
            "job_position": "Rule Position",
            "company_id": self.company_a.id,
        }

    def exists(self, name="Rule Position"):
        return self.JobPosition.objects.filter(job_position=name).exists()

    def test_view_permission_does_not_create(self):
        client = self.grant("employee", "base.view_jobposition")
        response = client.post(reverse("job-position-create-form"), self.data, **HX)
        self.assertFalse(self.exists(), response.status_code)
        self.assertDenied(response)

    def test_view_permission_does_not_create_on_the_old_page(self):
        client = self.grant("employee", "base.view_jobposition")
        client.post(reverse("job-position-view"), self.data, **HX)
        self.assertFalse(self.exists())

    def test_control_add_permission_creates(self):
        client = self.grant("employee", "base.view_jobposition", "base.add_jobposition")
        client.post(reverse("job-position-create-form"), self.data, **HX)
        self.assertTrue(self.exists())

    def position(self):
        position = self.JobPosition.objects.create(
            job_position="Old Name", department_id=self.department
        )
        position.company_id.add(self.company_a)
        return position

    def test_add_permission_does_not_edit(self):
        position = self.position()
        client = self.grant("employee", "base.view_jobposition", "base.add_jobposition")
        response = client.post(
            reverse("job-position-update-form", args=[position.pk]),
            {**self.data, "job_position": "New Name"},
            **HX,
        )
        position.refresh_from_db()
        self.assertEqual(position.job_position, "Old Name")
        self.assertDenied(response)

    def test_control_change_permission_edits(self):
        position = self.position()
        client = self.grant(
            "employee", "base.view_jobposition", "base.change_jobposition"
        )
        client.post(
            reverse("job-position-update-form", args=[position.pk]),
            {**self.data, "job_position": "New Name"},
            **HX,
        )
        position.refresh_from_db()
        self.assertEqual(position.job_position, "New Name")

    def decide(self, rules, model_label, editing=False, held=()):
        """The decision of the rule for a POST that passed ``rules``."""
        from horilla import write_rules

        user = self.users["employee"]
        user.user_permissions.set(perms(*held))
        user = type(user).objects.get(pk=user.pk)
        request = RequestFactory().post("/")
        request.user = user
        for name, rule_perms in rules:
            write_rules.declare_write_rule(request, name, rule_perms)
        model = apps.get_model(model_label)
        instance = model(pk=1) if editing else None
        return write_rules.form_write_allowed(request, model, instance)

    def test_which_declared_rules_count(self):
        view = [("permission_required", ("base.view_jobposition",))]
        add = [("permission_required", ("base.add_jobposition",))]
        other = [("permission_required", ("base.change_department",))]
        role_view = [("manager_can_enter", ("base.view_jobposition",))]
        role = [("manager_can_enter", ("base.add_jobposition",))]
        label = "base.JobPosition"
        self.assertFalse(self.decide([], label))
        self.assertFalse(self.decide(view, label, held=["base.view_jobposition"]))
        self.assertTrue(self.decide(add, label, held=["base.add_jobposition"]))
        self.assertFalse(
            self.decide(add, label, editing=True, held=["base.add_jobposition"])
        )
        # a permission of another model that the view declares wins
        self.assertTrue(
            self.decide(other, label, editing=True, held=["base.change_department"])
        )
        # a role rule wins, unless it is named with a view permission
        self.assertTrue(self.decide(role, label, editing=True))
        self.assertFalse(self.decide(role_view, label))
        self.assertTrue(self.decide([("own rule: own request", ())], label))

    def test_requests_outside_the_rule(self):
        from horilla import write_rules

        request = RequestFactory().get("/")
        request.user = self.users["employee"]
        self.assertFalse(write_rules.is_guarded_write(request))
        from django.contrib.auth.models import AnonymousUser

        request = RequestFactory().post("/")
        request.user = AnonymousUser()
        self.assertFalse(write_rules.is_guarded_write(request))


class SettingsFormsTest(Base):
    def test_view_permission_does_not_write_asset_categories(self):
        from asset.models import AssetCategory

        category = AssetCategory.objects.create(
            asset_category_name="Laptops", asset_category_description="d"
        )
        client = self.grant("employee", "asset.view_assetcategory", "asset.view_asset")
        data = {
            "asset_category_name": "Renamed",
            "asset_category_description": "d",
            "company_id": self.company_a.id,
        }
        for url in (
            reverse("asset-category-creation"),
            reverse("asset-category-update", args=[category.pk]),
            reverse("asset-category-duplicate", args=[category.pk]),
        ):
            self.assertDenied(client.post(url, data, **HX), url)
        self.assertEqual(
            list(AssetCategory.objects.values_list("asset_category_name", flat=True)),
            ["Laptops"],
        )
        self.assertDenied(
            client.post(reverse("duplicate-asset", args=[1]), {"asset_name": "x"}, **HX)
        )

    def test_control_asset_permissions_write_categories(self):
        from asset.models import AssetCategory

        client = self.grant(
            "employee", "asset.view_assetcategory", "asset.add_assetcategory"
        )
        client.post(
            reverse("asset-category-creation"),
            {
                "asset_category_name": "Phones",
                "asset_category_description": "d",
                "company_id": self.company_a.id,
            },
            **HX,
        )
        self.assertTrue(
            AssetCategory.objects.filter(asset_category_name="Phones").exists()
        )

    def test_view_permission_does_not_write_the_attendance_condition(self):
        from attendance.models import AttendanceValidationCondition as Condition

        client = self.grant("employee", "attendance.view_attendancevalidationcondition")
        data = {
            "validation_at_work": "09:00",
            "minimum_overtime_to_approve": "00:30",
            "overtime_cutoff": "02:00",
            "auto_approve_ot": "on",
            "company_id": self.company_a.id,
        }
        response = client.post(reverse("break-point-create-form"), data, **HX)
        self.assertDenied(response)
        self.assertEqual(Condition.objects.count(), 0)

    def test_control_add_permission_reaches_the_attendance_condition_form(self):
        client = self.grant(
            "employee",
            "attendance.view_attendancevalidationcondition",
            "attendance.add_attendancevalidationcondition",
        )
        response = client.post(reverse("break-point-create-form"), {}, **HX)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("You don't have permission", self.body(response))

    def test_view_permission_does_not_change_the_currency(self):
        from payroll.models.tax_models import PayrollSettings

        data = {
            "currency_symbol": "ZZ",
            "position": "postfix",
            "company_id": self.company_a.id,
        }
        client = self.grant("employee", "payroll.view_payrollsettings")
        client.post(reverse("payroll-settings"), data, **HX)
        symbols = PayrollSettings.objects.entire().values_list(
            "currency_symbol", flat=True
        )
        self.assertNotIn("ZZ", list(symbols))

    def test_control_change_permission_changes_the_currency(self):
        from payroll.models.tax_models import PayrollSettings

        data = {
            "currency_symbol": "ZZ",
            "position": "postfix",
            "company_id": self.company_a.id,
        }
        client = self.grant(
            "employee",
            "payroll.view_payrollsettings",
            "payroll.change_payrollsettings",
            "payroll.add_payrollsettings",
        )
        client.post(reverse("payroll-settings"), data, **HX)
        symbols = PayrollSettings.objects.entire().values_list(
            "currency_symbol", flat=True
        )
        self.assertIn("ZZ", list(symbols))


class SmallCreateFormsTest(Base):
    """The "Create ..." choice inside another form."""

    def links(self, client, page):
        import re

        response = client.get(reverse(page), **HX)
        text = self.body(response).replace("&amp;", "&")
        return re.findall(r'hx-get="(/[^"]*dynamic[^"]*)"', text), text

    def create(self, client, page, label, data):
        model = apps.get_model(label)
        before = model._base_manager.count()
        links, text = self.links(client, page)
        self.assertTrue(links, "the request form has no small create form")
        response = client.post(links[0], data, **HX)
        return response, model._base_manager.count() - before, text

    def test_employee_does_not_create_a_work_type(self):
        response, new, text = self.create(
            self.client_as("employee"),
            "work-type-request",
            "base.WorkType",
            {"work_type": "Invented"},
        )
        self.assertEqual(new, 0)
        self.assertDenied(response)
        self.assertNotIn('value="dynamic_create"', text)

    def test_employee_does_not_create_a_shift(self):
        response, new, text = self.create(
            self.client_as("employee"),
            "shift-request",
            "base.EmployeeShift",
            {
                "employee_shift": "Invented",
                "weekly_full_time": "40:00",
                "full_time": "200:00",
            },
        )
        self.assertEqual(new, 0)
        self.assertDenied(response)
        self.assertNotIn('value="dynamic_create"', text)

    def test_control_add_permission_creates_a_work_type(self):
        client = self.grant("employee", "base.add_worktype")
        response, new, text = self.create(
            client, "work-type-request", "base.WorkType", {"work_type": "Hybrid Two"}
        )
        self.assertEqual(new, 1, response.status_code)
        self.assertIn('value="dynamic_create"', text)


class SingleRoutesTest(Base):
    def loan(self):
        from payroll.models.models import LoanAccount

        today = date.today()
        self.client_as("superuser").post(
            "/payroll/create-loan/",
            {
                "title": "L",
                "employee_id": self.employee.pk,
                "type": "loan",
                "loan_amount": 1000,
                "provided_date": str(today),
                "installment_start_date": str(today + timedelta(days=40)),
                "installments": 4,
                "installment_amount": 250,
                "description": "d",
            },
            **HX,
        )
        loan = LoanAccount.objects.entire().first()
        self.assertIsNotNone(loan, "the loan of the test was not created")
        return loan

    def installments(self, loan):
        return list(
            loan.deduction_ids.order_by("one_time_date").values_list(
                "amount", flat=True
            )
        )

    def edit_installment(self, client, loan):
        first = loan.deduction_ids.order_by("one_time_date").first()
        return client.post(
            f"/payroll/edit-installment-amount/?loan_id={loan.pk}&ded_id={first.pk}",
            {"amount": "1"},
            **HX,
        )

    def test_view_permission_does_not_rewrite_a_repayment_plan(self):
        loan = self.loan()
        before = self.installments(loan)
        client = self.grant("colleague", "payroll.view_loanaccount")
        self.assertDenied(self.edit_installment(client, loan))
        self.assertEqual(self.installments(loan), before)

    def test_control_change_permission_rewrites_a_repayment_plan(self):
        loan = self.loan()
        before = self.installments(loan)
        client = self.grant(
            "colleague", "payroll.view_loanaccount", "payroll.change_loanaccount"
        )
        self.edit_installment(client, loan)
        self.assertNotEqual(self.installments(loan), before)

    def faq_rows(self):
        import json

        with open("load_data/faq.json") as handle:
            return json.load(handle)[:3]

    def faq_ids(self):
        return [row["pk"] for row in self.faq_rows()]

    def test_employee_does_not_load_the_sample_faqs(self):
        from helpdesk.models import FAQ

        before = FAQ.objects.entire().count()
        response = self.client_as("employee").post(
            reverse("load-faqs"), {str(pk): "on" for pk in self.faq_ids()}, **HX
        )
        self.assertDenied(response)
        self.assertEqual(FAQ.objects.entire().count(), before)

    def test_control_add_permission_loads_the_sample_faqs(self):
        from helpdesk.models import FAQ

        before = FAQ.objects.entire().count()
        client = self.grant(
            "employee",
            "helpdesk.add_faq",
            "helpdesk.add_faqcategory",
            "helpdesk.view_faq",
        )
        client.post(
            reverse("load-faqs"), {str(pk): "on" for pk in self.faq_ids()}, **HX
        )
        self.assertGreater(FAQ.objects.entire().count(), before)

    def test_the_sample_faqs_load_when_their_author_does_not_exist(self):
        """The sample files name an author by number; the loader is the author."""
        import json

        from helpdesk.models import FAQ

        read = json.load

        def by_an_unknown_author(handle):
            rows = read(handle)
            for row in rows:
                row["fields"].update(created_by=987654321, modified_by=987654321)
            return rows

        first = self.faq_rows()[0]
        with mock.patch("json.load", by_an_unknown_author):
            self.client_as("superuser").post(
                reverse("load-faqs"), {str(first["pk"]): "on"}, **HX
            )
        faq = FAQ.objects.entire().get(question=first["fields"]["question"])
        self.assertEqual(faq.created_by, self.users["superuser"])
        self.assertEqual(faq.modified_by, self.users["superuser"])

    def switch(self, client, label):
        from base.models import IntegrationApps

        response = client.post(
            reverse("enable-integration") + f"?app_label={label}", {"is_enabled": "on"}
        )
        rows = IntegrationApps._base_manager.filter(app_label=label, is_enabled=True)
        return response, rows.count()

    def test_view_permission_does_not_switch_an_integration(self):
        client = self.grant(
            "employee",
            "horilla_meet.view_googlecloudcredential",
            "whatsapp.view_whatsappcredientials",
        )
        for label in ("horilla_meet", "whatsapp", "linkedin"):
            self.assertEqual(self.switch(client, label)[1], 0, label)

    def test_an_unknown_integration_is_refused(self):
        response, rows = self.switch(self.client_as("superuser"), "proof_label")
        self.assertEqual(rows, 0)

    def test_control_change_permission_switches_an_integration(self):
        client = self.grant("employee", "whatsapp.change_whatsappcredientials")
        self.assertEqual(self.switch(client, "whatsapp")[1], 1)
        self.assertEqual(self.switch(client, "linkedin")[1], 0)


class PayrollFormsTest(Base):
    def adjustment(self, **changes):
        data = {
            "employee_id": self.employee.id,
            "kind": "arrears",
            "title": "Back",
            "amount": "700",
            "pay_date": "2026-12-05",
            "tax_treatment": "true",
        }
        data.update(changes)
        return data

    def test_add_permission_does_not_confirm_an_entry(self):
        from payroll.models.models import PayAdjustment

        client = self.grant("employee", "payroll.add_payadjustment")
        client.post(
            "/payroll/create-pay-adjustment/", self.adjustment(status="approved"), **HX
        )
        entry = PayAdjustment.objects.entire().first()
        self.assertNotEqual(entry and entry.status, "approved")

    def test_control_add_permission_writes_a_draft(self):
        from payroll.models.models import PayAdjustment

        client = self.grant("employee", "payroll.add_payadjustment")
        client.post(
            "/payroll/create-pay-adjustment/", self.adjustment(status="draft"), **HX
        )
        entry = PayAdjustment.objects.entire().first()
        self.assertEqual(entry and entry.status, "draft")

    def test_control_change_permission_confirms_an_entry(self):
        from payroll.models.models import PayAdjustment

        client = self.grant(
            "hr_manager", "payroll.add_payadjustment", "payroll.change_payadjustment"
        )
        client.post(
            "/payroll/create-pay-adjustment/", self.adjustment(status="approved"), **HX
        )
        entry = PayAdjustment.objects.entire().first()
        self.assertEqual(entry and entry.status, "approved")

    def test_add_permission_does_not_edit_an_entry(self):
        from payroll.models.models import PayAdjustment

        entry = PayAdjustment.objects.create(
            employee_id=self.colleague,
            kind="arrears",
            title="x",
            amount=5,
            pay_date=date(2026, 12, 5),
        )
        client = self.grant("employee", "payroll.add_payadjustment")
        response = client.post(
            f"/payroll/update-pay-adjustment/{entry.pk}/",
            self.adjustment(employee_id=self.colleague.id, amount="9999"),
            **HX,
        )
        entry.refresh_from_db()
        self.assertEqual(entry.amount, 5)
        self.assertDenied(response)

    def test_add_permission_does_not_edit_pay_components(self):
        from payroll.models.models import Allowance, Deduction
        from payroll.models.tax_models import FilingStatus

        allowance = Allowance.objects.create(title="HRA", amount=100, is_fixed=True)
        deduction = Deduction.objects.create(title="PF", amount=10, is_fixed=True)
        status = FilingStatus.objects.create(
            filing_status="Single", based_on="basic_pay", company_id=self.company_a
        )
        client = self.grant(
            "employee",
            "payroll.add_allowance",
            "payroll.add_deduction",
            "payroll.add_filingstatus",
            "payroll.add_taxbracket",
        )
        for url in (
            f"/payroll/update-allowance/{allowance.pk}/",
            f"/payroll/update-deduction/{deduction.pk}/",
            f"/payroll/filing-status-update/{status.pk}/",
        ):
            response = client.post(url, {"title": "HACK", "amount": "8888"}, **HX)
            self.assertDenied(response, url)
        allowance.refresh_from_db()
        self.assertEqual((allowance.title, allowance.amount), ("HRA", 100))

    def test_control_change_permission_reaches_the_allowance_form(self):
        from payroll.models.models import Allowance

        allowance = Allowance.objects.create(title="HRA", amount=100, is_fixed=True)
        client = self.grant(
            "employee", "payroll.add_allowance", "payroll.change_allowance"
        )
        response = client.post(
            f"/payroll/update-allowance/{allowance.pk}/", {"title": ""}, **HX
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("You don't have permission", self.body(response))

    def test_duplicate_in_a_structure_needs_the_structure_permission(self):
        from payroll.models.models import Allowance

        allowance = Allowance.objects.create(title="HRA", amount=100, is_fixed=True)
        url = f"/payroll/duplicate-structure-allowance/1/{allowance.pk}/"
        client = self.grant(
            "employee", "payroll.add_allowance", "payroll.change_allowance"
        )
        before = Allowance.objects.count()
        self.assertDenied(client.post(url, {"title": "HRA2"}, **HX))
        self.assertEqual(Allowance.objects.count(), before)
        client = self.grant(
            "employee", "payroll.add_allowance", "payroll.change_salarystructure"
        )
        response = client.post(url, {"title": ""}, **HX)
        self.assertNotIn("You don't have permission", self.body(response))

    def test_a_tax_bracket_of_another_company_is_not_found(self):
        from payroll.models.tax_models import FilingStatus, TaxBracket

        theirs = FilingStatus.objects.create(
            filing_status="Theirs", based_on="basic_pay", company_id=self.company_b
        )
        ours = FilingStatus.objects.create(
            filing_status="Ours", based_on="basic_pay", company_id=self.company_a
        )
        bracket = TaxBracket.objects.create(
            filing_status_id=theirs, min_income=0, max_income=100, tax_rate=5
        )
        own = TaxBracket.objects.create(
            filing_status_id=ours, min_income=0, max_income=100, tax_rate=5
        )
        client = self.grant(
            "employee", "payroll.add_taxbracket", "payroll.change_taxbracket"
        )
        session = client.session
        session["selected_company"] = str(self.company_a.id)
        session.save()
        data = {"min_income": 0, "max_income": 100, "tax_rate": 77}
        client.post(
            f"/payroll/tax-bracket-update/{bracket.pk}/",
            {**data, "filing_status_id": ours.pk},
            **HX,
        )
        bracket.refresh_from_db()
        self.assertEqual(
            (bracket.tax_rate, bracket.filing_status_id_id), (5, theirs.pk)
        )
        # control: a bracket of the own company
        client.post(
            f"/payroll/tax-bracket-update/{own.pk}/",
            {**data, "filing_status_id": ours.pk},
            **HX,
        )
        own.refresh_from_db()
        self.assertEqual(own.tax_rate, 77)


class TemplateAdminPagesTest(Base):
    def setUp(self):
        from horilla_dbtemplate.models import Template

        self.template = Template(name="proof/none.html", content="ORIGINALTEXT")
        self.template.save(skip_validation=True)
        self.template.content = "SECONDTEXT"
        self.template.save(skip_validation=True)
        self.base = f"/admin/horilla_dbtemplate/template/{self.template.pk}/"
        self.staff = self.users["colleague"]
        self.staff.is_staff = True
        self.staff.save()

    TEXT = "X{{ 7|add:7 }}Y[{{ request.user.username }}][{{ user.username }}]"

    def test_staff_without_permission_gets_no_custom_page(self):
        client = self.client_as("colleague")
        self.assertEqual(
            client.post(self.base + "preview/", {"content": self.TEXT}).status_code, 403
        )
        self.assertEqual(client.get(self.base + "diff/").status_code, 403)
        self.assertEqual(client.post(self.base + "restore/1/").status_code, 403)
        self.assertEqual(client.get(self.base + "unlock/").status_code, 403)
        self.template.refresh_from_db()
        self.assertEqual(self.template.content, "SECONDTEXT")

    def test_template_permissions_do_not_open_the_preview(self):
        client = self.grant(
            "colleague",
            "horilla_dbtemplate.view_template",
            "horilla_dbtemplate.change_template",
        )
        self.assertEqual(
            client.post(self.base + "preview/", {"content": self.TEXT}).status_code, 403
        )
        # control: the pages of the permission
        self.assertEqual(client.get(self.base + "diff/").status_code, 200)
        client.post(self.base + "restore/1/")
        self.template.refresh_from_db()
        self.assertEqual(self.template.content, "ORIGINALTEXT")

    def test_control_superuser_preview_has_no_live_user(self):
        self.super_user.is_staff = True
        self.super_user.save()
        response = self.client_as("superuser").post(
            self.base + "preview/", {"content": self.TEXT}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("X14Y[][]", self.body(response))


class RegularisationScopeTest(Base):
    """A sheet of stated month totals is a write on attendance."""

    DAY = date.today() - timedelta(days=3)

    def upload(self, target):
        import io

        import pandas as pd
        from django.core.files.uploadedfile import SimpleUploadedFile

        from attendance import urls
        from attendance.models import AttendanceSummaryOverride as Override

        route = [
            str(entry.pattern)
            for entry in urls.urlpatterns
            if getattr(entry.callback, "__name__", "") == "regularisation_import"
        ][0]
        badge = f"BG{target.pk}"
        type(target).objects.filter(pk=target.pk).update(badge_id=badge)
        for present in (1, 0):
            sheet = io.BytesIO()
            row = {
                "Badge ID": badge,
                "Present": present,
                "Paid Leave": 0,
                "Unpaid Leave": 0,
                "Absent": 0,
            }
            pd.DataFrame([row]).to_excel(sheet, index=False)
            self.client_as("manager_of_one").post(
                "/attendance/" + route,
                {
                    "from_date": str(self.DAY),
                    "to_date": str(self.DAY),
                    "regularisation_file": SimpleUploadedFile(
                        "sheet.xlsx", sheet.getvalue()
                    ),
                },
            )
            written = Override._base_manager.filter(employee_id=target).count()
            if written:
                return written
        return 0

    def test_view_permission_does_not_widen_the_sheet(self):
        self.users["manager_of_one"].user_permissions.set(
            perms("attendance.view_attendance")
        )
        self.assertEqual(self.upload(self.colleague), 0)
        self.assertEqual(self.upload(self.manager), 0)

    def test_control_manager_states_the_month_of_a_report(self):
        self.users["manager_of_one"].user_permissions.set(
            perms("attendance.view_attendance")
        )
        self.assertEqual(self.upload(self.report), 1)

    def test_control_change_permission_states_any_month(self):
        self.users["manager_of_one"].user_permissions.set(
            perms("attendance.change_attendance")
        )
        self.assertEqual(self.upload(self.colleague), 1)
