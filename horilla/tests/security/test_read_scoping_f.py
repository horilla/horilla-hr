"""Read-side scoping (stream F, Medium findings): lists, detail views and tab
fragments that returned other employees' records to any signed-in user.

The target employee is ``report``. Allowed: ``report`` (the owner, where the
route is theirs to open), ``manager_of_one`` (the real reporting manager) and
HR holding the permission. Refused: ``employee`` (unrelated),
``other_team_manager`` (manages someone else) and the other company's employee.
"""

from __future__ import annotations

import datetime

from django.contrib.auth.models import Permission
from django.urls import reverse

from attendance.models import (
    Attendance,
    AttendanceLateComeEarlyOut,
    AttendanceOverTime,
    PunchFixRequest,
)
from base.models import (
    PenaltyAccounts,
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    ShiftRequest,
    WorkType,
    WorkTypeRequest,
)
from employee.models import (
    Actiontype,
    DisciplinaryAction,
    EmployeeNote,
    EmployeeWorkInformation,
)
from horilla.testkit.factories import make_attendance, make_shift
from horilla.tests.security.test_accounts_and_profiles import NAME, SiblingRouteBase
from recruitment.models import Recruitment

TODAY = datetime.date.today()
REFUSED = ("employee", "other_team_manager", "other_company_employee")


class ReadScopeBase(SiblingRouteBase):
    """``check`` with a configurable needle (the record's own marker)."""

    def opens(self, persona, url, needle=NAME):
        response = self.get(persona, url)
        self.assertEqual(response.status_code, 200, (persona, url))
        body = response.content.decode(errors="ignore")
        self.assertIn(needle, body, f"{persona} should see {needle!r} at {url}")
        self.assertNotIn("oh-404__title", body)

    def refused(self, persona, url, needle=NAME):
        response = self.get(persona, url)
        self.assertNotEqual(response.status_code, 500, (persona, url))
        self.assertNotLeaked(response, needle)

    def check(  # noqa: D102 (same name as the base helper, adds the needle)
        self,
        url,
        allowed=("manager_of_one", "hr_manager"),
        needle=NAME,
        refused=REFUSED,
    ):
        for persona in allowed:
            with self.subTest(allowed=persona, url=url):
                self.opens(persona, url, needle)
        for persona in refused:
            with self.subTest(refused=persona, url=url):
                self.refused(persona, url, needle)


class AttendanceReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.attendance = make_attendance(
            employee=cls.report,
            attendance_date=TODAY - datetime.timedelta(days=2),
            validated=False,
        )
        Attendance.objects.filter(pk=cls.attendance.pk).update(is_validate_request=True)
        # one that is neither late nor early, for the on-time list
        cls.on_time = make_attendance(
            employee=cls.report,
            attendance_date=TODAY - datetime.timedelta(days=5),
            validated=True,
        )
        cls.account = AttendanceOverTime.objects.create(
            employee_id=cls.report,
            month="january",
            year="2026",
            worked_hours="40:00",
            overtime="01:00",
        )
        cls.late = AttendanceLateComeEarlyOut(
            attendance_id=cls.attendance, type="late_come"
        )
        cls.late.save()
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="attendance",
            )
        )

    def test_att05_attendances_list(self):
        self.check("/attendance/attendances-list-view/")

    def test_att05_attendance_request_list(self):
        self.check("/attendance/attendance-request-list/")

    def test_att05_on_time_view(self):
        self.check("/attendance/on-time-view/")

    def test_att05_user_request_one_view(self):
        url = (
            f"/attendance/user-request-one-view/{self.attendance.pk}/?instances_ids=[]"
        )
        self.check(url, allowed=("report", "manager_of_one", "hr_manager"))

    def test_att05_my_attendance_detail(self):
        self.check(
            f"/attendance/my-attendance-detail/{self.attendance.pk}/",
            allowed=("report", "manager_of_one", "hr_manager"),
        )

    def test_att05_hour_account_detail(self):
        self.check(
            f"/attendance/hour-account-detail-view/{self.account.pk}/",
            allowed=("report", "manager_of_one", "hr_manager"),
        )

    def test_att05_late_come_detail(self):
        self.check(
            f"/attendance/late-in-early-out-single-view/{self.late.pk}/",
            allowed=("report", "manager_of_one", "hr_manager"),
        )

    def test_att05_attendance_tab(self):
        # the profile route of the same tab, which carries the manager rule
        self.check(
            f"/attendance/attendance-tab/{self.report.pk}/",
            allowed=("report", "manager_of_one", "hr_manager"),
            needle="Report Proof",
        )

    def test_att05_individual_tabs(self):
        # the request tab lists the punch fix requests of the employee
        PunchFixRequest.objects.create(
            employee_id=self.report, day=TODAY, reason="Forgot", changes=[]
        )
        for route in (
            "attendance-request-individual-tab",
            "attendance-overtime-individual-tab",
            "all-attendances-individual-tab",
            "validate-attendance-individual-tab",
        ):
            with self.subTest(route=route):
                self.check(
                    f"/attendance/{route}/{self.report.pk}/",
                    allowed=("report", "manager_of_one", "hr_manager"),
                    needle=NAME,
                )

    def test_att05_penalties_tab(self):
        PenaltyAccounts.objects.create(
            employee_id=self.report, penalty_amount=7351.5, late_early_id=self.late
        )
        self.check(
            f"/attendance/individual-panalty-list-view/{self.report.pk}/",
            allowed=("report", "manager_of_one", "hr_manager"),
            needle="7351.5",
        )


class BaseReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        shift_a, shift_b = make_shift("RS Day"), make_shift("RS Night")
        cls.shift_request = ShiftRequest.objects.create(
            employee_id=cls.report,
            shift_id=shift_b,
            requested_date=TODAY,
            requested_till=TODAY,
            description="rs shift reason",
        )
        wt_a = WorkType.objects.create(work_type="RS Office")
        wt_b = WorkType.objects.create(work_type="RS Remote")
        cls.work_request = WorkTypeRequest.objects.create(
            employee_id=cls.report,
            work_type_id=wt_b,
            requested_date=TODAY,
            requested_till=TODAY,
            description="rs worktype reason",
        )
        rwt = RotatingWorkType.objects.create(
            name="RS rota", work_type1=wt_a, work_type2=wt_b
        )
        cls.rwt_assign = RotatingWorkTypeAssign.objects.create(
            employee_id=cls.report,
            rotating_work_type_id=rwt,
            start_date=TODAY,
            next_change_date=TODAY + datetime.timedelta(days=7),
            current_work_type=wt_a,
            next_work_type=wt_b,
            based_on="after",
        )
        rshift = RotatingShift.objects.create(
            name="RS shift rota", shift1=shift_a, shift2=shift_b
        )
        cls.rs_assign = RotatingShiftAssign.objects.create(
            employee_id=cls.report,
            rotating_shift_id=rshift,
            start_date=TODAY,
            next_change_date=TODAY + datetime.timedelta(days=7),
            current_shift=shift_a,
            next_shift=shift_b,
            based_on="after",
        )
        cls.penalty = PenaltyAccounts.objects.create(
            employee_id=cls.report, penalty_amount=4417.25
        )

    owner = ("report", "manager_of_one", "hr_manager")

    def test_base07_shift_request_detail(self):
        self.check(
            f"/shift-detail-view/{self.shift_request.pk}/",
            allowed=self.owner,
            needle="rs shift reason",
        )

    def test_base07_allocated_shift_detail(self):
        self.check(
            f"/allocate-detail-view/{self.shift_request.pk}/",
            allowed=self.owner,
            needle="rs shift reason",
        )

    def test_base07_work_type_detail(self):
        self.check(
            f"/work-detail-view/{self.work_request.pk}/",
            allowed=self.owner,
            needle="rs worktype reason",
        )

    def test_base07_work_type_single_view(self):
        self.check(
            f"/work-type-request-single-view/{self.work_request.pk}/",
            allowed=self.owner,
            needle="rs worktype reason",
        )

    def test_base07_rotating_shift_detail(self):
        self.check(
            f"/rotating-shift-detail-view/{self.rs_assign.pk}/",
            allowed=("manager_of_one", "hr_manager"),
            needle="RS shift rota",
        )

    def test_base07_rotating_shift_individual_function_view(self):
        self.check(
            f"/rshit-individual-view/{self.rs_assign.pk}/",
            allowed=self.owner,
        )

    def test_base07_rotating_work_individual_function_view(self):
        self.check(
            f"/rwork-individual-view/{self.rwt_assign.pk}/",
            allowed=self.owner,
        )

    def test_base07_tab_lists(self):
        for route, needle in (
            ("employee-worktype-tab-list", "RS Remote"),
            ("shift-request-individual-tab-view", "RS Night"),
            ("rotating-shift-individual-tab-view", "RS shift rota"),
            ("employee-rotating-work-tab-list", "RS rota"),
        ):
            with self.subTest(route=route):
                self.check(
                    f"/{route}/{self.report.pk}/", allowed=self.owner, needle=needle
                )

    def test_base09_view_penalties(self):
        url = f"/view-penalties/?employee_id={self.report.pk}"
        self.check(url, allowed=self.owner, needle="4417.25")


class DataEmployeeReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.note = EmployeeNote.objects.create(
            employee_id=cls.report,
            description="confidential-note-7741",
            updated_by=cls.hr,
        )
        action_type = Actiontype.objects.create(
            title="Warning Marker 5521", action_type="warning"
        )
        cls.action = DisciplinaryAction.objects.create(
            action=action_type,
            description="discipline-text-5521",
            start_date=TODAY,
        )
        cls.action.employee_id.add(cls.report)

    def test_emp06_note_tab(self):
        self.check(
            f"/employee/note-tab/{self.report.pk}/",
            allowed=("manager_of_one", "hr_manager"),
            needle="confidential-note-7741",
        )

    def test_emp06_note_tab_not_for_a_manager_of_someone_else(self):
        response = self.get(
            "other_team_manager", f"/employee/note-tab/{self.report.pk}/"
        )
        self.assertNotLeaked(response, "confidential-note-7741")

    def test_emp10_disciplinary_detail(self):
        self.check(
            f"/employee/disciplinary-actions-detail-view/{self.action.pk}/",
            allowed=("report", "manager_of_one", "hr_manager"),
            needle="discipline-text-5521",
        )

    def test_emp10_legacy_filter_views(self):
        for route in ("disciplinary-filter-view", "search-disciplinary"):
            with self.subTest(route=route):
                self.check(
                    f"/employee/{route}/",
                    allowed=("report", "manager_of_one", "hr_manager"),
                    needle="Warning Marker 5521",
                )


class DataAssetFwReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from asset.models import Asset, AssetAssignment, AssetCategory

        cat = AssetCategory.objects.create(asset_category_name="RS Laptops")
        cat.company_id.add(cls.company_a)
        asset = Asset.objects.create(
            asset_name="RS Laptop 6631",
            owner=cls.hr,
            asset_tracking_id="RS-TRACK-1",
            asset_purchase_date=TODAY,
            asset_purchase_cost=1000,
            asset_category_id=cat,
            asset_status="In use",
        )
        AssetAssignment.objects.create(
            asset_id=asset,
            assigned_to_employee_id=cls.report,
            assigned_by_employee_id=cls.hr,
        )
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(content_type__app_label="asset")
        )

    def test_data03_allocation_list(self):
        self.check(
            reverse("list-asset-allocation"),
            allowed=("report", "manager_of_one", "hr_manager"),
            needle="RS Laptop 6631",
        )

    def test_data03_legacy_search_fragment(self):
        self.check(
            reverse("asset-request-allocation-view-search-filter"),
            allowed=("hr_manager",),
            needle="RS Laptop 6631",
        )

    def test_fw12_search_in_instance_ids_stays_inside_the_cached_list(self):
        """The profile search filters the ids the caller's list produced, not the table."""
        client = self.client_as("employee")
        session = client.session
        session["ordered_ids_employee"] = [self.employee.pk]
        session.save()
        client.get(
            f"/employee/profile/employee/employee-view/{self.employee.pk}/", **self.HTMX
        )
        url = reverse("search-in-instance-ids")
        leaked = client.get(url, {"search": "Colleague"}, **self.HTMX)
        self.assertNotEqual(leaked.status_code, 500)
        self.assertNotLeaked(leaked, "Colleague Proof")
        own = client.get(url, {"search": "Employee"}, **self.HTMX)
        self.assertEqual(own.status_code, 200)


class LeaveOffboardingReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from horilla.testkit.factories import make_leave_type, make_resignation
        from leave.models import LeaveRequest
        from offboarding.models import (
            EmployeeTask,
            Offboarding,
            OffboardingEmployee,
            OffboardingGeneralSetting,
            OffboardingStage,
            OffboardingTask,
        )

        leave_type = make_leave_type("RS Annual")
        cls.leave = LeaveRequest.objects.create(
            employee_id=cls.report,
            leave_type_id=leave_type,
            start_date=TODAY,
            end_date=TODAY,
            start_date_breakdown="full_day",
            end_date_breakdown="full_day",
            status="approved",
            description="rs leave",
        )
        cls.off = Offboarding.objects.create(
            title="RS exit", description="x", company_id=cls.company_a
        )
        cls.off.managers.add(cls.manager)
        notice = OffboardingStage.objects.get(
            offboarding_id=cls.off, type="notice_period"
        )
        cls.oe = OffboardingEmployee.objects.create(
            employee_id=cls.report, stage_id=notice
        )
        task = OffboardingTask.objects.create(
            title="Task Marker 5521", stage_id=notice, is_required=True
        )
        task.managers.add(cls.manager)
        EmployeeTask.objects.bulk_create(
            [EmployeeTask(employee_id=cls.oe, task_id=task, status="todo")]
        )
        off2 = Offboarding.objects.create(
            title="RS other exit", description="x", company_id=cls.company_a
        )
        off2.managers.add(cls.other_manager)
        setting = OffboardingGeneralSetting.objects.first()
        if setting is None:
            setting = OffboardingGeneralSetting.objects.create(company_id=cls.company_a)
        setting.resignation_request = True
        setting.save()
        cls.letter = make_resignation(
            employee=cls.report, planned_to_leave_on=TODAY, status="requested"
        )
        from offboarding.models import ResignationLetter

        ResignationLetter.objects.filter(pk=cls.letter.pk).update(
            description="resign-text-2287"
        )
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(content_type__app_label="offboarding")
        )

    def test_leave14_employee_leave_chart(self):
        url = reverse("employee-leave-chart")
        refused = self.get("employee", url)
        self.assertEqual(refused.status_code, 200)
        self.assertNotLeaked(refused, NAME)
        self.assertNotLeaked(refused, "RS Annual")
        for persona in ("hr_manager",):
            response = self.get(persona, url)
            self.assertIn("Report", response.content.decode())

    def test_leave06_leave07_function_views_stay_scoped(self):
        self.check(
            reverse("one-request-view", kwargs={"id": self.leave.pk})
            + f"?instances_ids=[{self.leave.pk}]",
            # the manager-facing view; the owner reads it through the my-requests list
            allowed=("manager_of_one", "hr_manager"),
            needle="rs leave",
        )

    def test_leave19_dashboard_task_list(self):
        self.check(
            reverse("list-dashboard-task-status"),
            allowed=("manager_of_one", "hr_manager"),
        )

    def test_leave19_dashboard_task_list_stays_in_the_company(self):
        from offboarding.models import (
            Offboarding,
            OffboardingEmployee,
            OffboardingStage,
        )

        off = Offboarding.objects.create(
            title="RS B exit", description="x", company_id=self.company_b
        )
        stage = OffboardingStage.objects.get(offboarding_id=off, type="notice_period")
        OffboardingEmployee.objects.create(employee_id=self.other, stage_id=stage)
        response = self.get("hr_manager", reverse("list-dashboard-task-status"))
        self.assertNotLeaked(response, "Other Company Employee Proof")

    def test_leave19_pipeline_employee_list_is_per_offboarding(self):
        # other_team_manager manages a different offboarding; manager_of_one this one
        url = (
            reverse("get-offboarding-employees-cbv")
            + f"?offboarding_stage_id={self.oe.stage_id_id}&offboarding_id={self.off.pk}"
        )
        for persona in ("manager_of_one", "hr_manager", "report"):
            response = self.get(persona, url)
            self.assertIn(NAME, response.content.decode(), persona)
        for persona in ("other_team_manager", "employee", "other_company_employee"):
            response = self.get(persona, url)
            self.assertNotLeaked(response, NAME)

    def test_leave19_required_task_check(self):
        from offboarding.models import OffboardingStage

        target = (
            OffboardingStage.objects.filter(offboarding_id=self.off)
            .exclude(pk=self.oe.stage_id_id)
            .first()
        )
        url = reverse("offboarding-kanban-required-task-check")
        params = {"objectId": self.oe.pk, "groupId": target.pk}
        for persona in REFUSED:
            response = self.client_as(persona).get(url, params, **self.HTMX)
            self.assertNotLeaked(response, "Task Marker 5521")
        for persona in ("manager_of_one", "hr_manager"):
            response = self.client_as(persona).get(url, params, **self.HTMX)
            self.assertIn("Task Marker 5521", response.content.decode(), persona)

    def test_leave20_resignation_tab_detail(self):
        self.check(
            reverse(
                "tab-resignation-requests-detail-view", kwargs={"pk": self.letter.pk}
            ),
            allowed=("report", "manager_of_one", "hr_manager"),
            needle="resign-text-2287",
        )

    def test_leave20_resignation_tab_list(self):
        for route in ("individual-resignation-tab-list", "tab-resignation-requests"):
            with self.subTest(route=route):
                self.check(
                    reverse(route, kwargs={"pk": self.report.pk}),
                    allowed=("report",),
                    needle="resign-text-2287",
                )


class PayrollReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from payroll.models.models import Reimbursement

        Reimbursement.objects.bulk_create(
            [
                Reimbursement(
                    title="RS Taxi 9921",
                    type="reimbursement",
                    employee_id=cls.report,
                    allowance_on=TODAY,
                    attachment="x.pdf",
                    amount=100,
                    description="rs claim text",
                    status="requested",
                )
            ]
        )
        cls.claim = Reimbursement.objects.get(title="RS Taxi 9921")
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="payroll", codename__contains="reimbursement"
            )
        )

    owner = ("report", "manager_of_one", "hr_manager")

    def test_pay06_detail_view(self):
        self.check(
            reverse("detail-view-reimbursement", kwargs={"pk": self.claim.pk}),
            allowed=self.owner,
            needle="rs claim text",
        )

    def test_pay06_individual_view(self):
        self.check(
            reverse(
                "reimbursement-individual-view", kwargs={"instance_id": self.claim.pk}
            )
            + f"?instances_ids=[{self.claim.pk}]",
            allowed=self.owner,
            needle="RS Taxi 9921",
        )

    def test_pay06_attachments(self):
        url = reverse(
            "reimbursement-attachments", kwargs={"instance_id": self.claim.pk}
        )
        for persona in self.owner:
            response = self.get(persona, url)
            self.assertEqual(response.status_code, 200, persona)
            self.assertNotIn("have permission", response.content.decode(), persona)
        for persona in ("employee", "other_team_manager"):
            self.assertDenied(self.get(persona, url), persona)

    def test_pay06_a_manager_of_someone_else_is_refused(self):
        # any reporting manager used to pass the decorator's manager_access flag
        for name, kwargs in (
            ("reimbursement-individual-view", {"instance_id": self.claim.pk}),
            ("reimbursement-attachments", {"instance_id": self.claim.pk}),
            ("detail-view-reimbursement", {"pk": self.claim.pk}),
        ):
            response = self.get("other_team_manager", reverse(name, kwargs=kwargs))
            self.assertNotLeaked(response, "RS Taxi 9921")
            self.assertNotLeaked(response, "rs claim text")

    def test_pay09_select_filters_are_not_a_wage_oracle(self):
        for name in ("contract-select-filter", "payslip-select-filter"):
            url = (
                reverse(name)
                + '?page=all&filter={"employee_id":["%d"]}' % self.report.pk
            )
            for persona in REFUSED + ("manager_of_one",):
                response = self.get(persona, url)
                self.assertDenied(response, f"{persona} reached {name}")
            response = self.get("payroll_manager", url)
            self.assertEqual(response.status_code, 200)

    def test_pay09_dashboard_lists(self):
        for name in (
            "dashboard-contract-ending",
            "dashboard-contract-expired",
            "dashboard-department-chart-list",
        ):
            with self.subTest(route=name):
                for persona in REFUSED + ("manager_of_one",):
                    response = self.get(persona, reverse(name))
                    self.assertDenied(response, f"{persona} reached {name}")
                response = self.get("payroll_manager", reverse(name))
                self.assertEqual(response.status_code, 200)


class PmsReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from pms.models import (
            EmployeeKeyResult,
            EmployeeObjective,
            KeyResult,
            Meetings,
            Objective,
        )

        kr = KeyResult.objects.create(
            company_id=cls.company_a,
            title="KR Marker 3342",
            description="kr",
            progress_type="%",
            duration=30,
        )
        cls.objective = Objective.objects.create(
            title="Okr Marker 8841",
            description="desc",
            duration=30,
            company_id=cls.company_a,
        )
        cls.objective.assignees.add(cls.report)
        cls.objective.key_result_id.add(kr)
        cls.emp_obj = EmployeeObjective.objects.create(
            objective_id=cls.objective,
            employee_id=cls.report,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
            status="At Risk",
        )
        EmployeeKeyResult.objects.create(
            employee_objective_id=cls.emp_obj,
            key_result_id=kr,
            start_value=0,
            current_value=0,
            target_value=10,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        cls.meeting = Meetings.objects.create(
            title="Meeting Marker 5517", response="mom-old"
        )
        Meetings.objects.filter(pk=cls.meeting.pk).update(company_id=cls.company_a)
        cls.meeting.refresh_from_db()
        cls.meeting.manager.add(cls.manager)
        cls.meeting.employee_id.add(cls.report)
        cls.meeting.response = "mom-new-5517"
        cls.meeting.save()
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(content_type__app_label="pms")
        )

    owner = ("report", "manager_of_one", "hr_manager")

    def test_pms13_objective_dashboard_view(self):
        # the template lists a row to the owner, the objective's managers and
        # holders of the view permission
        self.check(
            reverse("objective-dashboard-view"),
            allowed=("report", "hr_manager"),
        )

    def test_pms13_risk_and_key_result_lists(self):
        self.check(
            reverse("dashboard-risk-objectives"),
            allowed=("manager_of_one", "hr_manager"),
        )
        self.check(
            reverse("key-result-view"),
            allowed=("manager_of_one", "hr_manager"),
            needle="KR Marker 3342",
        )

    def test_pms13_kr_table_view(self):
        self.check(
            reverse("kr-table-view", kwargs={"emp_objective_id": self.emp_obj.pk}),
            allowed=self.owner,
            needle="KR Marker 3342",
        )

    def test_pms13_profile_tab_lists(self):
        self.check(
            reverse("individual-key-result-tab-list", kwargs={"pk": self.report.pk}),
            allowed=self.owner,
            needle="KR Marker 3342",
        )
        for persona in REFUSED:
            response = self.get(
                persona,
                reverse(
                    "individual-performance-tab-list", kwargs={"pk": self.report.pk}
                ),
            )
            self.assertNotLeaked(response, "Cycle Marker")

    def test_pms13_objective_key_results_form_values(self):
        url = reverse("get-objective-keyresult") + f"?objective_id={self.objective.pk}"
        for persona in REFUSED:
            response = self.get(persona, url)
            self.assertNotLeaked(response, "KR Marker 3342")
        for persona in ("manager_of_one", "hr_manager"):
            response = self.get(persona, url)
            self.assertEqual(response.status_code, 200, persona)

    def test_pms12_bonus_setting_form_values_needs_the_permission(self):
        url = reverse("bonus-setting-form-values")
        for persona in REFUSED + ("manager_of_one",):
            response = self.client_as(persona).get(
                url, {"model": "pms.models.EmployeeObjective"}, **self.HTMX
            )
            self.assertDenied(response, persona)
        response = self.client_as("hr_manager").get(
            url, {"model": "pms.models.EmployeeObjective"}, **self.HTMX
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("serialized_form", response.json())

    def test_pms12_bonus_setting_form_values_only_for_models_a_setting_targets(self):
        response = self.client_as("hr_manager").get(
            reverse("bonus-setting-form-values"),
            {"model": "leave.models.LeaveRequest"},
            **self.HTMX,
        )
        self.assertNotLeaked(response, "Colleague Proof")
        self.assertNotLeaked(response, "Report Proof")

    def test_pms12_automation_to_field_needs_the_permission(self):
        url = reverse("get-to-mail-field")
        for persona in REFUSED:
            response = self.client_as(persona).get(
                url, {"model": "leave.models.LeaveRequest"}, **self.HTMX
            )
            self.assertNotLeaked(response, "Colleague Proof")
            self.assertNotLeaked(response, "Report Proof")

    def test_x05_meeting_history(self):
        # the feed itself is empty in a test (no request-bound audit log), so the
        # answer is judged by whether the route serves or refuses
        url = f"/pms/history-tracking/{self.meeting.pk}/"
        for persona in ("report", "manager_of_one", "hr_manager"):
            response = self.get(persona, url)
            self.assertEqual(response.status_code, 200, persona)
            self.assertNotIn("have permission", response.content.decode(), persona)
        for persona in ("employee", "other_team_manager"):
            self.assertDenied(self.get(persona, url), persona)


class ProjectReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from project.models import Project, ProjectStage, Task, TimeSheet

        cls.project = Project.objects.create(
            title="Project Marker 7714", status="new", start_date=TODAY, description="d"
        )
        Project.objects.filter(pk=cls.project.pk).update(company_id=cls.company_a)
        cls.project.refresh_from_db()
        cls.project.managers.add(cls.manager)
        cls.stage = ProjectStage.objects.filter(project=cls.project).first()
        cls.task = Task.objects.create(
            title="Task Marker 7715",
            project=cls.project,
            stage=cls.stage,
            description="d",
        )
        cls.task.task_members.add(cls.report)
        cls.sheet = TimeSheet.objects.create(
            project_id=cls.project,
            task_id=cls.task,
            employee_id=cls.report,
            date=TODAY,
            time_spent="01:00",
            description="Sheet Marker 7716",
        )
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(content_type__app_label="project")
        )

    owner = ("report", "manager_of_one", "hr_manager")

    def test_pms55_timesheet_views(self):
        for url in (
            reverse("view-single-time-sheet", kwargs={"time_sheet_id": self.sheet.pk}),
            reverse("time-sheet-detail-view", kwargs={"pk": self.sheet.pk}),
        ):
            self.check(url, allowed=self.owner, needle="Sheet Marker 7716")

    def test_pms55_timesheet_api(self):
        from horilla.tests.security.test_records_and_api import api_client

        for persona, expected in (
            ("employee", 404),
            ("other_team_manager", 404),
            ("report", 200),
            ("manager_of_one", 200),
            ("hr_manager", 200),
        ):
            client = api_client(self.users[persona])
            for url in (f"/api/project/timesheet/{self.sheet.pk}/",):
                response = client.get(url)
                self.assertIn(
                    response.status_code,
                    (expected, 403, 404) if expected == 404 else (200,),
                    (persona, url),
                )
                if expected == 404:
                    self.assertNotIn("Sheet Marker 7716", response.content.decode())

    def test_pms56_task_details(self):
        self.check(
            reverse("task-details", kwargs={"task_id": self.task.pk}),
            allowed=self.owner,
            needle="Task Marker 7715",
        )
        self.check(
            reverse("task-detail-view", kwargs={"pk": self.task.pk}),
            allowed=self.owner,
            needle="Task Marker 7715",
        )

    def test_pms56_filters_and_helpers(self):
        self.check(
            reverse("project-filter"),
            allowed=("manager_of_one", "hr_manager"),
            needle="Project Marker 7714",
        )
        self.check(
            reverse("task-all-filter"),
            allowed=("report", "manager_of_one", "hr_manager"),
            needle="Task Marker 7715",
        )
        url = reverse("time-sheet-initial") + f"?project_id={self.project.pk}"
        for persona in REFUSED:
            response = self.get(persona, url)
            self.assertNotLeaked(response, "Task Marker 7715")
        response = self.get("manager_of_one", url)
        self.assertIn("Task Marker 7715", response.content.decode())

    def test_pms56_project_stage_api(self):
        from horilla.tests.security.test_records_and_api import api_client

        for persona in ("employee", "other_team_manager"):
            client = api_client(self.users[persona])
            response = client.get(f"/api/project/project-stage/{self.stage.pk}/")
            self.assertEqual(response.status_code, 404, persona)
            listing = client.get("/api/project/project-stage/")
            self.assertNotIn(
                f'"id":{self.stage.pk}', listing.content.decode().replace(" ", "")
            )
            self.assertNotIn(
                f'"project_id":{self.project.pk}',
                listing.content.decode().replace(" ", ""),
            )
        for persona in ("report", "manager_of_one", "hr_manager"):
            client = api_client(self.users[persona])
            response = client.get(f"/api/project/project-stage/{self.stage.pk}/")
            self.assertEqual(response.status_code, 200, persona)

    def test_pms56_dashboard_counts_stay_inside_the_callers_projects(self):
        from project.models import Project

        other = Project.objects.create(
            title="Other Project 9931",
            status="in_progress",
            start_date=TODAY,
            description="d",
        )
        Project.objects.filter(pk=other.pk).update(company_id=self.company_a)
        Project.objects.filter(pk=self.project.pk).update(status="in_progress")
        other.refresh_from_db()
        other.managers.add(self.colleague)
        url = reverse("project-dashboard-top")
        # a manager of one project sees that project, not the other one
        response = self.get("colleague", url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Other Project 9931", response.content.decode())
        self.assertNotLeaked(response, "Project Marker 7714")
        # a manager of the other one sees theirs
        response = self.get("manager_of_one", url)
        self.assertIn("Project Marker 7714", response.content.decode())
        self.assertNotLeaked(response, "Other Project 9931")
        response = self.get("hr_manager", url)
        self.assertIn("Other Project 9931", response.content.decode())

    def test_pms57_project_profile_tab(self):
        url = f"/hzp-tab/employeeprofileview-Projects/{self.report.pk}/"
        self.check(
            url,
            allowed=("report", "manager_of_one", "hr_manager"),
            needle="Project Marker 7714",
        )


class RecruitmentReadScope(ReadScopeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from horilla.testkit.factories import (
            make_candidate,
            make_job_position,
            make_recruitment,
        )
        from recruitment.models import Resume

        cls.rec_a = make_recruitment(company=cls.company_a, title="Rec A Marker")
        cls.rec_a.recruitment_managers.add(cls.manager)
        cls.rec_b = make_recruitment(
            company=cls.company_a,
            title="Rec B Marker 4471",
            job_position=make_job_position(title="Other Position"),
        )
        cls.rec_b.recruitment_managers.add(cls.other_manager)
        cls.cand_a = make_candidate(
            recruitment=cls.rec_a,
            email="cand_a@test.horilla",
            name="Candidate Alpha 6601",
        )
        cls.cand_b = make_candidate(
            recruitment=cls.rec_b,
            email="cand_b@test.horilla",
            name="Candidate Beta 6602",
        )
        cls.rec_other = make_recruitment(
            company=cls.company_b,
            title="Rec Other Marker",
            job_position=make_job_position(title="Third Position"),
        )
        cls.resume_b = Resume.objects.create(
            file="recruitment/resume/x.pdf", recruitment_id=cls.rec_other
        )
        cls.resume_a = Resume.objects.create(
            file="recruitment/resume/y.pdf", recruitment_id=cls.rec_a
        )
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(content_type__app_label="recruitment")
        )

    def test_rec16_mail_preview_needs_a_candidate_the_caller_may_see(self):
        url = reverse("get-mail-preview") + f"?candidate_id={self.cand_b.pk}"
        body = {"body": "{{instance.get_full_name}}"}
        # other_team_manager manages rec_b, so that preview is theirs to see
        for persona in ("employee", "other_company_employee", "manager_of_one"):
            response = self.client_as(persona).post(url, body, **self.HTMX)
            self.assertNotLeaked(response, "Candidate Beta 6602")
        for persona in ("other_team_manager", "hr_manager"):
            response = self.client_as(persona).post(url, body, **self.HTMX)
            self.assertIn("Candidate Beta 6602", response.content.decode(), persona)

    def test_rec16_mail_preview_without_a_candidate_still_works(self):
        response = self.client_as("manager_of_one").post(
            reverse("get-mail-preview"), {"body": "<p>Hello</p>"}, **self.HTMX
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Hello", response.content.decode())

    def test_rec16_open_positions_only_for_the_recruitments_people(self):
        Recruitment.objects.filter(pk=self.rec_b.pk).update(is_published=False)
        Recruitment.objects.filter(pk=self.rec_a.pk).update(is_published=True)
        url = reverse("get-open-position") + f"?recId={self.rec_b.pk}"
        for persona in ("employee", "other_company_employee", "manager_of_one"):
            response = self.get(persona, url)
            self.assertNotLeaked(response, "Rec B Marker 4471")
        for persona in ("other_team_manager", "hr_manager"):
            response = self.get(persona, url)
            self.assertIn("Rec B Marker 4471", response.content.decode(), persona)
        # a published one shows its public fields to anyone, not its managers
        public = self.get(
            "employee", reverse("get-open-position") + f"?recId={self.rec_a.pk}"
        )
        self.assertIn("Rec A Marker", public.content.decode())
        self.assertNotIn("recruitment_managers", public.content.decode())

    def test_rec16_get_template_needs_the_template_permission(self):
        from base.models import HorillaMailTemplate

        template = HorillaMailTemplate.objects.create(
            title="Tpl Marker", body="Body Marker 3391", company_id=self.company_a
        )
        url = reverse("get-template", kwargs={"obj_id": template.pk})
        for persona in ("employee", "other_company_employee"):
            response = self.get(persona, url)
            self.assertNotLeaked(response, "Body Marker 3391")

    def test_rec17_candidate_detail_and_note_are_scoped_to_the_callers_recruitment(
        self,
    ):
        for name, kwargs in (
            ("candidate-detail", {"pk": self.cand_b.pk}),
            ("view-note", {"cand_id": self.cand_b.pk}),
            ("candidate-mail-log-list", {"pk": self.cand_b.pk}),
        ):
            response = self.get("manager_of_one", reverse(name, kwargs=kwargs))
            self.assertNotLeaked(response, "Candidate Beta 6602")
            self.assertNotLeaked(response, "cand_b@test.horilla")

    def test_rec17_own_recruitment_candidate_still_opens(self):
        for name, kwargs in (
            ("candidate-detail", {"pk": self.cand_a.pk}),
            ("view-note", {"cand_id": self.cand_a.pk}),
        ):
            response = self.get("manager_of_one", reverse(name, kwargs=kwargs))
            self.assertEqual(response.status_code, 200, name)
            self.assertNotIn("oh-404__title", response.content.decode(), name)
        response = self.get(
            "manager_of_one", reverse("candidate-detail", kwargs={"pk": self.cand_a.pk})
        )
        self.assertIn("Candidate Alpha 6601", response.content.decode())

    def test_rec17_lists_hold_only_the_callers_candidates(self):
        for name in ("list-candidate", "card-candidate"):
            response = self.get("manager_of_one", reverse(name))
            self.assertNotLeaked(response, "Candidate Beta 6602")
            self.assertIn("Candidate Alpha 6601", response.content.decode(), name)
            response = self.get("hr_manager", reverse(name))
            self.assertIn("Candidate Beta 6602", response.content.decode(), name)

    def test_rec17_profile_tabs(self):
        response = self.get(
            "manager_of_one",
            f"/recruitment/profile/recruitment/candidate-view/{self.cand_b.pk}/",
        )
        self.assertNotLeaked(response, "Candidate Beta 6602")

    def test_rec18_resume_completion_only_inside_the_callers_company(self):
        from unittest import mock

        url = reverse("matching-resume-completion")
        with mock.patch(
            "recruitment.views.views.extract_info",
            return_value={"name": "Resume Marker 1"},
        ):
            for persona in ("manager_of_one", "other_company_employee"):
                response = self.get(persona, url + f"?resume_id={self.resume_b.pk}")
                self.assertNotLeaked(response, "Resume Marker 1")
            response = self.get("hr_manager", url + f"?resume_id={self.resume_a.pk}")
            self.assertIn("Resume Marker 1", response.content.decode())

    def test_rec22_onboarding_candidate_lists_and_detail(self):
        from onboarding.models import CandidateStage, OnboardingStage

        stage_a = OnboardingStage.objects.create(
            stage_title="Onb A", recruitment_id=self.rec_a, sequence=1
        )
        stage_b = OnboardingStage.objects.create(
            stage_title="Onb B", recruitment_id=self.rec_b, sequence=1
        )
        CandidateStage.objects.create(
            candidate_id=self.cand_a, onboarding_stage_id=stage_a, sequence=1
        )
        CandidateStage.objects.create(
            candidate_id=self.cand_b, onboarding_stage_id=stage_b, sequence=1
        )
        url = reverse("candidate-lists-cbv-onboarding")
        # a manager of recruitment A lists A's candidates, never B's
        mine = self.get(
            "manager_of_one",
            f"{url}?recruitment_id={self.rec_a.pk}&onboarding_stage_id={stage_a.pk}",
        )
        self.assertIn("Candidate Alpha 6601", mine.content.decode())
        theirs = self.get(
            "manager_of_one",
            f"{url}?recruitment_id={self.rec_b.pk}&onboarding_stage_id={stage_b.pk}",
        )
        self.assertNotLeaked(theirs, "Candidate Beta 6602")
        everyone = self.get(
            "hr_manager",
            f"{url}?recruitment_id={self.rec_b.pk}&onboarding_stage_id={stage_b.pk}",
        )
        self.assertIn("Candidate Beta 6602", everyone.content.decode())
        detail = lambda c: reverse("onboarding-cand-detail-view", kwargs={"pk": c.pk})
        self.assertNotLeaked(
            self.get("manager_of_one", detail(self.cand_b)), "Candidate Beta 6602"
        )
        self.assertIn(
            "Candidate Alpha 6601",
            self.get("manager_of_one", detail(self.cand_a)).content.decode(),
        )
