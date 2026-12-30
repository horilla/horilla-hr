"""
Who a declared rule lets write.

* The add permission of a role rule does not edit; the role does.
* Views that check the caller themselves say so, so the employee, the manager
  and the candidate keep their normal work.
* A stored secret is not printed on a Django admin page.
"""

import datetime
from unittest import mock

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from horilla.testkit.factories import (
    make_candidate,
    make_employee,
    make_job_position,
    make_recruitment,
    make_stage,
    make_user,
)
from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla.tests.security.test_release_b1_wp8a_form_write_guard import (
    EMPLOYEE_MAY_WRITE,
    walk_forms,
)
from horilla.tests.security.test_release_b1_wp9_get_routes import SeededRoutesCase


class RoleRuleCase(SecurityProofCase):
    def give(self, persona, *names):
        for name in names:
            app_label, codename = name.split(".")
            self.users[persona].user_permissions.add(
                Permission.objects.get(
                    content_type__app_label=app_label, codename=codename
                )
            )
        return self.client_as(persona)


class AddIsNotChangeTests(RoleRuleCase):
    def edit_period(self, client):
        from pms.models import Period

        period = Period.objects.create(
            period_name="before",
            start_date=datetime.date(2026, 1, 1),
            end_date=datetime.date(2026, 3, 31),
        )
        period.company_id.add(self.company_a)
        client.post(
            reverse("period-update", args=[period.pk]),
            {
                "period_name": "after",
                "start_date": "2026-01-01",
                "end_date": "2026-03-31",
                "company_id": [self.company_a.pk],
            },
            **self.HTMX,
        )
        return Period.objects.get(pk=period.pk).period_name

    def edit_talent_pool(self, client):
        from recruitment.models import SkillZone

        zone = SkillZone.objects.create(
            title="before", description="d", company_id=self.company_a
        )
        client.post(
            reverse("skill-zone-update", args=[zone.pk]),
            {"title": "after", "description": "d", "company_id": self.company_a.pk},
            **self.HTMX,
        )
        return SkillZone._base_manager.get(pk=zone.pk).title

    def test_the_add_permission_does_not_edit(self):
        client = self.give("employee", "pms.add_period", "recruitment.add_skillzone")
        self.assertEqual(self.edit_period(client), "before")
        self.assertEqual(self.edit_talent_pool(client), "before")

    def test_the_change_permission_edits(self):
        client = self.give(
            "employee",
            "pms.add_period",
            "pms.change_period",
            "recruitment.add_skillzone",
            "recruitment.change_skillzone",
        )
        self.assertEqual(self.edit_period(client), "after")
        self.assertEqual(self.edit_talent_pool(client), "after")

    def test_a_manager_edits_with_and_without_the_add_permission(self):
        recruitment = make_recruitment(
            company=self.company_a,
            title="R",
            job_position=make_job_position(title="JP"),
        )
        recruitment.recruitment_managers.add(self.employee)
        self.assertEqual(self.edit_talent_pool(self.client_as("employee")), "after")
        client = self.give("employee", "recruitment.add_skillzone")
        self.assertEqual(self.edit_talent_pool(client), "after")

    def test_asking_again_leaves_the_request_as_it_was(self):
        """The refusal of the second question is not shown to anybody."""
        client = self.give("employee", "pms.add_period")
        self.edit_period(client)
        self.assertEqual(
            self.users["employee"].pk, int(client.session["_auth_user_id"])
        )


