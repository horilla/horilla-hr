"""
Reports ask for the view permission of the records they show.

Each refusal has a control: the holder of the right permission still gets
the report.
"""

import datetime
import json

from django.contrib.auth.models import Permission
from django.urls import reverse

from horilla.testkit.factories import (
    make_available_leave,
    make_candidate,
    make_contract,
    make_leave_request,
    make_leave_type,
    make_payslip,
    make_recruitment,
    make_resignation,
)
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()
ALL_TIME = "period_preset=all_time&employment_status=all"

LOAN = "WP8LOAN-medical-advance"
CLAIM = "WP8CLAIM-therapy-sessions"
CONTRACT = "WP8CONTRACT-fixed-term"
LEAVE_TYPE = "WP8 Sick Leave"
BALANCE = "37.25"
NET_PAY = "4064.57"
ASSET = "WP8LAPTOP"
CANDIDATE = "Wp8 Candidate Person"


def grant(user, *names):
    for name in names:
        app, code = name.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app, codename=code)
        )


def text(response):
    if hasattr(response, "streaming_content"):
        return b"".join(response.streaming_content).decode(errors="ignore")
    return response.content.decode(errors="ignore")


def data_url(slug, extra=ALL_TIME):
    return reverse("standard-report-data", args=[slug]) + "?" + extra


def drill_url(slug, extra=ALL_TIME):
    return reverse("standard-report-drilldown", args=[slug]) + "?" + extra


def refused(response):
    """Refused: an error status, or a redirect away from the page."""
    return response.status_code in (301, 302, 401, 403, 404)


class ReportDataCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from asset.models import Asset, AssetAssignment, AssetCategory, AssetLot
        from payroll.models.models import LoanAccount, Reimbursement

        LoanAccount.objects.bulk_create(
            [
                LoanAccount(
                    title=LOAN,
                    employee_id=cls.colleague,
                    type="loan",
                    loan_amount=43210,
                    provided_date=TODAY - datetime.timedelta(days=40),
                    installments=10,
                    installment_amount=4321,
                    installment_start_date=TODAY + datetime.timedelta(days=20),
                )
            ]
        )
        Reimbursement.objects.bulk_create(
            [
                Reimbursement(
                    title=CLAIM,
                    employee_id=cls.colleague,
                    type="reimbursement",
                    allowance_on=TODAY,
                    amount=765.5,
                    status="requested",
                )
            ]
        )
        Reimbursement.objects.entire().update(
            created_at=datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=3)
        )
        make_contract(
            employee=cls.colleague,
            start_date=TODAY - datetime.timedelta(days=300),
            name=CONTRACT,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        leave_type = make_leave_type(name=LEAVE_TYPE)
        make_available_leave(
            employee=cls.colleague, leave_type=leave_type, available=37.25
        )
        make_leave_request(
            employee=cls.colleague,
            leave_type=leave_type,
            start_date=TODAY,
            end_date=TODAY,
        )
        make_payslip(
            employee=cls.colleague,
            start_date=TODAY.replace(day=1),
            end_date=TODAY,
            gross_pay=5173.53,
            net_pay=4064.57,
        )
        category = AssetCategory.objects.create(asset_category_name="WP8CAT")
        category.company_id.add(cls.company_a)
        lot = AssetLot.objects.create(lot_number="WP8LOT")
        lot.company_id.add(cls.company_a)
        asset = Asset.objects.create(
            asset_name=ASSET,
            asset_tracking_id="WP8SER-0001",
            asset_purchase_date=TODAY,
            asset_purchase_cost=1000,
            asset_category_id=category,
            asset_lot_number_id=lot,
            asset_status="In use",
        )
        AssetAssignment.objects.bulk_create(
            [
                AssetAssignment(
                    asset_id=asset,
                    assigned_to_employee_id=cls.colleague,
                    assigned_by_employee_id=cls.hr,
                    assigned_date=TODAY,
                )
            ]
        )
        recruitment = make_recruitment(company=cls.company_a)
        make_candidate(
            recruitment=recruitment, email="wp8cand@elsewhere.test", name=CANDIDATE
        )
        make_resignation(
            employee=cls.report,
            planned_to_leave_on=TODAY + datetime.timedelta(days=40),
        )


class ReportPermissionTests(ReportDataCase):
    def _all_routes_refuse(self, client, slug):
        export = (
            reverse("standard-report-export", args=[slug]) + "?format=csv&" + ALL_TIME
        )
        for url in (
            data_url(slug),
            drill_url(slug),
            reverse("standard-report-kpis", args=[slug]),
            export,
        ):
            self.assertEqual(client.get(url).status_code, 403, url)
        page = client.get(reverse("standard-report-detail", args=[slug]))
        self.assertTrue(refused(page), slug)

    def test_loan_ledger_needs_the_loan_permission(self):
        grant(self.employee_user, "payroll.view_payslip")
        grant(self.report_user, "payroll.view_loanaccount")
        self._all_routes_refuse(self.client_as("employee"), "loan-advance-ledger")
        control = self.client_as("report").get(data_url("loan-advance-ledger"))
        self.assertEqual(control.status_code, 200)
        self.assertIn(LOAN, text(control))

    def test_claim_register_needs_the_claim_permission(self):
        grant(self.employee_user, "payroll.view_payslip")
        grant(self.report_user, "payroll.view_reimbursement")
        self._all_routes_refuse(self.client_as("employee"), "reimbursement-register")
        control = self.client_as("report").get(data_url("reimbursement-register"))
        self.assertEqual(control.status_code, 200)
        self.assertIn(CLAIM, text(control))

    def test_payroll_readiness_needs_contract_and_bank_permissions(self):
        grant(self.employee_user, "payroll.view_contract")
        grant(self.manager_user, "payroll.view_payslip")
        grant(
            self.report_user,
            "payroll.view_contract",
            "employee.view_employeebankdetails",
        )
        self._all_routes_refuse(self.client_as("employee"), "payroll-readiness")
        self._all_routes_refuse(self.client_as("manager_of_one"), "payroll-readiness")
        control = self.client_as("report").get(data_url("payroll-readiness"))
        self.assertEqual(control.status_code, 200)

    def test_leave_balances_need_the_balance_permission(self):
        grant(self.employee_user, "leave.view_leaverequest")
        grant(self.report_user, "leave.view_availableleave")
        client = self.client_as("employee")
        self._all_routes_refuse(client, "leave-liability")
        self._all_routes_refuse(client, "leave-utilization")
        pivot = client.get(reverse("leave-pivot") + "?model=available_leave")
        self.assertTrue(refused(pivot))
        self.assertNotIn(BALANCE, text(pivot))
        options = client.get(
            reverse("leave-filter-options") + "?model=available_leave&field=employee"
        )
        self.assertTrue(refused(options))
        self.assertNotIn("Colleague", text(options))
        # the same user keeps the leave request dataset
        own = client.get(reverse("leave-pivot") + "?model=leave_request")
        self.assertEqual(own.status_code, 200)
        self.assertIn(LEAVE_TYPE, text(own))

        holder = self.client_as("report")
        control = holder.get(reverse("leave-pivot") + "?model=available_leave")
        self.assertEqual(control.status_code, 200)
        self.assertIn(BALANCE, text(control))
        control = holder.get(
            drill_url(
                "leave-liability",
                ALL_TIME + "&dimension=leave_type&value=" + LEAVE_TYPE,
            )
        )
        self.assertEqual(control.status_code, 200)
        self.assertIn("Colleague", text(control))
        self.assertTrue(refused(holder.get(reverse("leave-pivot"))))

    def test_leave_explorer_page_offers_only_the_allowed_datasets(self):
        grant(self.employee_user, "leave.view_leaverequest")
        grant(self.report_user, "leave.view_availableleave")
        page = self.client_as("employee").get(reverse("leave-report"))
        self.assertEqual(page.status_code, 200)
        self.assertIn('<option value="leave_request"', text(page))
        self.assertNotIn('<option value="available_leave"', text(page))
        page = self.client_as("report").get(reverse("leave-report"))
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('<option value="leave_request"', text(page))
        self.assertIn('<option value="available_leave"', text(page))
        self.assertTrue(
            refused(self.client_as("colleague").get(reverse("leave-report")))
        )

    def test_saved_layouts_follow_the_dataset_permission(self):
        grant(self.employee_user, "leave.view_leaverequest")
        client = self.client_as("employee")
        url = reverse("report-templates-list")
        from report.models import ReportTemplate

        for slug in ("leave_report_available_leave", "leave_report_leave_request"):
            ReportTemplate.objects.create(
                report_slug=slug,
                name="WP8 layout",
                config={},
                visibility=ReportTemplate.VISIBILITY_COMPANY,
            )
        denied = client.get(url + "?report_slug=leave_report_available_leave")
        self.assertEqual(denied.json()["templates"], [])
        allowed = client.get(url + "?report_slug=leave_report_leave_request")
        self.assertEqual(len(allowed.json()["templates"]), 1)

    def test_asset_holders_need_the_assignment_permission(self):
        grant(self.employee_user, "employee.view_employee")
        grant(self.manager_user, "asset.view_asset")
        grant(self.report_user, "asset.view_asset", "asset.view_assetassignment")
        self._all_routes_refuse(self.client_as("employee"), "asset-register")
        asset_only = self.client_as("manager_of_one")
        self._all_routes_refuse(asset_only, "asset-register")
        for name in ("asset-pivot", "asset-filter-options", "asset-report"):
            response = asset_only.get(reverse(name) + "?field=asset_user")
            self.assertTrue(refused(response), name)
            self.assertNotIn(ASSET, text(response))
        holder = self.client_as("report")
        control = holder.get(data_url("asset-register"))
        self.assertEqual(control.status_code, 200)
        self.assertIn(ASSET, text(control))
        control = holder.get(reverse("asset-pivot"))
        self.assertEqual(control.status_code, 200)
        self.assertIn(ASSET, text(control))
        self.assertEqual(holder.get(reverse("asset-report")).status_code, 200)

    def test_contracts_need_the_contract_permission(self):
        """HR follows visas and documents without the pay contracts: the rows
        of the contracts are left out for a viewer who may not see them."""
        grant(self.employee_user, "employee.view_employee")
        self._all_routes_refuse(self.client_as("employee"), "visa-contract-expiry")
        self._all_routes_refuse(self.client_as("employee"), "document-expiry-aging")
        grant(self.employee_user, "horilla_documents.view_document")
        without = self.client_as("employee").get(data_url("visa-contract-expiry"))
        self.assertEqual(without.status_code, 200)
        self.assertNotIn(CONTRACT, text(without))
        grant(
            self.report_user,
            "employee.view_employee",
            "payroll.view_contract",
            "horilla_documents.view_document",
        )
        control = self.client_as("report").get(data_url("visa-contract-expiry"))
        self.assertEqual(control.status_code, 200)
        self.assertIn(CONTRACT, text(control))

    def test_audit_counts_need_the_audit_permission(self):
        grant(self.employee_user, "employee.view_employee")
        self._all_routes_refuse(self.client_as("employee"), "audit-activity")
        grant(self.report_user, "horilla_audit.view_audittag")
        control = self.client_as("report").get(data_url("audit-activity"))
        self.assertEqual(control.status_code, 200)

    def test_the_menu_follows_the_reports_a_user_can_open(self):
        from django.test import RequestFactory

        from report.sidebar import menu_accessibility

        request = RequestFactory().get("/")
        request.user = self.employee_user
        self.assertFalse(menu_accessibility(request, None, None))
        for permission in ("payroll.view_loanaccount", "leave.view_availableleave"):
            with self.subTest(permission=permission):
                grant(self.report_user, permission)
                request.user = type(self.report_user).objects.get(
                    pk=self.report_user.pk
                )
                self.assertTrue(menu_accessibility(request, None, None))
                self.report_user.user_permissions.clear()

    def test_candidate_lists_need_the_candidate_permission(self):
        grant(self.employee_user, "recruitment.view_recruitment")
        grant(
            self.report_user,
            "recruitment.view_recruitment",
            "recruitment.view_candidate",
        )
        client = self.client_as("employee")
        for slug in ("pipeline-aging", "quality-of-hire", "recruitment-funnel"):
            self._all_routes_refuse(client, slug)
        pivot = client.get(reverse("recruitment-pivot") + "?model=candidate")
        self.assertTrue(refused(pivot))
        self.assertNotIn("wp8cand@elsewhere.test", text(pivot))
        options = client.get(
            reverse("recruitment-filter-options") + "?model=candidate&field=email"
        )
        self.assertNotIn("wp8cand@elsewhere.test", text(options))
        # the recruitment dataset stays open to this user
        own = client.get(reverse("recruitment-pivot") + "?model=recruitment")
        self.assertEqual(own.status_code, 200)
        holder = self.client_as("report")
        control = holder.get(data_url("pipeline-aging"))
        self.assertEqual(control.status_code, 200)
        control = holder.get(reverse("recruitment-pivot") + "?model=candidate")
        self.assertEqual(control.status_code, 200)
        self.assertIn("wp8cand@elsewhere.test", text(control))

    def test_review_answers_need_the_feedback_permission(self):
        grant(self.employee_user, "pms.view_objective")
        grant(self.report_user, "pms.view_feedback", "pms.view_answer")
        client = self.client_as("employee")
        self.assertTrue(refused(client.get(reverse("pms-pivot") + "?model=feedback")))
        self.assertTrue(
            refused(
                client.get(
                    reverse("pms-filter-options") + "?model=feedback&field=employee"
                )
            )
        )
        self.assertEqual(
            client.get(reverse("pms-pivot") + "?model=objective").status_code, 200
        )
        control = self.client_as("report").get(reverse("pms-pivot") + "?model=feedback")
        self.assertEqual(control.status_code, 200)

    def test_an_unknown_dataset_is_refused(self):
        client = self.client_as("superuser")
        for name in ("leave-pivot", "payroll-pivot", "pms-pivot", "recruitment-pivot"):
            response = client.get(reverse(name) + "?model=no_such_dataset")
            self.assertTrue(refused(response), name)

    def test_every_report_is_in_the_permission_table(self):
        import report.metrics  # noqa: F401
        from report.data_permissions import EXPLORER_PERMISSIONS, REPORT_PERMISSIONS
        from report.registry import _REGISTRY

        self.assertEqual(set(_REGISTRY), set(REPORT_PERMISSIONS))
        named = set()
        for permissions in REPORT_PERMISSIONS.values():
            self.assertTrue(permissions)
            named.update(permissions)
        for datasets in EXPLORER_PERMISSIONS.values():
            for permissions in datasets.values():
                self.assertTrue(permissions)
                named.update(permissions)
        for name in named:
            app, code = name.split(".")
            self.assertTrue(code.startswith("view_"), name)
            self.assertTrue(
                Permission.objects.filter(
                    content_type__app_label=app, codename=code
                ).exists(),
                name,
            )
        for slug, definition in _REGISTRY.items():
            self.assertEqual(definition.permissions, REPORT_PERMISSIONS[slug])

    def test_a_report_outside_the_table_is_not_registered(self):
        from report.registry import ReportDefinition, register

        with self.assertRaises(ValueError):
            register(
                ReportDefinition(
                    slug="wp8-not-listed",
                    name="x",
                    domain="workforce",
                    description="",
                    query_fn=lambda filters: {},
                )
            )


class DrilldownLimitTests(ReportDataCase):
    def test_limit_has_an_upper_bound(self):
        from report.data_permissions import MAX_DRILLDOWN_ROWS, drilldown_limit
        from report.engine import ReportFilters

        filters = ReportFilters(from_date=TODAY, to_date=TODAY)
        self.assertEqual(
            drilldown_limit({"limit": "999999999"}, filters), MAX_DRILLDOWN_ROWS
        )
        self.assertEqual(drilldown_limit({"limit": "25"}, filters), 25)
        self.assertEqual(drilldown_limit({"limit": "-5"}, filters), 1)
        self.assertEqual(drilldown_limit({"limit": "abc"}, filters), 200)
        self.assertEqual(drilldown_limit({}, filters), 200)
        filters.extra["row_limit"] = 5000
        self.assertEqual(drilldown_limit({}, filters), MAX_DRILLDOWN_ROWS)

    def test_drilldowns_take_the_bounded_limit(self):
        client = self.client_as("superuser")
        base = ALL_TIME + "&dimension=department&value=x"
        for slug in (
            "workforce-composition",
            "turnover-attrition",
            "joiners-leavers",
            "exit-analysis",
            "new-hire-90-day-attrition",
            "leave-liability",
            "overtime-analysis",
            "payslip-register",
            "recruitment-funnel",
        ):
            for limit in ("abc", "99999999999999999999", "-1", "1"):
                response = client.get(drill_url(slug, base + "&limit=" + limit))
                self.assertEqual(response.status_code, 200, (slug, limit))
                self.assertLessEqual(len(response.json().get("rows") or []), 1000)

    def test_limit_one_returns_one_row(self):
        from employee.models import EmployeeWorkInformation

        EmployeeWorkInformation.objects.filter(
            employee_id__in=[self.colleague, self.report]
        ).update(location="WP8 Site")
        url = drill_url(
            "workforce-composition",
            ALL_TIME + "&dimension=location&value=WP8%20Site",
        )
        client = self.client_as("superuser")
        self.assertEqual(len(client.get(url).json()["rows"]), 2)
        self.assertEqual(len(client.get(url + "&limit=1").json()["rows"]), 1)


class EmployeeViewOnlyWalk(ReportDataCase):
    """
    A user who holds only the employee view permission walks every report
    route and must meet no pay, loan, claim, contract or balance record.
    """

    NEEDLES = (LOAN, CLAIM, CONTRACT, BALANCE, NET_PAY, "5173.53", "43210", "765.5")

    def _urls(self):
        import report.metrics  # noqa: F401
        from report.data_permissions import EXPLORER_PERMISSIONS
        from report.registry import _REGISTRY
        from report.urls import urlpatterns

        slugs = sorted(_REGISTRY)
        urls = []
        for pattern in urlpatterns:
            route = str(pattern.pattern)
            if "<slug:slug>" in route:
                if "<int:" in route:
                    continue
                for slug in slugs:
                    url = reverse(pattern.name, args=[slug])
                    if route.endswith("export/"):
                        urls.append(url + "?format=csv&" + ALL_TIME)
                    elif route.endswith("drilldown/"):
                        urls.append(url + "?" + ALL_TIME)
                        urls.append(
                            url + "?" + ALL_TIME + "&dimension=department&value=x"
                        )
                        urls.append(url + "?" + ALL_TIME + "&limit=100000")
                    else:
                        urls.append(url + "?" + ALL_TIME)
                continue
            if "<int:" in route:
                urls.append(reverse(pattern.name, args=[1]))
                continue
            url = reverse(pattern.name)
            urls.append(url)
            explorer = pattern.name.split("-")[0]
            if explorer in EXPLORER_PERMISSIONS:
                for model_type in EXPLORER_PERMISSIONS[explorer]:
                    for field in ("employee", "name", "title", "asset_user"):
                        urls.append(f"{url}?model={model_type}&field={field}")
            if pattern.name == "report-templates-list":
                for explorer, datasets in EXPLORER_PERMISSIONS.items():
                    for model_type in datasets:
                        urls.append(f"{url}?report_slug={explorer}_report_{model_type}")
        return urls

    def _walk(self, persona):
        client = self.client_as(persona)
        found = {}
        urls = self._urls()
        for url in urls:
            for extra in ({}, self.HTMX):
                body = text(client.get(url, **extra))
                for needle in self.NEEDLES:
                    if needle in body:
                        found.setdefault(needle, []).append(url)
        return found, len(urls)

    def test_employee_view_only_meets_no_pay_or_balance_data(self):
        grant(self.employee_user, "employee.view_employee")
        found, total = self._walk("employee")
        self.assertGreater(total, 250)
        self.assertEqual(found, {})

    def test_control_the_walk_finds_the_data_for_a_superuser(self):
        found, _total = self._walk("superuser")
        for needle in (LOAN, CLAIM, CONTRACT, BALANCE, NET_PAY):
            self.assertIn(needle, found)

    def test_employee_view_only_keeps_the_employee_reports(self):
        grant(self.employee_user, "employee.view_employee")
        client = self.client_as("employee")
        for slug in ("workforce-composition", "span-of-control", "tenure-longevity"):
            self.assertEqual(client.get(data_url(slug)).status_code, 200, slug)
        pivot = client.get(reverse("employee-pivot"))
        self.assertEqual(pivot.status_code, 200)
        self.assertIn("Colleague Proof", text(pivot))


class CompanyOfTheViewerTests(ReportDataCase):
    """Records without a company of their own, and rows that take a further
    permission, stay in the companies where the viewer holds it."""

    AUDIT = "horilla_audit.view_audittag"

    def setUp(self):
        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        LogEntry.objects.all().delete()
        kind = ContentType.objects.get_for_model(type(self.company_a))
        for user in (self.colleague_user, self.other_user, self.other_user):
            LogEntry.objects.create(
                content_type=kind,
                object_pk="1",
                object_id=1,
                object_repr="x",
                action=1,
                actor=user,
            )

    def _role(self, user, company, *permissions):
        from django.contrib.auth.models import Group

        from base.models import CompanyGroupAssignment

        group = Group.objects.create(name=f"role {user.pk} {company.pk}")
        for name in permissions:
            app, code = name.split(".")
            group.permissions.add(
                Permission.objects.get(content_type__app_label=app, codename=code)
            )
        CompanyGroupAssignment.objects.create(user=user, company=company, group=group)
        user.groups.add(group)

    def _filters(self, user, **attributes):
        from django.test import RequestFactory

        from report.engine import ReportFilters

        request = RequestFactory().get("/")
        request.user = type(user).objects.get(pk=user.pk)
        request.session = {"selected_company": "all"}
        return ReportFilters(
            from_date=TODAY,
            to_date=TODAY + datetime.timedelta(days=60),
            **{"request": request, **attributes},
        )

    def _audited(self, user, **attributes):
        from report.metrics.compliance import audit_activity

        return audit_activity(self._filters(user, **attributes))["kpis"][0]["value"]

    def test_all_my_companies_means_those_with_the_permission(self):
        self._role(self.employee_user, self.company_a, self.AUDIT)
        self._role(self.employee_user, self.company_b, "employee.view_employee")
        self.assertEqual(self._audited(self.employee_user), 1)

    def test_a_company_named_in_the_address_is_not_believed(self):
        self._role(self.employee_user, self.company_a, self.AUDIT)
        named = {"company_id": self.company_b.pk}
        self.assertEqual(self._audited(self.employee_user, **named), 0)
        named = {"company_id": self.company_a.pk}
        self.assertEqual(self._audited(self.employee_user, **named), 1)

    def test_a_superuser_sees_every_company_and_may_name_one(self):
        self.assertEqual(self._audited(self.super_user), 3)
        named = {"company_id": self.company_b.pk}
        self.assertEqual(self._audited(self.super_user, **named), 2)

    def test_nobody_known_means_nothing(self):
        self.assertEqual(self._audited(self.employee_user, request=None), 0)

    def test_the_comparison_period_keeps_the_viewer(self):
        from report.compare import filters_for_compare
        from report.metrics.compliance import _viewer_company_ids

        self._role(self.employee_user, self.company_a, self.AUDIT)
        prior = filters_for_compare(self._filters(self.employee_user), "prior_period")
        self.assertEqual(_viewer_company_ids(prior, self.AUDIT), [self.company_a.pk])

    def test_a_background_run_stays_in_its_companies(self):
        from horilla.horilla_middlewares import current_company_ids

        for company in (self.company_a, self.company_b):
            self._role(self.employee_user, company, self.AUDIT)
        owner = type(self.employee_user).objects.get(pk=self.employee_user.pk)
        token = current_company_ids.set([self.company_a.pk])
        try:
            count = self._audited(self.employee_user, request=None, owner=owner)
        finally:
            current_company_ids.reset(token)
        self.assertEqual(count, 1)

    def test_contract_rows_only_from_companies_with_the_contract_permission(self):
        from report.metrics.compliance import visa_contract_expiry

        both = ("employee.view_employee", "horilla_documents.view_document")
        self._role(self.employee_user, self.company_a, *both)
        self._role(self.employee_user, self.company_b, *both, "payroll.view_contract")
        report = visa_contract_expiry(self._filters(self.employee_user))
        self.assertNotIn(CONTRACT, str(report))
        self._role(self.report_user, self.company_a, *both, "payroll.view_contract")
        report = visa_contract_expiry(self._filters(self.report_user))
        self.assertIn(CONTRACT, str(report))
