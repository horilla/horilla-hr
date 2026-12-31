"""Every model that belongs to a company returns the rows of the caller's companies."""

from django.apps import apps
from django.db.models import FileField
from django.test import SimpleTestCase

from base.horilla_company_manager import (
    CompanyOfEitherManager,
    CompanyRowsManager,
    HorillaCompanyManager,
)
from horilla.company_scope import company_paths
from horilla.horilla_middlewares import set_selected_company
from horilla.tests.security.base import SecurityProofCase
from offboarding.models import (
    ExitReason,
    Offboarding,
    OffboardingEmployee,
    OffboardingNote,
    OffboardingStage,
    OffboardingTask,
)
from pms.models import AnonymousFeedback

# Models that lead to a company and keep the plain manager, and why. A new model that
# leads to a company needs a HorillaCompanyManager (or CompanyRowsManager) or a line here.
FOR_THE_PERSON = "looked up for the person or company concerned, whatever is selected"
PARENT_ONLY = "reached only from the record it belongs to"
OWN_ROWS = "a personal setting, read for the signed-in person only"
SUPERUSER = "managed by superusers only"
PLAIN = {
    "accessibility.DefaultAccessibility": "one setting for the installation",
    "base.CompanyGroupAssignment": "the roles themselves; the company rule is built on them",
    "base.CompanyLanguageSetting": FOR_THE_PERSON,
    "base.DashboardEmployeeCharts": OWN_ROWS,
    "base.DefaultExportPermission": FOR_THE_PERSON,
    "base.DynamicEmailConfiguration": SUPERUSER,
    "base.ForcePasswordChangeSetting": FOR_THE_PERSON,
    "base.IntegrationApps": FOR_THE_PERSON,
    "base.NotificationSound": OWN_ROWS,
    "base.SetupChecklistDismissal": FOR_THE_PERSON,
    "facedetection.EmployeeFaceDetection": FOR_THE_PERSON,
    "facedetection.EmployeeFacePolicy": FOR_THE_PERSON,
    "facedetection.FaceChallenge": FOR_THE_PERSON,
    "facedetection.FaceDetection": FOR_THE_PERSON,
    "facedetection.FaceEvent": FOR_THE_PERSON,
    "facedetection.FaceRegistrationRequest": FOR_THE_PERSON,
    "geofencing.GeoFencing": FOR_THE_PERSON,
    "horilla_audit.HistoryTrackingFields": FOR_THE_PERSON,
    "horilla_automations.MailAutomation": "one set of rules for the installation",
    "horilla_meet.GoogleCredential": OWN_ROWS,
    "horilla_meet.InterviewMeetingLink": PARENT_ONLY,
    "horilla_meet.PmsMeetingLink": PARENT_ONLY,
    "horilla_theme.CompanyTheme": FOR_THE_PERSON,
    "horilla_views.ColumnOrder": OWN_ROWS,
    "leave.LeaveRequestConditionApproval": PARENT_ONLY,
    "payroll.AllowanceSlab": PARENT_ONLY,
    "payroll.EncashmentGeneralSettings": "one setting for the installation",
    "whatsapp.WhatsappFlowDetails": PARENT_ONLY,
}


def leads_to_company(model):
    """A foreign key to a company, or to a model that belongs to one."""
    for field in model._meta.get_fields():
        if not (field.is_relation and getattr(field, "many_to_one", False)):
            continue
        target = field.related_model
        if target is None or isinstance(target, str):
            continue
        if target._meta.label == "base.Company" or company_paths(target):
            yield field.name