class CandidatePageTests(RoleRuleCase):
    def setUp(self):
        super().setUp()
        from recruitment.models import CandidateDocument, RecruitmentGeneralSetting

        RecruitmentGeneralSetting.objects.all().delete()
        RecruitmentGeneralSetting.objects.create(
            company_id=self.company_a, candidate_self_tracking=True
        )
        self.recruitment = make_recruitment(
            company=self.company_a,
            title="R1",
            job_position=make_job_position(title="JP1"),
        )
        self.stage = make_stage(recruitment=self.recruitment, stage="S1")
        self.candidate = make_candidate(
            recruitment=self.recruitment, stage=self.stage, email="c1@test.horilla"
        )
        self.document = CandidateDocument.objects.create(
            title="Identity card", candidate_id=self.candidate, status="requested"
        )

    def as_candidate(self, client):
        session = client.session
        session["candidate_id"] = self.candidate.pk
        session.save()
        return client

    def notes(self, client):
        from recruitment.models import StageNote

        client.post(
            reverse("candidate-add-notes", args=[self.candidate.pk]),
            {"description": "hello"},
            **self.HTMX,
        )
        return StageNote.objects.filter(candidate_id=self.candidate).count()

    def upload(self, client):
        client.post(
            reverse("candidate-file-upload", args=[self.document.pk]),
            {
                "document": SimpleUploadedFile(
                    "a.pdf", b"%PDF-1.4\n%%EOF", content_type="application/pdf"
                )
            },
            **self.HTMX,
        )
        self.document.refresh_from_db()
        return bool(self.document.document)

    def test_a_candidate_writes_a_note_and_uploads(self):
        client = self.as_candidate(self.client)
        self.assertEqual(self.notes(client), 1)
        self.assertTrue(self.upload(client))

    def test_a_candidate_in_a_browser_with_an_employee_session(self):
        client = self.as_candidate(self.client_as("employee"))
        self.assertEqual(self.notes(client), 1)
        self.assertTrue(self.upload(client))

    def test_a_recruitment_manager_writes_a_note(self):
        self.recruitment.recruitment_managers.add(self.employee)
        self.assertEqual(self.notes(self.client_as("employee")), 1)

    def test_a_manager_of_another_recruitment_writes_no_note(self):
        other = make_recruitment(
            company=self.company_a,
            title="R2",
            job_position=make_job_position(title="JP2"),
        )
        other.recruitment_managers.add(self.employee)
        client = self.client_as("employee")
        client.raise_request_exception = False
        self.assertEqual(self.notes(client), 0)

    def test_a_viewer_neither_writes_a_note_nor_uploads(self):
        client = self.give(
            "employee",
            "recruitment.view_candidate",
            "recruitment.view_candidatedocument",
        )
        client.raise_request_exception = False
        self.assertEqual(self.notes(client), 0)
        self.assertFalse(self.upload(client))


class LeaveTests(RoleRuleCase):
    def comments(self, client):
        from leave.models import CompensatoryLeaverequestComment

        client.post(
            reverse("create-compensatory-leave-comment", args=[self.request_row.pk]),
            {"comment": "hello"},
            **self.HTMX,
        )
        return CompensatoryLeaverequestComment.objects.filter(
            request_id=self.request_row
        ).count()

    def test_the_employee_and_the_manager_comment_on_a_compensatory_request(self):
        from leave.models import (
            CompensatoryLeaveRequest,
            LeaveGeneralSetting,
            LeaveType,
        )

        LeaveGeneralSetting.objects.all().delete()
        LeaveGeneralSetting.objects.create(compensatory_leave=True)
        leave_type = LeaveType.objects.create(name="Comp", is_compensatory_leave=True)
        self.request_row = CompensatoryLeaveRequest(
            leave_type_id=leave_type,
            employee_id=self.employee,
            requested_days=1,
            description="worked on a holiday",
        )
        CompensatoryLeaveRequest.save_base(self.request_row, raw=True)
        work = self.employee.employee_work_info
        work.reporting_manager_id = self.colleague
        work.save()
        self.assertEqual(self.comments(self.client_as("employee")), 1)
        self.assertEqual(self.comments(self.client_as("colleague")), 2)

    def test_seeing_the_past_leave_rule_does_not_switch_it(self):
        from leave.models import EmployeePastLeaveRestrict

        def switched_off(client):
            EmployeePastLeaveRestrict.objects.all().delete()
            client.post(reverse("employee-past-leave-restriction"), {}, **self.HTMX)
            return EmployeePastLeaveRestrict.objects.filter(enabled=False).exists()

        client = self.give("employee", "leave.view_leavegeneralsetting")
        self.assertFalse(switched_off(client))
        client = self.give("employee", "leave.change_leavegeneralsetting")
        self.assertTrue(switched_off(client))


