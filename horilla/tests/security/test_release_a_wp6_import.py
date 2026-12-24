"""Each group of columns in an import needs the permission of the record it writes."""

import io
from unittest import mock

import pandas as pd
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.tests.security.base import SecurityProofCase
from horilla_auth.models import HorillaUser
from master_import.datasets import DATASETS
from master_import.models import ImportJob

OLD_ACCOUNT = "OLDNUM55"
NEW_ACCOUNT = "NEWNUM66"


def workbook(rows):
    buffer = io.BytesIO()
    pd.DataFrame(rows).to_excel(buffer, index=False)
    return SimpleUploadedFile("people.xlsx", buffer.getvalue())


class ImportCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Employee._base_manager.filter(pk=cls.colleague.pk).update(badge_id="CL-1")
        EmployeeBankDetails.objects.create(
            employee_id=cls.colleague, bank_name="Old Bank", account_number=OLD_ACCOUNT
        )

    def give(self, persona, *names):
        """Exactly these permissions, on top of the self-service pair."""
        user = self.users[persona]
        for name in names:
            app, code = name.split(".")
            user.user_permissions.add(
                Permission.objects.get(content_type__app_label=app, codename=code)
            )
        self.users[persona] = HorillaUser.objects.get(pk=user.pk)

    def upload(self, persona, rows, dataset="employees", mode="create"):
        client = self.client_as(persona)
        before = set(ImportJob.objects.values_list("pk", flat=True))
        client.post(
            reverse("master-import-upload"),
            {"dataset": dataset, "mode": mode, "file": workbook(rows)},
        )
        return client, ImportJob.objects.exclude(pk__in=before).first()

    def check(self, client, job):
        return client.post(reverse("master-import-check", args=[job.pk])).json()

    def run_job(self, client, job):
        client.post(reverse("master-import-run", args=[job.pk]))
        job.refresh_from_db()
        return job

    def account(self):
        return EmployeeBankDetails.objects.get(
            employee_id=self.colleague
        ).account_number


