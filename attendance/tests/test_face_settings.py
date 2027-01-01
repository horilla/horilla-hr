"""The Face Detection settings page and what its actions do."""

from unittest import mock

from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse

from employee.models import EmployeeWorkInformation
from facedetection import services
from facedetection.engine import set_engine
from facedetection.models import (
    EmployeeFacePolicy,
    FaceDetection,
    FaceEvent,
    FaceRegistrationRequest,
)
from facedetection.tests.fakes import FakeEngine
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user

PAGE = "face-detection-settings"


class FaceSettingsBase(TestCase):
    def setUp(self):
        set_selected_company(None)
        set_engine(FakeEngine())
        self.addCleanup(set_engine, None)
        self.company = make_company("Face Settings Co")
        admin_user = make_user("fs_admin", is_superuser=True)
        self.admin = make_employee(
            company=self.company, email="fsadmin@test.horilla", user=admin_user
        )
        self.manager = make_employee(
            company=self.company, email="fsmgr@test.horilla", user=make_user("fs_mgr")
        )
        self.alice = make_employee(
            company=self.company,
            email="fsalice@test.horilla",
            user=make_user("fs_alice"),
        )
        EmployeeWorkInformation.objects.filter(employee_id=self.alice).update(
            reporting_manager_id=self.manager
        )
        self.alice.refresh_from_db()
        self.client.force_login(type(admin_user).objects.get(pk=admin_user.pk))
        session = self.client.session
        session["selected_company"] = str(self.company.id)
        session.save()

    def post(self, name, *args, **data):
        return self.client.post(reverse(name, args=args), data)

    def admin_registers(self):
        FaceDetection.objects.update_or_create(
            company_id=self.company, defaults={"start": True}
        )
        from facedetection.models import FaceChallenge
        from facedetection.tests.fakes import photo

        services.register(
            self.admin,
            photo("admin"),
            photo("admin", yaw=0.4),
            services.issue_challenge(self.admin, FaceChallenge.REGISTER).token,
        )


