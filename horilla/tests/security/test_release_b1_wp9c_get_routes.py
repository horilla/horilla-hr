"""A plain page request never changes data in recruitment, onboarding,
offboarding, performance, projects, helpdesk and the smaller apps: the routes
that write answer a GET with 405, and the same action sent as a POST by a
person who may do it still works."""

from django.urls import NoReverseMatch, get_resolver, reverse

from horilla.testkit.factories import (
    make_candidate,
    make_job_position,
    make_recruitment,
    make_stage,
)
from horilla.tests.security.base import SecurityProofCase
from recruitment.models import Candidate, SkillZone, StageNote

RECRUITMENT_ROUTES = (
    "recruitment-close-pipeline",
    "recruitment-reopen-pipeline",
    "update-candidate-stage-and-sequence",
    "update-candidate-sequence",
    "candidate-stage-change",
    "recruitment-archive",
    "candidate-schedule-date-update",
    "candidate-stage-update",
    "candidate-can-view-note",
    "delete-stage-note-file",
    "delete-individual-note-file",
    "delete-interview",
    "interview-employee-remove",
    "candidate-conversion",
    "delete-profile-image",
    "send-acknowledgement",
    "candidate-sequence-update",
    "stage-sequence-update",
    "skill-zone-delete",
    "skill-zone-archive",
    "skill-zone-cand-archive",
    "skill-zone-cand-delete",
    "delete-candidate-rejection",
    "create-candidate-rating",
    "update-candidate-rating",
    "candidate-self-tracking",
    "candidate-self-tracking-rating-option",
    "default-probation-period",
    "delete-reject-reasons",
    "delete-skills",
    "delete-resume-file",
    "candidate-document-approve",
    "candidate-document-delete",
    "note-delete",
    "note-delete-individual",
    "rec-candidate-archive",
    "recruitment-survey-question-template-delete",
    "survey-template-delete",
    "delete-linkedin-account",
    "update-isactive-linkedin-account",
)

ONBOARDING_ROUTES = (
    "assign-task",
    "candidate-delete",
    "email-send",
    "offer-letter-bulk-status-update",
    "onboarding-candidate-bulk-delete",
    "onboarding-candidate-sequence-update",
    "stage-delete",
    "task-delete",
    "update-offer-letter-status",
    "change-task-status",
)

OFFBOARDING_ROUTES = (
    "change-offboarding-stage",
    "delete-note-attachment",
    "delete-offboarding",
    "delete-offboarding-employee",
    "delete-offboarding-stage",
    "delete-offboarding-task",
    "delete-resignation-comment-file",
    "delete-resignation-request",
    "enable-resignation-request",
    "offboarding-assign-task",
    "offboarding-change-stage",
    "offboarding-note-delete",
    "resignation-request-delete-comment",
    "update-letter-status",
    "update-task-status",
)

PMS_ROUTES = (
    "archive-anonymous-feedback",
    "archive-employee-objective",
    "archive-key-result",
    "archive-meeting",
    "assignees-remove",
    "change-employee-objective-status",
    "delete-anonymous-feedback",
    "delete-bonus-point-setting",
    "delete-employee-bonus-point",
    "delete-employee-keyresult",
    "delete-employee-objective",
    "employee-keyresult-update-status",
    "feedback-archive",
    "feedback-bulk-archive",
    "feedback-bulk-delete",
    "feedback-delete",
    "feedback-detailed-view-status",
    "key-result-current-value-update",
    "meeting-employee-remove",
    "meeting-manager-remove",
    "objective-archive",
    "objective-bulk-archive",
    "objective-bulk-delete",
    "objective-delete",
    "objective-detailed-view-key-result-status",
    "objective-detailed-view-objective-status",
    "objective-manager-remove",
    "objectives-bulk-archive",
    "objectives-bulk-delete",
    "period-delete",
    "question-delete",
    "question-template-delete",
    "update-isactive-bonuspoint-setting",
    "key-result-remove",
)

PROJECT_ROUTES = (
    "change-project-status",
    "delete-project",
    "delete-project-stage",
    "delete-task",
    "delete-time-sheet",
    "drag-and-drop-stage",
    "drag-and-drop-task",
    "project-archive",
    "project-bulk-archive",
    "task-all-archive",
    "task-all-bulk-archive",
    "task-all-bulk-delete",
    "task-stage-change",
    "update-project-task-status",
)

HELPDESK_ROUTES = (
    "approve-claim-request",
    "change-ticket-status",
    "comment-delete",
    "comment-edit",
    "delete-ticket-document",
    "department-manager-delete",
    "faq-category-delete",
    "faq-delete",
    "remove-tag",
    "ticket-archive",
    "ticket-change-tag",
    "ticket-delete",
    "ticket-status-change",
    "tickets-bulk-archive",
    "tickets-bulk-delete",
    "update-deadline",
    "update-priority",
)