class EmployeeColumnGroupTests(ImportCase):
    BANK_ROW = {
        "Badge ID": "CL-1",
        "Address": "9 New Street",
        "Bank Name": "New Bank",
        "Account Number": NEW_ACCOUNT,
    }

    def test_bank_columns_need_the_bank_permission(self):
        self.give("report", "employee.add_employee", "employee.change_employee")
        client, job = self.upload("report", [self.BANK_ROW], mode="update")
        page = client.get(reverse("master-import-map", args=[job.pk]))
        self.assertContains(page, "You don't have permission to import these columns")
        self.assertContains(page, "Account Number")
        answer = self.check(client, job)
        self.assertNotIn(OLD_ACCOUNT, str(answer))
        self.run_job(client, job)
        self.assertEqual(self.account(), OLD_ACCOUNT)
        # The columns the person may write are still imported.
        self.colleague.refresh_from_db()
        self.assertEqual(self.colleague.address, "9 New Street")

    def test_a_mapping_that_names_refused_columns_is_not_checked_or_run(self):
        self.give("report", "employee.add_employee", "employee.change_employee")
        client, job = self.upload("report", [self.BANK_ROW], mode="update")
        ImportJob.objects.filter(pk=job.pk).update(
            mapping={k: k for k in self.BANK_ROW}, status=ImportJob.MAPPED
        )
        answer = self.check(client, job)
        self.assertFalse(answer["ok"])
        self.assertIn("Account Number", answer["error"])
        self.assertNotIn(OLD_ACCOUNT, str(answer))
        self.run_job(client, job)
        self.assertNotEqual(job.status, ImportJob.DONE)
        self.assertEqual(self.account(), OLD_ACCOUNT)
        self.colleague.refresh_from_db()
        self.assertNotEqual(self.colleague.address, "9 New Street")
        for kind in ("valid", "errors"):
            response = client.get(
                reverse("master-import-download", args=[job.pk, kind])
            )
            self.assertNotEqual(response.status_code, 200)

    def test_a_posted_mapping_cannot_add_refused_columns(self):
        self.give("report", "employee.add_employee", "employee.change_employee")
        client, job = self.upload("report", [self.BANK_ROW], mode="update")
        client.post(
            reverse("master-import-map", args=[job.pk]),
            {**{f"map__{k}": k for k in self.BANK_ROW}, "match": "Badge ID"},
        )
        self.run_job(client, job)
        self.assertEqual(self.account(), OLD_ACCOUNT)

    def test_corrections_cannot_add_refused_columns(self):
        self.give("report", "employee.add_employee", "employee.change_employee")
        client, job = self.upload("report", [self.BANK_ROW], mode="update")
        client.post(
            reverse("master-import-edits", args=[job.pk]),
            {"edits": {"2": {"Bank Name": "X", "Account Number": NEW_ACCOUNT}}},
            content_type="application/json",
        )
        self.assertNotIn(OLD_ACCOUNT, str(self.check(client, job)))
        self.run_job(client, job)
        self.assertEqual(self.account(), OLD_ACCOUNT)

    def test_control_the_bank_permission_allows_the_bank_columns(self):
        self.give(
            "report",
            "employee.add_employee",
            "employee.change_employee",
            "employee.change_employeebankdetails",
        )
        client, job = self.upload("report", [self.BANK_ROW], mode="update")
        self.assertIn(OLD_ACCOUNT, str(self.check(client, job)))
        self.run_job(client, job)
        self.assertEqual(self.account(), NEW_ACCOUNT)

    def test_control_hr_without_superuser_rights_updates_bank_and_work(self):
        client, job = self.upload(
            "hr_manager", [{**self.BANK_ROW, "Location": "Austin"}], mode="update"
        )
        self.run_job(client, job)
        self.assertEqual(self.account(), NEW_ACCOUNT)
        info = EmployeeWorkInformation._base_manager.get(employee_id=self.colleague)
        self.assertEqual(info.location, "Austin")

    def test_work_columns_need_the_work_information_permission(self):
        self.give("report", "employee.add_employee", "employee.change_employee")
        client, job = self.upload(
            "report",
            [{"Badge ID": "CL-1", "Address": "9 New Street", "Location": "Austin"}],
            mode="update",
        )
        self.run_job(client, job)
        info = EmployeeWorkInformation._base_manager.get(employee_id=self.colleague)
        self.assertNotEqual(info.location, "Austin")

    def new_person(self, persona):
        row = {
            "Badge ID": "NEW-1",
            "First Name": "Nora",
            "Email": "nora@test.horilla",
            "Phone": "9876543210",
            "Username": "nora.login",
            "Password": "Start#2468x",
            "Company": "Company A",
            "Basic Salary": "4321",
            "Bank Name": "New Bank",
            "Account Number": NEW_ACCOUNT,
        }
        client, job = self.upload(persona, [row])
        self.run_job(client, job)
        return Employee._base_manager.get(badge_id="NEW-1")

    def wage(self, employee):
        from payroll.models.models import Contract

        contract = Contract._base_manager.filter(employee_id=employee).first()
        return contract.wage if contract else None

    def test_a_new_person_gets_no_bank_pay_or_login_without_those_permissions(self):
        self.give(
            "report", "employee.add_employee", "employee.add_employeeworkinformation"
        )
        person = self.new_person("report")
        self.assertFalse(
            EmployeeBankDetails.objects.filter(employee_id=person).exists()
        )
        self.assertNotEqual(self.wage(person), 4321)
        self.assertEqual(person.employee_user_id.username, "nora@test.horilla")
        self.assertFalse(person.employee_user_id.check_password("Start#2468x"))

    def test_control_a_new_person_gets_everything_with_the_permissions(self):
        self.give(
            "report",
            "employee.add_employee",
            "employee.add_employeeworkinformation",
            "employee.add_employeebankdetails",
            "payroll.add_contract",
            "horilla_auth.add_horillauser",
        )
        person = self.new_person("report")
        self.assertEqual(
            EmployeeBankDetails.objects.get(employee_id=person).account_number,
            NEW_ACCOUNT,
        )
        self.assertEqual(self.wage(person), 4321)
        self.assertEqual(person.employee_user_id.username, "nora.login")
        self.assertTrue(person.employee_user_id.check_password("Start#2468x"))

    def test_the_template_and_field_list_leave_out_refused_columns(self):
        self.give("report", "employee.add_employee")
        response = self.client_as("report").get(
            reverse("master-import-template", args=["employees"])
        )
        columns = list(pd.read_excel(io.BytesIO(response.content)).columns)
        self.assertIn("Badge ID", columns)
        self.assertNotIn("Account Number", columns)
        self.assertNotIn("Password", columns)

    def test_every_column_of_every_dataset_belongs_to_a_known_record(self):
        for key, dataset in DATASETS.items():
            for field in dataset.fields:
                self.assertIn(field.group, dataset.group_models, f"{key}: {field.key}")