class FaceSettingsTests(FaceSettingsBase):
    def test_page_renders_for_an_admin_and_not_for_an_employee(self):
        self.assertEqual(self.client.get(reverse(PAGE)).status_code, 200)
        self.client.force_login(self.alice.employee_user_id)
        self.assertNotEqual(self.client.get(reverse(PAGE)).status_code, 200)

    def test_saving_the_policy_creates_the_company_row(self):
        self.admin_registers()
        response = self.post(
            "face-detection-policy-save",
            start="on",
            require_authorization="on",
            authorization_method="request",
            block_web_checkin="on",
            verify_privileged="on",
            max_failed_attempts="3",
        )
        self.assertEqual(response.status_code, 302)
        row = FaceDetection.objects.get(company_id=self.company)
        self.assertTrue(
            row.start
            and row.require_authorization
            and row.block_web_checkin
            and row.verify_privileged
        )
        self.assertEqual(
            (row.authorization_method, row.max_failed_attempts), ("request", 3)
        )
        self.assertTrue(FaceEvent.objects.filter(action="policy_changed").exists())

    def test_the_side_face_check_is_offered_on_the_page_and_can_be_turned_off(self):
        self.admin_registers()
        page = self.client.get(reverse(PAGE)).content.decode()
        self.assertIn("Require Side Face Check For Punch", page)
        self.post(
            "face-detection-policy-save",
            start="on",
            authorization_method="assisted",
            max_failed_attempts=5,
        )  # a switch left out is a switch off
        self.assertFalse(
            FaceDetection.objects.get(company_id=self.company).require_side_face
        )
        self.post(
            "face-detection-policy-save",
            start="on",
            authorization_method="assisted",
            require_side_face="on",
            max_failed_attempts=5,
        )
        self.assertTrue(
            FaceDetection.objects.get(company_id=self.company).require_side_face
        )

    def test_admin_verification_cannot_be_forced_before_the_admin_has_registered(self):
        FaceDetection.objects.create(company_id=self.company, start=True)
        self.post(
            "face-detection-policy-save",
            start="on",
            verify_privileged="on",
            max_failed_attempts="5",
        )
        self.assertFalse(
            FaceDetection.objects.get(company_id=self.company).verify_privileged
        )

    def test_a_bad_attempt_limit_is_not_saved(self):
        self.post("face-detection-policy-save", start="on", max_failed_attempts="0")
        self.assertFalse(FaceDetection.objects.filter(company_id=self.company).exists())

    def test_employee_settings_are_saved_and_logged(self):
        FaceDetection.objects.create(company_id=self.company, start=True)
        self.post(
            "face-employee-set", self.alice.pk, face_mode="skip", web_checkin="block"
        )
        policy = EmployeeFacePolicy.objects.get(employee_id=self.alice)
        self.assertEqual((policy.face_mode, policy.web_checkin), ("skip", "block"))
        self.assertTrue(
            FaceEvent.objects.filter(
                employee_id=self.alice, action="employee_policy"
            ).exists()
        )

    def test_nonsense_choices_are_ignored(self):
        self.post("face-employee-set", self.alice.pk, face_mode="everything")
        self.assertEqual(
            EmployeeFacePolicy.objects.get(employee_id=self.alice).face_mode, "inherit"
        )

    def test_an_employee_of_another_company_cannot_be_changed(self):
        other = make_employee(
            company=make_company("Elsewhere"), email="far@test.horilla"
        )
        self.assertEqual(
            self.post("face-employee-set", other.pk, face_mode="skip").status_code, 404
        )

    def test_bypass_and_remove_actions(self):
        FaceDetection.objects.create(company_id=self.company, start=True)
        self.post("face-employee-action", self.alice.pk, action="bypass")
        self.assertTrue(
            services.bypass_active(type(self.alice).objects.get(pk=self.alice.pk))
        )
        self.post("face-employee-action", self.alice.pk, action="clear_bypass")
        self.assertFalse(
            services.bypass_active(type(self.alice).objects.get(pk=self.alice.pk))
        )

    def test_approving_a_request_from_the_page(self):
        FaceDetection.objects.create(
            company_id=self.company,
            start=True,
            require_authorization=True,
            authorization_method="request",
        )
        item = services.request_registration(self.alice)
        self.post("face-request-decide", item.pk, approve="1")
        item.refresh_from_db()
        self.assertEqual(item.status, FaceRegistrationRequest.APPROVED)
        self.assertEqual(item.decided_by, self.admin)

    def test_waiting_requests_link_to_the_registrations_page_not_listed_here(self):
        FaceDetection.objects.create(
            company_id=self.company,
            start=True,
            require_authorization=True,
            authorization_method="request",
        )
        services.request_registration(self.alice)
        page = self.client.get(reverse(PAGE))
        self.assertContains(page, '<a class="fd-stat fd-stat--warn fd-stat--link')
        self.assertContains(page, "open-outline")
        self.assertNotContains(page, "Waiting For A Decision")

    def test_waiting_count_is_not_a_link_when_approvals_are_off(self):
        FaceDetection.objects.create(company_id=self.company, start=True)
        page = self.client.get(reverse(PAGE))
        self.assertNotContains(page, '<a class="fd-stat fd-stat--warn fd-stat--link')

    def test_only_post_changes_anything(self):
        self.assertEqual(
            self.client.get(reverse("face-detection-policy-save")).status_code, 405
        )

    def test_treatment_rule_form_carries_the_face_setting(self):
        from attendance.punch_forms import PunchTreatmentForm

        self.assertIn("face_mode", PunchTreatmentForm.Meta.fields)