class AdminPageTests(RoleRuleCase):
    SECRET = "stored-secret-value"

    def setUp(self):
        super().setUp()
        from horilla_ldap.models import LDAPSettings

        self.row = LDAPSettings.objects.create(
            ldap_server="ldap://a.invalid",
            bind_dn="cn=a",
            bind_password=self.SECRET,
            base_dn="dc=a",
        )
        self.url = reverse("admin:horilla_ldap_ldapsettings_change", args=[self.row.pk])

    def test_a_viewer_of_the_admin_page_does_not_see_the_secret(self):
        client = self.staff("horilla_ldap.view_ldapsettings")
        response = client.get(self.url)
        self.assertContains(response, "ldap://a.invalid")
        self.assertNotContains(response, self.SECRET)

    def test_a_save_without_a_new_secret_keeps_it(self):
        client = self.client_as("superuser")
        self.assertNotContains(client.get(self.url), self.SECRET)
        data = {"ldap_server": "ldap://a.invalid", "bind_dn": "cn=b", "base_dn": "dc=a"}
        client.post(self.url, {**data, "bind_password": ""})
        self.row.refresh_from_db()
        self.assertEqual(self.row.bind_dn, "cn=b")
        self.assertEqual(self.row.bind_password, self.SECRET)

    def test_a_new_address_asks_for_the_secret_again(self):
        client = self.client_as("superuser")
        data = {"ldap_server": "ldap://b.invalid", "bind_dn": "cn=a", "base_dn": "dc=a"}
        client.post(self.url, {**data, "bind_password": ""})
        self.row.refresh_from_db()
        self.assertEqual(self.row.ldap_server, "ldap://a.invalid")
        client.post(self.url, {**data, "bind_password": "new-one"})
        self.row.refresh_from_db()
        self.assertEqual(self.row.ldap_server, "ldap://b.invalid")
        self.assertEqual(self.row.bind_password, "new-one")

    def test_a_device_asks_only_for_the_secret_of_its_type(self):
        from biometric.forms import BiometricDeviceForm
        from biometric.models import BiometricDevices

        def moved(machine_type, **secrets):
            device = BiometricDevices.objects.create(
                name="Gate",
                machine_type=machine_type,
                machine_ip="192.0.2.1",
                port=4370,
                bio_username="user",
                company_id=self.company_a,
                **secrets,
            )
            data = {
                "name": "Gate",
                "machine_type": machine_type,
                "machine_ip": "192.0.2.2",
                "port": "4370",
                "bio_username": "user",
                "device_direction": device.device_direction,
                "company_id": self.company_a.pk,
            }
            form = BiometricDeviceForm(data, instance=device)
            form._post_clean = lambda: None  # the model asks the device itself
            form.full_clean()
            return set(form.errors)

        self.assertEqual(moved("zk", zk_password="1234"), {"zk_password"})
        self.assertEqual(moved("zk", zk_password="0"), set())
        self.assertEqual(
            moved("cosec", bio_password="s", zk_password="1234"), {"bio_password"}
        )

    def staff(self, *permissions):
        self.users["employee"].is_staff = True
        self.users["employee"].save()
        return self.give("employee", *permissions)

    def test_a_user_editor_does_not_make_a_superuser(self):
        client = self.staff("horilla_auth.change_horillauser")
        own = self.users["employee"]
        url = reverse("admin:horilla_auth_horillauser_change", args=[own.pk])
        page = client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, own.password)
        data = {"username": own.username, "is_active": "on", "is_superuser": "on"}
        client.post(url, data)
        own.refresh_from_db()
        self.assertFalse(own.is_superuser)

        root = self.users["superuser"]
        url = reverse("admin:horilla_auth_horillauser_change", args=[root.pk])
        client.post(url, {"username": "renamed", "is_active": ""})
        root.refresh_from_db()
        self.assertTrue(root.is_active)
        self.assertNotEqual(root.username, "renamed")

    def test_the_app_sign_ins_are_listed_without_their_tokens(self):
        from rest_framework_simplejwt.token_blacklist.models import OutstandingToken
        from rest_framework_simplejwt.tokens import RefreshToken

        token = str(RefreshToken.for_user(self.users["colleague"]))
        row = OutstandingToken.objects.get(user=self.users["colleague"])
        client = self.staff("token_blacklist.view_outstandingtoken")
        page = client.get(
            reverse("admin:token_blacklist_outstandingtoken_change", args=[row.pk])
        )
        self.assertContains(page, row.jti)
        self.assertNotContains(page, token)

    def test_no_admin_page_of_a_model_with_secrets_prints_them(self):
        """Every registered model: a field named like a secret is covered."""
        import re

        from django.contrib import admin
        from django.db import models

        from horilla.secret_fields import SecretFieldsAdmin

        named_like_a_secret = re.compile(
            r"(secret|password|api_key|(^|_)token)$", re.IGNORECASE
        )
        uncovered = []
        for model, model_admin in admin.site._registry.items():
            secret = getattr(model_admin, "secret_fields", ())
            covered = {*secret, *(model_admin.exclude or ())}
            for field in model._meta.concrete_fields:
                if (
                    field.editable
                    and isinstance(field, (models.CharField, models.TextField))
                    and named_like_a_secret.search(field.name)
                    and field.name not in covered
                ):
                    uncovered.append(f"{model._meta.label}.{field.name}")
            if secret:
                self.assertIsInstance(model_admin, SecretFieldsAdmin)
                names = {field.name for field in model._meta.concrete_fields}
                self.assertLessEqual(set(secret), names, model._meta.label)
        self.assertEqual(uncovered, [])

    def test_no_admin_list_can_be_filtered_by_a_secret(self):
        from django.contrib import admin

        from horilla.encrypted_fields import secret_field_names

        # The log of sign-ins shows this one: a hash made for the log.
        shown = {"axes.AccessLog.session_hash"}
        open_to_filters = [
            f"{model._meta.label}.{name}"
            for model, model_admin in admin.site._registry.items()
            for name in secret_field_names(model)
            if model_admin.lookup_allowed(f"{name}__startswith", "a")
        ]
        self.assertEqual(set(open_to_filters) - shown, set())

    def test_a_filter_on_a_hidden_field_is_refused(self):
        client = self.client_as("superuser")
        users = reverse("admin:horilla_auth_horillauser_changelist")
        notes = reverse("admin:notifications_notification_changelist")
        self.assertEqual(client.get(users + "?is_active=1").status_code, 200)
        self.assertEqual(client.get(notes + "?unread=1").status_code, 200)
        for url in (
            users + "?password__startswith=a",
            notes + "?data__redirect__startswith=a",
            notes + "?description__contains=a",
            reverse("admin:recruitment_candidate_changelist")
            + "?portal_password__startswith=a",
        ):
            with self.subTest(url=url):
                self.assertEqual(client.get(url).status_code, 400)