class EmailChangeTests(ImportCase):
    def change(self, persona, badge, email):
        client, job = self.upload(
            persona, [{"Badge ID": badge, "Email": email}], mode="update"
        )
        self.run_job(client, job)

    def test_the_login_address_of_a_stronger_account_is_kept(self):
        Employee._base_manager.filter(pk=self.superuser.pk).update(badge_id="SU-1")
        self.change("hr_manager", "SU-1", "taken.over@test.horilla")
        self.super_user.refresh_from_db()
        self.assertEqual(self.super_user.username, "superuser")

    def test_control_hr_changes_the_address_of_an_ordinary_employee(self):
        with mock.patch("horilla.login_address._tell_old_address") as tell:
            with self.captureOnCommitCallbacks(execute=True):
                self.change("hr_manager", "CL-1", "colleague.new@test.horilla")
        self.colleague_user.refresh_from_db()
        self.assertEqual(self.colleague_user.username, "colleague.new@test.horilla")
        self.assertEqual(self.colleague_user.email, "colleague.new@test.horilla")
        self.colleague.refresh_from_db()
        self.assertEqual(self.colleague.email, "colleague.new@test.horilla")
        self.assertEqual(tell.call_args.args[0], "colleague@test.horilla")


class CreatedRecordTests(ImportCase):
    """A row that would create another kind of record needs the add permission of it."""

    def test_an_import_does_not_create_a_leave_type_without_permission(self):
        from leave.models import AvailableLeave, LeaveType

        self.give("report", "leave.add_availableleave")
        rows = [{"Badge ID": "CL-1", "Leave Type": "Invented", "Available Days": 5}]
        client, job = self.upload("report", rows, dataset="assigned_leave")
        self.assertIn("permission", str(self.check(client, job)))
        self.run_job(client, job)
        self.assertFalse(LeaveType.objects.entire().filter(name="Invented").exists())
        self.give("report", "leave.add_leavetype")
        client, job = self.upload("report", rows, dataset="assigned_leave")
        self.run_job(client, job)
        self.assertTrue(
            AvailableLeave.objects.entire()
            .filter(employee_id=self.colleague, leave_type_id__name="Invented")
            .exists()
        )

    def test_an_import_does_not_open_a_recruitment_without_permission(self):
        from horilla.testkit.factories import make_job_position
        from recruitment.models import Candidate, Recruitment

        make_job_position(title="Welder")
        rows = [
            {
                "Candidate Name": "Cara",
                "Email": "cara@cand.test",
                "Recruitment": "Invented opening",
                "Job Position": "Welder",
            }
        ]
        self.give("report", "recruitment.add_candidate")
        client, job = self.upload("report", rows, dataset="candidates")
        self.run_job(client, job)
        self.assertFalse(
            Recruitment.objects.entire().filter(title="Invented opening").exists()
        )
        self.give("report", "recruitment.add_recruitment")
        client, job = self.upload("report", rows, dataset="candidates")
        self.run_job(client, job)
        self.assertTrue(
            Candidate.objects.entire().filter(email="cara@cand.test").exists()
        )

    def test_an_allocation_does_not_create_an_asset_without_permission(self):
        from asset.models import Asset

        rows = [
            {
                "Badge ID": "CL-1",
                "Serial No.": "INV-1",
                "Asset Name": "Laptop",
                "Category": "Invented",
                "Purchase Date": "2024-01-10",
                "Purchase Cost": "100",
            }
        ]
        self.give("report", "asset.add_assetassignment")
        client, job = self.upload("report", rows, dataset="asset_allocation")
        self.run_job(client, job)
        assets = Asset.objects.entire().filter(asset_tracking_id="INV-1")
        self.assertFalse(assets.exists())
        self.give("report", "asset.add_asset")
        client, job = self.upload("report", rows, dataset="asset_allocation")
        self.run_job(client, job)
        self.assertFalse(assets.exists())  # the category would be new as well
        self.give("report", "asset.add_assetcategory")
        client, job = self.upload("report", rows, dataset="asset_allocation")
        self.run_job(client, job)
        self.assertTrue(assets.exists())

    def test_an_employee_import_does_not_create_a_department_without_permission(self):
        from base.models import Department

        rows = [{"Badge ID": "CL-1", "Department": "Invented"}]
        names = (
            "employee.add_employee",
            "employee.change_employee",
            "employee.change_employeeworkinformation",
        )
        self.give("report", *names)
        client, job = self.upload("report", rows, mode="update")
        self.run_job(client, job)
        made = Department.objects.entire().filter(department="Invented")
        self.assertFalse(made.exists())
        self.give("report", "base.add_department")
        client, job = self.upload("report", rows, mode="update")
        self.run_job(client, job)
        self.assertTrue(made.exists())