class PolicyAutoSaveTests(FaceSettingsBase):
    """The switches save as they change, and the page says what the server is missing."""

    def ajax(self, **data):
        return self.client.post(
            reverse("face-detection-policy-save"),
            data,
            headers={"X-Requested-With": "XMLHttpRequest"},
        )

    def test_an_ajax_save_answers_json_without_a_redirect(self):
        response = self.ajax(
            start="on", authorization_method="request", max_failed_attempts="5"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True})
        self.assertIn(
            "Face Detection Settings Saved.",
            [str(m) for m in get_messages(response.wsgi_request)],
        )
        self.assertTrue(FaceDetection.objects.get(company_id=self.company).start)

    def test_a_refused_change_answers_400_and_leaves_the_reason_as_a_message(self):
        response = self.ajax(
            start="on",
            verify_privileged="on",
            authorization_method="request",
            max_failed_attempts="5",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False})
        self.assertTrue(
            any(
                "Register Your Own Face First" in str(m)
                for m in get_messages(response.wsgi_request)
            )
        )
        self.assertFalse(
            FaceDetection.objects.filter(
                company_id=self.company, verify_privileged=True
            ).exists()
        )

    def test_a_warning_is_left_as_a_message(self):
        self.admin_registers()
        with mock.patch(
            "facedetection.services.unregistered_privileged", return_value=2
        ):
            response = self.ajax(
                start="on",
                verify_privileged="on",
                authorization_method="request",
                max_failed_attempts="5",
            )
        self.assertTrue(response.json()["ok"])
        self.assertTrue(
            any(
                "2 Admins Or Managers" in str(m)
                for m in get_messages(response.wsgi_request)
            )
        )

    def test_the_page_has_no_save_button_and_saves_on_change(self):
        page = self.client.get(reverse(PAGE)).content.decode()
        self.assertIn("X-Requested-With", page)
        self.assertIn(
            "reloadMessagesButton", page
        )  # messages come from Horilla's own toast, not a custom one
        self.assertIn(
            '<noscript><div class="fd-foot">', page
        )  # only a no-script fallback keeps a Save button

    def test_missing_requirements_show_a_warning_with_the_fix(self):
        with mock.patch(
            "facedetection.engine.requirements_report",
            return_value=[
                {
                    "name": "Face Detector Model",
                    "what": "File x",
                    "ok": False,
                    "fix": "python manage.py download_face_models",
                }
            ],
        ):
            page = self.client.get(reverse(PAGE))
        self.assertContains(page, "Face Detection Is Not Ready On This Server")
        self.assertContains(page, "python manage.py download_face_models")

    def test_nothing_missing_shows_no_warning(self):
        with mock.patch(
            "facedetection.engine.requirements_report",
            return_value=[{"name": "OpenCV", "what": "x", "ok": True, "fix": ""}],
        ):
            page = self.client.get(reverse(PAGE))
        self.assertNotContains(page, "Face Detection Is Not Ready On This Server")


class FaceRegistrationsPageTests(FaceSettingsBase):
    """The Face Registrations page managers and admins approve from."""

    def setUp(self):
        super().setUp()
        self.row = FaceDetection.objects.create(
            company_id=self.company,
            start=True,
            require_authorization=True,
            authorization_method="request",
        )
        self.item = FaceRegistrationRequest.objects.create(
            employee_id=self.alice, method="request"
        )

    def as_manager(self):
        self.client.force_login(self.manager.employee_user_id)
        session = self.client.session
        session["selected_company"] = str(self.company.id)
        session.save()

    def test_the_manager_sees_their_reports_request_and_approves_it(self):
        self.as_manager()
        page = self.client.get(reverse("face-registrations"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, self.alice.get_full_name())
        self.client.post(
            reverse("face-registration-decide", args=[self.item.pk]), {"approve": "1"}
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, FaceRegistrationRequest.APPROVED)
        self.assertEqual(self.item.decided_by, self.manager)

    def test_an_employee_without_reports_cannot_open_it(self):
        self.client.force_login(self.alice.employee_user_id)
        self.assertEqual(
            self.client.get(reverse("face-registrations")).status_code, 302
        )

    def test_web_approval_can_be_turned_off(self):
        self.row.approval_channel = "mobile"
        self.row.save()
        self.as_manager()
        self.client.post(
            reverse("face-registration-decide", args=[self.item.pk]), {"approve": "1"}
        )
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, FaceRegistrationRequest.REQUESTED)
        self.assertContains(
            self.client.get(reverse("face-registrations")), "Use The Mobile App"
        )

    def test_the_menu_entry_is_for_managers_and_admins(self):
        from attendance.sidebar import face_registrations_accessibility

        class Req:
            pass

        for person, expected in (
            (self.manager, True),
            (self.admin, True),
            (self.alice, False),
        ):
            request = Req()
            request.user = person.employee_user_id
            self.assertEqual(
                face_registrations_accessibility(request, None, None), expected, person
            )

    def test_the_policy_page_carries_the_approval_channel(self):
        self.admin_registers()
        self.post(
            "face-detection-policy-save",
            start="on",
            require_authorization="on",
            authorization_method="request",
            approval_channel="web",
            max_failed_attempts="5",
        )
        self.assertEqual(
            FaceDetection.objects.get(company_id=self.company).approval_channel, "web"
        )