class EveryModelTests(SimpleTestCase):
    def models(self):
        for model in apps.get_models():
            if model._meta.model_name.startswith("historical") or model._meta.proxy:
                continue
            if model.__module__.endswith("audit") or hasattr(model, "history_id"):
                continue
            if ".tests." in model.__module__:  # made by another test, in no database
                continue
            yield model

    def test_a_model_that_leads_to_a_company_has_the_manager(self):
        missing = {}
        for model in self.models():
            if model._meta.app_label in ("auditlog", "admin", "notifications"):
                continue
            if isinstance(model._default_manager, HorillaCompanyManager):
                continue
            fields = sorted(
                set(leads_to_company(model)) - {"created_by", "modified_by"}
            )
            if fields and model._meta.label not in PLAIN:
                missing[model._meta.label] = fields
        self.assertEqual(missing, {})

    def test_a_file_other_records_hold_has_the_company_of_those_records(self):
        missing = []
        for model in self.models():
            holds_file = any(isinstance(f, FileField) for f in model._meta.fields)
            holders = [
                relation.related_model
                for relation in model._meta.related_objects
                if relation.many_to_many and company_paths(relation.related_model)
            ]
            if holds_file and holders and not company_paths(model):
                missing.append(model._meta.label)
        self.assertEqual(missing, [])

    def test_the_list_of_exceptions_is_current(self):
        scoped = [
            label
            for label in PLAIN
            if apps.is_installed(label.split(".")[0])
            and isinstance(
                apps.get_model(label)._default_manager, HorillaCompanyManager
            )
        ]
        self.assertEqual(scoped, [])

    def test_every_company_path_leads_to_a_company(self):
        wrong = []
        for model in self.models():
            manager = model._default_manager
            if not isinstance(manager, HorillaCompanyManager):
                continue
            paths = company_paths(model)
            if not paths and manager.company_filter_path:
                wrong.append(model._meta.label)
            for path in paths:
                target = model
                for part in path.split("__"):
                    target = manager._resolve_related_field(target, part).related_model
                if target._meta.label != "base.Company":
                    wrong.append(model._meta.label)
        self.assertEqual(wrong, [])

    def test_the_manager_of_a_reverse_relation_keeps_the_path(self):
        manager = OffboardingStage(pk=1).offboardingtask_set
        self.assertIsInstance(manager, CompanyRowsManager)
        self.assertEqual(
            manager.company_filter_path, "stage_id__offboarding_id__company_id"
        )
        self.assertIsInstance(AnonymousFeedback.objects, CompanyOfEitherManager)


class RowsOfOneCompanyTests(SecurityProofCase):
    def setUp(self):
        self.addCleanup(set_selected_company, None)

    def exit_process(self, company, person):
        process = Offboarding.objects.create(
            title=f"Exit {company}", description="x", company_id=company
        )
        stage = OffboardingStage.objects.create(
            title="Talk", type="interview", offboarding_id=process
        )
        leaver = OffboardingEmployee.objects.create(employee_id=person, stage_id=stage)
        return [
            stage,
            OffboardingTask.objects.create(title=f"Task {company}", stage_id=stage),
            OffboardingNote.objects.create(description="note", employee_id=leaver),
            ExitReason.objects.create(
                title="why", description="x", offboarding_employee_id=leaver
            ),
        ]

    def test_offboarding_records_of_the_selected_company_only(self):
        own = self.exit_process(self.company_a, self.colleague)
        foreign = self.exit_process(self.company_b, self.other)
        set_selected_company(self.company_a.pk)
        for row, other in zip(own, foreign):
            with self.subTest(type(row).__name__):
                rows = type(row).objects
                self.assertTrue(rows.filter(pk=row.pk).exists())
                self.assertFalse(rows.filter(pk=other.pk).exists())
                self.assertTrue(rows.entire().filter(pk=other.pk).exists())
        set_selected_company(None)
        self.assertIn(foreign[0], OffboardingStage.objects.all())

    def test_what_a_former_employee_wrote_stays_visible(self):
        note = self.exit_process(self.company_a, self.colleague)[2]
        type(self.colleague)._base_manager.filter(pk=self.colleague.pk).update(
            is_active=False
        )
        set_selected_company(self.company_a.pk)
        self.assertIn(note, OffboardingNote.objects.all())

    def test_anonymous_feedback_follows_whom_it_is_about(self):
        def feedback(**about):
            return AnonymousFeedback.objects.create(feedback_subject="s", **about)

        general = feedback()
        own = feedback(based_on="employee", employee_id=self.colleague)
        foreign = feedback(based_on="employee", employee_id=self.other)
        set_selected_company(self.company_a.pk)
        self.assertEqual(set(AnonymousFeedback.objects.all()), {general, own})
        set_selected_company(self.company_b.pk)
        self.assertEqual(set(AnonymousFeedback.objects.all()), {general, foreign})