OTHER_ROUTES = (
    "delete-automation",
    "gdrive_start_stop",
    "gdrive_delete",
    "create-interview-google-meeting",
    "create-pms-google-meeting",
    "generic-template-creation",
)

# Routes whose name is shared with a page that only reads: the address is given.
POST_ONLY_ADDRESSES = (
    "/onboarding/stage-sequence-update/",
    "/onboarding/assign-task-pipeline/1/1/",
    "/inbox/notifications/delete/1/",
)

POST_ONLY_ROUTES = (
    RECRUITMENT_ROUTES
    + ONBOARDING_ROUTES
    + OFFBOARDING_ROUTES
    + PMS_ROUTES
    + PROJECT_ROUTES
    + HELPDESK_ROUTES
    + OTHER_ROUTES
)


def urls_of(name):
    """Every address of the route ``name``, with 1 for each number in it."""
    found = []
    for (
        _possibility,
        _pattern,
        _defaults,
        converters,
    ) in get_resolver().reverse_dict.getlist(name):
        kwargs = {
            key: 1 if type(conv).__name__ == "IntConverter" else "x"
            for key, conv in converters.items()
        }
        try:
            found.append(reverse(name, kwargs=kwargs))
        except NoReverseMatch:
            continue
    return sorted(set(found))


class PlainRequestTests(SecurityProofCase):
    def test_every_converted_route_refuses_get(self):
        client = self.client_as("superuser")
        for name in POST_ONLY_ROUTES:
            urls = urls_of(name)
            self.assertTrue(urls, f"no address for {name}")
            for url in urls:
                for headers in ({}, self.HTMX):
                    with self.subTest(route=name, url=url, htmx=bool(headers)):
                        self.assertEqual(client.get(url, **headers).status_code, 405)

    def test_every_converted_address_refuses_get(self):
        client = self.client_as("superuser")
        for url in POST_ONLY_ADDRESSES:
            for headers in ({}, self.HTMX):
                with self.subTest(url=url, htmx=bool(headers)):
                    self.assertEqual(client.get(url, **headers).status_code, 405)


class RecruitmentCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.recruitment = make_recruitment(
            company=cls.company_a,
            title="Opening",
            job_position=make_job_position(title="Role"),
        )
        cls.stage = make_stage(recruitment=cls.recruitment)
        cls.next_stage = make_stage(
            recruitment=cls.recruitment, stage="Interview", stage_type="interview"
        )
        cls.candidate = make_candidate(
            recruitment=cls.recruitment,
            stage=cls.stage,
            email="candidate@test.horilla",
            name="Cand Idate",
        )

    def fresh(self):
        return Candidate.objects.entire().get(pk=self.candidate.pk)