class HeldScanWebTests(FaceSettingsBase):
    """A scan taken on the employee's phone can be verified from the web as well."""

    def setUp(self):
        super().setUp()
        FaceDetection.objects.create(
            company_id=self.company, start=True, require_authorization=True
        )
        from facedetection.models import FaceChallenge
        from facedetection.tests.fakes import photo

        self.held = services.register(
            self.alice,
            photo("alice"),
            photo("alice", yaw=0.4),
            services.issue_challenge(self.alice, FaceChallenge.REGISTER).token,
            hold=True,
        )

    def test_the_admin_sees_the_scan_and_verifies_it(self):
        page = self.client.get(reverse("face-registrations"))
        self.assertContains(page, "Verification On Phone")
        self.assertContains(page, self.alice.get_full_name())
        self.client.post(
            reverse("face-scan-decide", args=[self.held.pk]), {"approve": "1"}
        )
        self.assertEqual(services.registration_status(self.alice), services.REGISTERED)
        self.assertEqual(
            self.alice.face_detection.__class__.objects.get(
                employee_id=self.alice
            ).authorized_by,
            self.admin,
        )

    def test_rejecting_throws_the_scan_away(self):
        self.client.post(
            reverse("face-scan-decide", args=[self.held.pk]), {"approve": "0"}
        )
        self.assertFalse(
            FaceRegistrationRequest.objects.filter(pk=self.held.pk).exists()
        )
        self.assertEqual(
            services.registration_status(self.alice), services.NOT_REGISTERED
        )

    def test_mobile_only_approval_keeps_the_scan_for_the_phone(self):
        FaceDetection.objects.filter(company_id=self.company).update(
            approval_channel="mobile"
        )
        self.client.post(
            reverse("face-scan-decide", args=[self.held.pk]), {"approve": "1"}
        )
        self.assertEqual(services.registration_status(self.alice), services.REQUESTED)

    def test_a_colleague_cannot_verify_it(self):
        peer = make_employee(
            company=self.company, email="fspeer@test.horilla", user=make_user("fs_peer")
        )
        with self.assertRaises(services.FaceError):
            services.decide_scan(peer, self.held, True)