class OlderImportRouteTests(ImportCase):
    """The import modal of the employee list."""

    HEADERS = (
        "Badge ID,First Name,Last Name,Phone,Email,Gender,Department,Job Position,"
        "Job Role,Work Type,Shift,Employee Type,Reporting Manager,Company,Location,"
        "Date Joining,Contract End Date,Basic Salary,Salary Hour"
    ).split(",")

    def send(self, persona, **values):
        row = {key: None for key in self.HEADERS}
        row.update(
            {
                "Badge ID": "OLD-1",
                "First Name": "Olga",
                "Phone": "9876543210",
                "Email": "olga@test.horilla",
                "Gender": "female",
                "Company": "Company A",
            }
        )
        row.update(values)
        return self.client_as(persona).post(
            reverse("work-info-import"), {"file": workbook([row])}, **self.HTMX
        )

    def made(self):
        return Employee._base_manager.filter(badge_id="OLD-1").exists()

    def test_pay_and_login_columns_are_refused_before_anything_is_written(self):
        self.give(
            "report", "employee.add_employee", "employee.add_employeeworkinformation"
        )
        for column, value in (("Basic Salary", "4321"), ("Password", "Start#2468x")):
            with self.subTest(column=column):
                response = self.send("report", **{column: value})
                self.assertContains(response, column)
                self.assertFalse(self.made())

    def test_a_new_department_is_refused_before_anything_is_written(self):
        from base.models import Department

        self.give(
            "report", "employee.add_employee", "employee.add_employeeworkinformation"
        )
        self.assertContains(self.send("report", Department="Invented"), "Invented")
        self.assertFalse(self.made())
        self.assertFalse(
            Department.objects.entire().filter(department="Invented").exists()
        )

    def test_control_the_file_is_imported_without_those_columns(self):
        self.give(
            "report", "employee.add_employee", "employee.add_employeeworkinformation"
        )
        self.send("report")
        self.assertTrue(self.made())

    def test_control_pay_is_imported_with_the_contract_permission(self):
        self.give(
            "report",
            "employee.add_employee",
            "employee.add_employeeworkinformation",
            "payroll.add_contract",
        )
        self.send("report", **{"Basic Salary": "4321"})
        self.assertTrue(self.made())

    def test_asset_import_does_not_create_a_category_without_permission(self):
        from asset.models import Asset, AssetCategory, AssetLot

        AssetLot.objects.create(lot_number="LOT-1")
        row = {
            "Asset name": "Laptop",
            "Description": "d",
            "Serial No.": "AI-1",
            "Purchase date": "2024-01-10",
            "Purchase cost": 100,
            "Category": "Invented",
            "Batch number": "LOT-1",
            "Status": "Available",
        }
        self.give("report", "asset.add_asset")
        send = lambda: self.client_as("report").post(  # noqa: E731
            reverse("asset-import"), {"asset_import": workbook([row])}, **self.HTMX
        )
        send()
        categories = AssetCategory.objects.entire().filter(
            asset_category_name="Invented"
        )
        self.assertFalse(categories.exists())
        self.assertFalse(Asset.objects.entire().filter(asset_tracking_id="AI-1"))
        self.give("report", "asset.add_assetcategory")
        send()
        self.assertTrue(categories.exists())
        self.assertTrue(Asset.objects.entire().filter(asset_tracking_id="AI-1"))

    def test_rotating_shift_import_does_not_create_a_shift_without_permission(self):
        from base.models import EmployeeShift, RotatingShift, RotatingShiftAssign

        for name in ("Early", "Late"):
            EmployeeShift.objects.create(employee_shift=name)
        Employee._base_manager.filter(pk=self.report.pk).update(badge_id="RP-1")
        row = {
            "Badge ID": "RP-1",
            "Employee": "Report",
            "Title": "Invented",
            "2099-01-01": "Early",
            "2099-01-02": "Late",
            "2099-01-03": "Early",
        }

        def send():
            return self.client_as("manager_of_one").post(
                reverse("rotating-shift-assign-info-import"),
                {"file": workbook([row])},
                **self.HTMX,
            )

        send()
        made = RotatingShift.objects.entire().filter(name="Invented")
        self.assertFalse(made.exists())
        self.give("manager_of_one", "base.add_rotatingshift")
        send()
        self.assertTrue(made.exists())
        self.assertTrue(
            RotatingShiftAssign.objects.filter(employee_id=self.report).exists()
        )