class RecruitmentWriteTests(RecruitmentCase):
    def test_conversion_needs_a_post(self):
        url = reverse("candidate-conversion", args=[self.candidate.pk])
        client = self.client_as("superuser")
        for headers in ({}, self.HTMX):
            self.assertEqual(client.get(url, **headers).status_code, 405)
        self.assertIsNone(self.fresh().converted_employee_id)

        response = client.post(url)
        self.assertIn(response.status_code, (200, 204, 302))
        self.assertIsNotNone(self.fresh().converted_employee_id)

    def test_stage_move_needs_a_post(self):
        url = reverse("candidate-stage-update", args=[self.candidate.pk])
        client = self.client_as("superuser")
        self.assertEqual(
            client.get(url, {"stageId": self.next_stage.pk}).status_code, 405
        )
        self.assertEqual(self.fresh().stage_id, self.stage)

        response = client.post(url, {"stageId": self.next_stage.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.fresh().stage_id, self.next_stage)

    def test_archive_needs_a_post(self):
        url = reverse("rec-candidate-archive", args=[self.candidate.pk])
        client = self.client_as("superuser")
        for headers in ({}, self.HTMX):
            self.assertEqual(client.get(url, **headers).status_code, 405)
        self.assertTrue(self.fresh().is_active)

        self.assertEqual(client.post(url, **self.HTMX).status_code, 204)
        self.assertFalse(self.fresh().is_active)

    def test_recruitment_archive_and_close_need_a_post(self):
        client = self.client_as("superuser")
        for name, field, after in (
            ("recruitment-close-pipeline", "closed", True),
            ("recruitment-reopen-pipeline", "closed", False),
            ("recruitment-archive", "is_active", False),
        ):
            url = reverse(name, args=[self.recruitment.pk])
            before = getattr(self.reload_recruitment(), field)
            self.assertEqual(client.get(url).status_code, 405)
            self.assertEqual(getattr(self.reload_recruitment(), field), before)
            self.assertEqual(client.post(url).status_code, 302)
            self.assertEqual(getattr(self.reload_recruitment(), field), after, name)

    def reload_recruitment(self):
        return type(self.recruitment).objects.entire().get(pk=self.recruitment.pk)

    def test_delete_needs_a_post(self):
        note = StageNote.objects.create(
            candidate_id=self.candidate, description="note", stage_id=self.stage
        )
        pool = SkillZone.objects.create(title="Pool", description="pool")
        client = self.client_as("superuser")
        for url in (
            reverse("note-delete", args=[note.pk]),
            reverse("skill-zone-delete", args=[pool.pk]),
        ):
            for headers in ({}, self.HTMX):
                self.assertEqual(client.get(url, **headers).status_code, 405)
        self.assertTrue(StageNote.objects.filter(pk=note.pk).exists())
        self.assertTrue(SkillZone.objects.filter(pk=pool.pk).exists())

        client.post(reverse("note-delete", args=[note.pk]), **self.HTMX)
        client.post(reverse("skill-zone-delete", args=[pool.pk]), **self.HTMX)
        self.assertFalse(StageNote.objects.filter(pk=note.pk).exists())
        self.assertFalse(SkillZone.objects.filter(pk=pool.pk).exists())

    def test_the_pipeline_tab_strip_comes_back_after_a_posted_close(self):
        url = reverse("recruitment-close-pipeline", args=[self.recruitment.pk])
        response = self.client_as("superuser").post(
            url, HTTP_HX_REQUEST="true", HTTP_HX_TARGET="pipelineTabStrip"
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.reload_recruitment().closed)

    def test_an_employee_without_the_permission_is_still_refused(self):
        url = reverse("rec-candidate-archive", args=[self.candidate.pk])
        self.client_as("employee").post(url)
        self.assertTrue(self.fresh().is_active)


class OtherAppWriteTests(RecruitmentCase):
    """One write of each other app: GET changes nothing, POST does the job."""

    def refused_then_done(self, url, exists, data=None, **headers):
        client = self.client_as("superuser")
        for get_headers in ({}, self.HTMX):
            self.assertEqual(
                client.get(url, data or {}, **get_headers).status_code, 405
            )
        self.assertTrue(exists(), "a GET changed the record")
        response = client.post(url, data or {}, **headers)
        self.assertLess(response.status_code, 400)
        self.assertFalse(exists(), "the POST did not do the job")

    def test_onboarding_bulk_delete(self):
        self.refused_then_done(
            reverse("onboarding-candidate-bulk-delete"),
            lambda: Candidate.objects.entire().filter(pk=self.candidate.pk).exists(),
            {"ids": f"[{self.candidate.pk}]"},
        )

    def test_offboarding_delete(self):
        from offboarding.models import Offboarding

        offboarding = Offboarding.objects.create(
            title="Exit", description="exit", company_id=self.company_a
        )
        self.refused_then_done(
            reverse("delete-offboarding", args=[offboarding.pk]),
            lambda: Offboarding.objects.entire().filter(pk=offboarding.pk).exists(),
        )

    def test_pms_period_delete(self):
        from pms.models import Period

        period = Period.objects.create(
            period_name="Year", start_date="2026-01-01", end_date="2026-12-31"
        )
        self.refused_then_done(
            reverse("period-delete", args=[period.pk]),
            lambda: Period.objects.entire().filter(pk=period.pk).exists(),
        )

    def test_project_archive(self):
        from project.models import Project

        project = Project.objects.create(
            title="Build", start_date="2026-01-01", description="build"
        )
        self.refused_then_done(
            reverse("project-archive", args=[project.pk]),
            lambda: Project.objects.entire().get(pk=project.pk).is_active,
        )

    def test_helpdesk_faq_category_delete(self):
        from helpdesk.models import FAQCategory

        category = FAQCategory.objects.create(title="How to")
        self.refused_then_done(
            reverse("faq-category-delete", args=[category.pk]),
            lambda: FAQCategory.objects.entire().filter(pk=category.pk).exists(),
        )

    def test_automation_delete(self):
        from horilla_automations.models import MailAutomation

        MailAutomation.objects.bulk_create(
            [
                MailAutomation(
                    title="On hire",
                    model="employee.models.Employee",
                    mail_to="[]",
                    mail_details="instance",
                    trigger="on_create",
                    condition="[]",
                )
            ]
        )
        automation = MailAutomation.objects.get(title="On hire")
        self.refused_then_done(
            reverse("delete-automation", args=[automation.pk]),
            lambda: MailAutomation.objects.filter(pk=automation.pk).exists(),
        )

    def test_backup_setup_delete(self):
        from horilla_backup.models import GoogleDriveBackup

        GoogleDriveBackup.objects.bulk_create(
            [GoogleDriveBackup(gdrive_folder_id="folder")]
        )
        self.refused_then_done(
            reverse("gdrive_delete"), lambda: GoogleDriveBackup.objects.exists()
        )

    def test_notification_delete(self):
        from notifications.models import Notification
        from notifications.signals import notify

        notify.send(
            self.employee, recipient=self.super_user, verb="Hello", redirect="/"
        )
        notification = Notification.objects.get(recipient=self.super_user)
        self.refused_then_done(
            reverse("notifications:delete", args=[notification.slug]),
            lambda: Notification.objects.filter(
                pk=notification.pk, deleted=False
            ).exists(),
        )