class FaceRegistrationsFilterTests(FaceSettingsBase):
    """Searching and filtering the page, and when the page exists at all."""

    def setUp(self):
        super().setUp()
        self.row = FaceDetection.objects.create(
            company_id=self.company,
            start=True,
            require_authorization=True,
            authorization_method="request",
        )
        self.item = FaceRegistrationRequest.objects.create(
            employee_id=self.alice, method="request"
        )
        self.bob = make_employee(
            company=self.company,
            email="fsbob@test.horilla",
            user=make_user("fs_bob"),
            first_name="Zebulon",
        )
        EmployeeWorkInformation.objects.filter(employee_id=self.bob).update(
            reporting_manager_id=self.manager
        )
        self.bob.refresh_from_db()
        self.other = FaceRegistrationRequest.objects.create(
            employee_id=self.bob, method="request"
        )

    def waiting(self, page):
        return sorted(r.pk for r in page.context["pending"] + page.context["scans"])

    def test_search_narrows_the_waiting_list_to_one_employee(self):
        page = self.client.get(reverse("face-registrations"), {"q": "zebul"})
        self.assertEqual(self.waiting(page), [self.other.pk])
        self.assertContains(page, "Clear")

    def test_type_filter_hides_the_other_kind(self):
        page = self.client.get(reverse("face-registrations"), {"type": "scan"})
        self.assertEqual(self.waiting(page), [])

    def test_decision_filter_limits_the_decided_tab(self):
        self.post("face-registration-decide", self.item.pk, approve="1")
        self.post("face-registration-decide", self.other.pk, approve="0")
        page = self.client.get(
            reverse("face-registrations"), {"decision": "rejected", "tab": "decided"}
        )
        self.assertEqual([r.pk for r in page.context["decided"]], [self.other.pk])

    def test_the_page_is_closed_when_face_detection_is_off(self):
        self.row.start = False
        self.row.save()
        self.assertEqual(
            self.client.get(reverse("face-registrations")).status_code, 302
        )

    def test_the_page_is_closed_when_registration_needs_no_approval(self):
        self.row.require_authorization = False
        self.row.save()
        self.assertEqual(
            self.client.get(reverse("face-registrations")).status_code, 302
        )

    def test_manager_assisted_keeps_the_page_open(self):
        self.row.authorization_method = "assisted"
        self.row.save()
        self.assertEqual(
            self.client.get(reverse("face-registrations")).status_code, 200
        )


class FaceRegistrationsBulkTests(FaceRegistrationsFilterTests):
    """Approving or rejecting several registrations at once."""

    def test_the_page_offers_the_bulk_controls(self):
        page = self.client.get(reverse("face-registrations"))
        self.assertContains(page, reverse("face-registrations-bulk"))
        self.assertContains(page, "Reject")

    def test_bulk_approval_decides_every_selected_request(self):
        self.client.post(
            reverse("face-registrations-bulk"),
            {"ids": [self.item.pk, self.other.pk], "approve": "1"},
        )
        for request in (self.item, self.other):
            request.refresh_from_db()
            self.assertEqual(request.status, FaceRegistrationRequest.APPROVED)

    def test_bulk_reject_only_touches_the_selected(self):
        self.client.post(
            reverse("face-registrations-bulk"), {"ids": [self.other.pk], "approve": "0"}
        )
        self.item.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(self.item.status, FaceRegistrationRequest.REQUESTED)
        self.assertEqual(self.other.status, FaceRegistrationRequest.REJECTED)

    def test_an_employee_cannot_bulk_decide(self):
        self.client.force_login(self.alice.employee_user_id)
        response = self.client.post(
            reverse("face-registrations-bulk"), {"ids": [self.item.pk], "approve": "1"}
        )
        self.assertEqual(response.status_code, 404)

    def test_a_manager_cannot_decide_someone_elses_request_in_bulk(self):
        stranger = make_employee(
            company=self.company,
            email="fsstr@test.horilla",
            user=make_user("fs_stranger"),
        )
        theirs = FaceRegistrationRequest.objects.create(
            employee_id=stranger, method="request"
        )
        self.client.force_login(self.manager.employee_user_id)
        session = self.client.session
        session["selected_company"] = str(self.company.id)
        session.save()
        self.client.post(
            reverse("face-registrations-bulk"),
            {"ids": [theirs.pk, self.item.pk], "approve": "1"},
        )
        theirs.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(theirs.status, FaceRegistrationRequest.REQUESTED)
        self.assertEqual(self.item.status, FaceRegistrationRequest.APPROVED)