class NameLookupTests(ImportCase):
    """What an import creates and what its check announces come from one lookup."""

    BASE = (
        "employee.add_employee",
        "employee.add_employeeworkinformation",
        "employee.change_employee",
        "employee.change_employeeworkinformation",
    )

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import (
            Department,
            EmployeeShift,
            EmployeeType,
            JobPosition,
            JobRole,
            WorkType,
        )

        cls.masters = {
            "Department": (Department, "department", "base.add_department"),
            "Work Type": (WorkType, "work_type", "base.add_worktype"),
            "Shift": (EmployeeShift, "employee_shift", "base.add_employeeshift"),
            "Employee Type": (
                EmployeeType,
                "employee_type",
                "base.add_employeetype",
            ),
        }
        for model, column, _perm in cls.masters.values():
            model.objects.create(**{column: "Only In B"}).company_id.add(cls.company_b)
        # Company A: two departments that both have a "Lead"; only Ops has the
        # role "Senior". Company B: a "Sales" whose "Lead" has a role "Chief" and
        # which has a "Buyer".
        cls.places = {}
        for company, department, positions in (
            (cls.company_a, "Ops", {"Lead": "Senior", "Clerk": None}),
            (cls.company_a, "Sales", {"Lead": None}),
            (cls.company_b, "Sales", {"Lead": "Chief", "Buyer": None}),
        ):
            dept = Department.objects.create(department=department)
            dept.company_id.add(company)
            cls.places[(company.company, department)] = dept
            for title, role in positions.items():
                position = JobPosition.objects.create(
                    job_position=title, department_id=dept
                )
                position.company_id.add(company)
                if role:
                    JobRole.objects.create(
                        job_role=role, job_position_id=position
                    ).company_id.add(company)

    def person(self, **values):
        return {
            "Badge ID": "NEW-1",
            "First Name": "Nora",
            "Email": "nora@test.horilla",
            "Phone": "9876543210",
            "Company": "Company A",
            **values,
        }

    def on(self, client, company):
        session = client.session
        session["selected_company"] = company
        session.save()

    def wizard(self, row, company=None, mode="create"):
        client = self.client_as("report")
        self.on(client, company or str(self.company_a.pk))
        before = set(ImportJob.objects.values_list("pk", flat=True))
        client.post(
            reverse("master-import-upload"),
            {"dataset": "employees", "mode": mode, "file": workbook([row])},
        )
        job = ImportJob.objects.exclude(pk__in=before).get()
        answer = self.check(client, job)
        self.run_job(client, job)
        return answer

    def modal(self, row, company=None):
        client = self.client_as("report")
        self.on(client, company or str(self.company_a.pk))
        full = {key: None for key in OlderImportRouteTests.HEADERS}
        full.update({"Gender": "female", **row})
        return client.post(
            reverse("work-info-import"), {"file": workbook([full])}, **self.HTMX
        )

    def info(self):
        return EmployeeWorkInformation._base_manager.filter(
            employee_id__badge_id="NEW-1"
        ).first()

    def named(self, label, value="Only In B"):
        model, column, _perm = self.masters[label]
        return model._base_manager.filter(**{column: value})

    def test_a_name_of_another_company_is_not_created_without_permission(self):
        self.give("report", *self.BASE)
        for route in ("wizard", "modal"):
            for company in (str(self.company_a.pk), "all"):
                for label in self.masters:
                    with self.subTest(route=route, company=company, label=label):
                        getattr(self, route)(
                            self.person(**{label: "Only In B"}), company
                        )
                        rows = self.named(label)
                        self.assertEqual(rows.count(), 1)
                        self.assertEqual(
                            list(rows.get().company_id.all()), [self.company_b]
                        )
                        self.assertIsNone(self.info())

    def test_control_the_add_permission_creates_the_name_for_the_new_person(self):
        self.give("report", *self.BASE, *(m[2] for m in self.masters.values()))
        for number, label in enumerate(self.masters):
            for route in ("wizard", "modal"):
                with self.subTest(route=route, label=label):
                    Employee._base_manager.filter(badge_id="NEW-1").update(
                        badge_id=f"OLD-{number}-{route}"
                    )
                    row = self.person(**{label: "Only In B"})
                    row["Email"] = f"{route}{number}@test.horilla"
                    answer = getattr(self, route)(row)
                    if route == "wizard":
                        self.assertEqual(answer["valid"], 1)
                    self.assertIsNotNone(self.info())
                    self.assertEqual(self.named(label).count(), 2)
                    made = self.named(label).latest("pk")
                    self.assertNotIn(self.company_b, made.company_id.all())

    def test_a_role_or_position_is_looked_up_under_its_own_department(self):
        from base.models import JobPosition, JobRole

        self.give("report", *self.BASE)
        for values in (
            # "Senior" belongs to the Lead of Ops, "Chief" to company B's Lead
            {"Department": "Sales", "Job Position": "Lead", "Job Role": "Senior"},
            {"Department": "Sales", "Job Position": "Lead", "Job Role": "Chief"},
            # "Clerk" belongs to Ops, "Buyer" to company B's Sales
            {"Department": "Sales", "Job Position": "Clerk"},
            {"Department": "Sales", "Job Position": "Buyer"},
        ):
            for route in ("wizard", "modal"):
                with self.subTest(route=route, **values):
                    before = (
                        JobPosition._base_manager.count(),
                        JobRole._base_manager.count(),
                    )
                    getattr(self, route)(self.person(**values))
                    self.assertIsNone(self.info())
                    self.assertEqual(
                        (
                            JobPosition._base_manager.count(),
                            JobRole._base_manager.count(),
                        ),
                        before,
                    )

    def test_control_a_new_role_goes_under_the_persons_own_position(self):
        from base.models import JobRole

        self.give("report", *self.BASE, "base.add_jobrole")
        self.wizard(
            self.person(
                **{"Department": "Sales", "Job Position": "Lead", "Job Role": "Senior"}
            )
        )
        info = self.info()
        self.assertEqual(info.department_id, self.places[("Company A", "Sales")])
        self.assertEqual(info.job_position_id.department_id, info.department_id)
        self.assertEqual(info.job_role_id.job_position_id, info.job_position_id)
        self.assertEqual(JobRole._base_manager.filter(job_role="Senior").count(), 2)

    def test_control_known_names_of_the_own_company_need_no_permission(self):
        self.give("report", *self.BASE)
        for number, route in enumerate(("wizard", "modal")):
            with self.subTest(route=route):
                Employee._base_manager.filter(badge_id="NEW-1").update(
                    badge_id=f"OLD-{number}"
                )
                row = self.person(
                    **{
                        "Department": "Ops",
                        "Job Position": "Lead",
                        "Job Role": "Senior",
                    }
                )
                row["Email"] = f"{route}@test.horilla"
                getattr(self, route)(row)
                self.assertEqual(self.info().job_role_id.job_role, "Senior")

    def test_an_update_looks_a_role_up_under_the_persons_own_position(self):
        from base.models import JobPosition, JobRole

        sales = self.places[("Company A", "Sales")]
        EmployeeWorkInformation._base_manager.filter(employee_id=self.colleague).update(
            department_id=sales,
            job_position_id=JobPosition._base_manager.get(
                department_id=sales, job_position="Lead"
            ),
        )
        self.give("report", *self.BASE)
        row = {"Badge ID": "CL-1", "Job Role": "Senior"}
        answer = self.wizard(row, mode="update")
        self.assertEqual((answer["valid"], answer["error_count"]), (0, 1))
        self.assertEqual(JobRole._base_manager.filter(job_role="Senior").count(), 1)
        self.give("report", "base.add_jobrole")
        self.wizard(row, mode="update")
        info = EmployeeWorkInformation._base_manager.get(employee_id=self.colleague)
        self.assertEqual(info.job_role_id.job_role, "Senior")
        self.assertEqual(info.job_role_id.job_position_id, info.job_position_id)

    def test_creation_itself_asks_for_the_permission(self):
        """Rows that reach the commit unchecked create nothing either."""
        from django.core.exceptions import PermissionDenied

        from employee.methods import methods
        from master_import.datasets.base import Context

        self.give("report", *self.BASE)
        user = self.users["report"]
        row = {
            "Department": "Invented",
            "Job Position": "Invented",
            "Job Role": "Invented",
            "Work Type": "Invented",
            "Shift": "Invented",
            "Employee Type": "Invented",
        }
        for create in (
            methods.bulk_create_department_import,
            methods.bulk_create_work_types,
            methods.bulk_create_shifts,
            methods.bulk_create_employee_types,
        ):
            with self.subTest(create=create.__name__):
                with self.assertRaises(PermissionDenied):
                    create([row], user)
        with self.assertRaises(PermissionDenied):
            methods.bulk_create_job_position_import(
                [{**row, "Department": "Ops"}], user
            )
        with self.assertRaises(PermissionDenied):
            methods.bulk_create_job_role_import(
                [{**row, "Department": "Ops", "Job Position": "Clerk"}], user
            )
        candidate = {"Recruitment": "Invented", "__recruitment_new": "invented"}
        with self.assertRaises(PermissionDenied):
            DATASETS["candidates"].commit(
                [{**candidate, "__job_position": self.a_position().pk}],
                Context(user=user),
            )

    def a_position(self):
        from base.models import JobPosition

        return JobPosition._base_manager.first()

    def test_internal_names_in_a_sheet_are_ignored(self):
        """Columns named like the notes an import keeps on a row are dropped."""
        from base.models import JobPosition

        clerk = JobPosition._base_manager.get(job_position="Clerk")
        EmployeeWorkInformation._base_manager.filter(employee_id=self.colleague).update(
            department_id=clerk.department_id, job_position_id=clerk
        )
        self.give("report", *self.BASE)
        notes = {
            "__pk": self.colleague.pk,
            "__op": "update",
            "__row": 99,
            "__creates": "{}",
            "__structure_new": "Invented",
            "__changes": "x",
            "Phone Error": "x",
        }
        row = self.person(**{"Department": "Sales", "Job Position": "Clerk"}, **notes)
        for route in ("wizard", "modal"):
            with self.subTest(route=route):
                getattr(self, route)(row)
                self.assertIsNone(self.info())
                self.assertEqual(
                    JobPosition._base_manager.filter(job_position="Clerk").count(), 1
                )
        # Without the refused name the same sheet is imported as usual.
        self.modal(self.person(**{"Department": "Ops"}, **notes))
        self.assertEqual(self.info().department_id.department, "Ops")

    def test_internal_names_posted_from_the_review_are_ignored(self):
        self.give("report", *self.BASE)
        client, job = self.upload("report", [self.person()])
        notes = {"__pk": self.colleague.pk, "__op": "update", "__creates": {}}
        client.post(
            reverse("master-import-edits", args=[job.pk]),
            {"edits": {"2": {**notes, "Department": "Ops"}}},
            content_type="application/json",
        )
        job.refresh_from_db()
        self.assertEqual(job.edits, {"2": {"Department": "Ops"}})
        # A stored job that holds them anyway, and a mapping that names them.
        ImportJob.objects.filter(pk=job.pk).update(
            edits={"2": {**notes, "Department": "Ops"}},
            mapping={**job.mapping, "__pk": "Badge ID", "__op": "Email"},
        )
        self.run_job(client, job)
        self.assertEqual(self.info().department_id.department, "Ops")