class RecordOfNobodyTests(RoleRuleCase):
    def test_naming_an_own_report_does_not_open_a_request_of_nobody(self):
        from horilla_documents.models import DocumentRequest

        row = DocumentRequest.objects.create(title="before", format="any")
        self.client_as("manager_of_one").post(
            reverse("document-request-update", args=[row.pk]),
            {
                "title": "after",
                "format": "any",
                "max_size": "5",
                "employee_id": [self.report.pk],
            },
            **self.HTMX,
        )
        row.refresh_from_db()
        self.assertEqual(row.title, "before")

    def test_a_manager_edits_the_request_of_a_report(self):
        from horilla_documents.models import DocumentRequest

        row = DocumentRequest.objects.create(title="before", format="any")
        row.employee_id.add(self.report)
        self.client_as("manager_of_one").post(
            reverse("document-request-update", args=[row.pk]),
            {
                "title": "after",
                "format": "any",
                "max_size": "5",
                "employee_id": [self.report.pk],
            },
            **self.HTMX,
        )
        row.refresh_from_db()
        self.assertEqual(row.title, "after")


class DriveBackupTests(RoleRuleCase):
    """The set-up page exists on PostgreSQL only."""

    def setUp(self):
        super().setUp()
        from django.db import connection

        from horilla_backup.models import GoogleDriveBackup

        if connection.vendor != "postgresql":
            self.skipTest("the page is not served on this database")
        self.row = GoogleDriveBackup.objects.create(
            gdrive_folder_id="before",
            refresh_token="stored-token-value",
            backup_db=True,
            backup_media=False,
            interval=True,
            fixed=False,
            seconds=60,
        )

    def folder_after(self, client):
        client.post(
            reverse("gdrive"),
            {
                "gdrive_folder_id": "after",
                "backup_db": "on",
                "interval": "on",
                "seconds": "60",
            },
        )
        self.row.refresh_from_db()
        return self.row.gdrive_folder_id

    # The backup is switched off; the rule has to hold when it is offered again.
    @mock.patch("horilla_backup.views.drive_backup_runs", return_value=True)
    def test_only_the_change_permission_moves_the_backup(self, _runs):
        client = self.give("employee", "horilla_backup.add_localbackup")
        self.assertNotContains(client.get(reverse("gdrive")), "stored-token-value")
        self.assertEqual(self.folder_after(client), "before")
        client = self.give("employee", "horilla_backup.change_localbackup")
        self.assertEqual(self.folder_after(client), "after")
        self.assertEqual(self.row.refresh_token, "stored-token-value")


class AddPermissionNeverEditsTest(SeededRoutesCase):
    """
    The walk of test_release_b1_wp8a_form_write_guard on existing rows, as a
    user who holds every ``add_`` and ``view_`` permission and no ``change_``.
    """

    # Another permission is the rule of the page, on purpose.
    PERMISSION_OF_ANOTHER_MODEL = {
        "settings-update-skills": "the skill names belong to the recruitment setup"
    }

    def test_add_permissions_never_pass_an_edit(self):
        # A new person: the sample rows give roles to the first ones.
        user = make_user("only_adds", password=PASSWORD)
        make_employee(
            company=self.company_a,
            email="only_adds@test.horilla",
            first_name="Only",
            last_name="Adds",
            user=user,
        )
        self.users["only_adds"] = user
        user.user_permissions.add(
            *Permission.objects.filter(codename__regex=r"^(add|view)_")
        )
        # Some of these forms call an outside service; the walk stays offline.
        with mock.patch("socket.getaddrinfo", side_effect=OSError("offline")):
            observations, _unseen = walk_forms(
                self.client_as("only_adds"), numbers=(1, 2)
            )
        edits = [item for item in observations if item.editing]
        self.assertGreater(len({item.name for item in edits}), 45)
        passed = sorted(
            {
                str(item)
                for item in edits
                if item.allowed
                and item.name not in EMPLOYEE_MAY_WRITE
                and item.name not in self.PERMISSION_OF_ANOTHER_MODEL
            }
        )
        self.assertEqual(passed, [], "\n" + "\n".join(passed))