class SubmittedFacePhotoTests(FaceSettingsBase):
    def setUp(self):
        super().setUp()
        FaceDetection.objects.create(
            company_id=self.company,
            start=True,
            require_authorization=True,
            authorization_method="request",
        )
        from facedetection.models import FaceChallenge
        from facedetection.tests.fakes import photo

        self.item = services.register(
            self.alice,
            photo("alice"),
            photo("alice", yaw=0.4),
            services.issue_challenge(self.alice, FaceChallenge.REGISTER).token,
            hold=True,
        )

    def test_the_page_shows_the_submitted_face_and_the_manager_can_open_it(self):
        page = self.client.get(reverse("face-registrations"))
        self.assertContains(page, reverse("face-request-photo", args=[self.item.pk]))
        photo_response = self.client.get(
            reverse("face-request-photo", args=[self.item.pk])
        )
        self.assertEqual(photo_response.status_code, 200)
        self.assertEqual(photo_response["Cache-Control"], "private, no-store")

    def test_an_employee_cannot_open_someone_elses_photo(self):
        self.client.force_login(self.alice.employee_user_id)
        self.assertEqual(
            self.client.get(
                reverse("face-request-photo", args=[self.item.pk])
            ).status_code,
            404,
        )

    def test_approving_from_the_page_registers_the_face(self):
        self.client.post(
            reverse("face-registration-decide", args=[self.item.pk]), {"approve": "1"}
        )
        self.assertEqual(services.registration_status(self.alice), services.REGISTERED)


class RemoveFaceTests(FaceSettingsBase):
    """Removing a face from the employee table, and the decisions list that records how faces were registered."""

    def setUp(self):
        super().setUp()
        FaceDetection.objects.create(
            company_id=self.company,
            start=True,
            require_authorization=True,
            authorization_method="request",
        )

    def register_admin(self):
        from facedetection.models import FaceChallenge
        from facedetection.tests.fakes import photo

        token = services.issue_challenge(self.admin, FaceChallenge.REGISTER).token
        return services.register(
            self.admin, photo("admin"), photo("admin", yaw=0.4), token
        )

    def test_removing_a_registered_face_clears_it_and_the_status(self):
        self.register_admin()
        self.assertEqual(services.registration_status(self.admin), services.REGISTERED)
        self.post("face-employee-action", self.admin.pk, action="revoke")
        from facedetection.models import EmployeeFaceDetection

        self.assertFalse(
            EmployeeFaceDetection.objects.filter(employee_id=self.admin).exists()
        )
        self.assertEqual(
            services.registration_status(self.admin), services.NOT_REGISTERED
        )

    def test_the_removed_face_no_longer_shows_as_registered_on_the_page(self):
        self.register_admin()
        self.post("face-employee-action", self.admin.pk, action="revoke")
        page = self.client.get(reverse(PAGE))
        row = [r for r in page.context["rows"] if r["employee"].pk == self.admin.pk][0]
        self.assertEqual(row["status"], services.NOT_REGISTERED)

    def test_an_admin_who_registered_their_own_face_appears_in_the_decisions(self):
        self.register_admin()
        decided = list(services.decided_requests_for(self.admin))
        self.assertEqual([item.employee_id for item in decided], [self.admin])
        page = self.client.get(reverse("face-registrations"))
        self.assertEqual(
            [item.employee_id for item in page.context["decided"]], [self.admin]
        )

    def test_a_manager_assisted_registration_appears_in_the_decisions(self):
        from facedetection.models import FaceChallenge
        from facedetection.tests.fakes import photo

        FaceDetection.objects.update(
            authorization_method="assisted", authorize_with_password=True
        )
        grant = services.issue_grant(self.admin, self.alice)
        token = services.issue_challenge(self.alice, FaceChallenge.REGISTER).token
        services.register(
            self.alice,
            photo("alice"),
            photo("alice", yaw=0.4),
            token,
            grant_token=grant,
        )
        self.assertIn(
            self.alice,
            [item.employee_id for item in services.decided_requests_for(self.admin)],
        )

    def test_a_face_can_still_be_removed_while_a_new_request_is_waiting(self):
        self.register_admin()
        services.request_registration(self.admin)
        self.assertEqual(services.registration_status(self.admin), services.REQUESTED)
        page = self.client.get(reverse(PAGE))
        self.assertContains(page, 'value="revoke"')
        self.assertContains(page, 'value="flag"')
