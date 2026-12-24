"""An onboarding link serves one candidate and the one account created through it."""

import importlib
import re
from datetime import timedelta

from django.apps import apps
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.testkit import make_employee, make_user
from horilla.testkit.factories import (
    make_candidate,
    make_job_position,
    make_recruitment,
)
from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla_auth.models import HorillaUser
from horilla_documents.models import Document
from notifications.models import Notification
from onboarding.models import OnboardingPortal
from recruitment.models import Candidate, CandidateDocument

NEW_PASSWORD = "Zx9-qwerty!"
ADDRESS = "new.hire@cand.test"
CLOSED = "This link can no longer be used"
PIXEL = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00"
    b"\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)


class PortalCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        position = make_job_position(title="Welder")
        cls.recruitment = make_recruitment(
            company=cls.company_a, title="Opening", job_position=position
        )
        # An ordinary employee who manages this recruitment only.
        cls.recruitment.recruitment_managers.add(cls.manager)
        cls.candidate = make_candidate(
            recruitment=cls.recruitment, email=ADDRESS, name="Nia", hired=True
        )
        Candidate.objects.filter(pk=cls.candidate.pk).update(job_position_id=position)
        cls.candidate.refresh_from_db()

    def setUp(self):
        cache.clear()

    def send_link(self, persona="manager_of_one", candidate=None, **data):
        """Send the portal mail; the token in it, or None when no mail went out."""
        mail.outbox.clear()
        self.sender = self.client_as(persona)
        self.sender.post(
            reverse("email-send") + ("?no_portal=True" if data else ""),
            {"ids": [(candidate or self.candidate).pk]},
            **self.HTMX,
        )
        found = (
            re.search(r"user-creation/([0-9a-f]+)", mail.outbox[0].body)
            if mail.outbox
            else None
        )
        return found and found.group(1)

    def visitor(self):
        return Client(raise_request_exception=False)

    def set_password(self, client, token):
        return client.post(
            reverse("user-creation", args=[token]),
            {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD},
        )

    def fill_employee(self, client, token, **values):
        return client.post(
            reverse("employee-creation", args=[token]),
            {
                "employee_first_name": "Nia",
                "employee_last_name": "Hale",
                "phone": "5551234567",
                "gender": "female",
                "experience": 0,
                "children": 0,
                **values,
            },
        )

    def fill_bank(self, client, token, number="ACC-1"):
        return client.post(
            reverse("employee-bank-details", args=[token]),
            {
                "bank_name": "First Bank",
                "account_number": number,
                "branch": "Main",
                "address": "1 Bank St",
                "any_other_code1": "IFSC1",
            },
        )

    def pages(self, token):
        return [
            reverse(name, args=[token])
            for name in (
                "user-creation",
                "profile-view",
                "employee-creation",
                "employee-bank-details",
            )
        ]

    def signed_in_as(self, client):
        return client.session.get("_auth_user_id")

    def readdress(self, address):
        Candidate.objects.filter(pk=self.candidate.pk).update(email=address)
        self.candidate.refresh_from_db()

    def assertClosed(self, token, client=None):
        """Every step shows the neutral page and nobody is signed in."""
        client = client or self.visitor()
        for url in self.pages(token):
            for response in (client.get(url), client.post(url, {})):
                self.assertContains(response, CLOSED, status_code=response.status_code)
        self.assertIsNone(self.signed_in_as(client))


class NormalFlowTests(PortalCase):
    def test_a_candidate_completes_every_step(self):
        CandidateDocument.objects.create(
            title="Passport",
            candidate_id=self.candidate,
            document=SimpleUploadedFile("passport.txt", b"p"),
        )
        token = self.send_link()
        self.assertEqual(mail.outbox[0].to, [ADDRESS])
        client = self.visitor()
        self.assertContains(
            client.get(reverse("user-creation", args=[token])), "password1"
        )
        self.assertRedirects(
            self.set_password(client, token), reverse("profile-view", args=[token])
        )
        self.assertIsNone(self.signed_in_as(client))
        response = client.post(
            reverse("profile-view", args=[token]),
            {"profile": SimpleUploadedFile("me.gif", PIXEL, content_type="image/gif")},
        )
        self.assertContains(response, "Nia")
        portal = OnboardingPortal.objects.get(candidate_id=self.candidate)
        self.assertEqual(portal.count, 2)
        self.assertTrue(portal.profile)
        self.assertContains(
            client.get(reverse("employee-creation", args=[token])),
            "employee_first_name",
        )
        self.assertRedirects(
            self.fill_employee(client, token),
            reverse("employee-bank-details", args=[token]),
        )
        employee = Employee.objects.get(email=ADDRESS)
        account = employee.employee_user_id
        self.assertEqual(self.signed_in_as(client), str(account.pk))
        self.assertEqual((account.username, account.email), (ADDRESS, ADDRESS))
        self.assertTrue(account.check_password(NEW_PASSWORD))
        self.assertFalse(account.is_superuser or account.is_staff)
        self.assertTrue(employee.is_from_onboarding)
        info = employee.employee_work_info
        self.assertEqual(info.company_id, self.company_a)
        self.assertEqual(info.job_position_id, self.candidate.job_position_id)
        self.assertEqual(Document.objects.get(employee_id=employee).title, "Passport")
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.converted_employee_id, employee)
        self.assertRedirects(self.fill_bank(client, token), reverse("welcome-aboard"))
        self.assertEqual(
            EmployeeBankDetails.objects.get(employee_id=employee).account_number,
            "ACC-1",
        )
        self.assertEqual(client.get(reverse("welcome-aboard")).status_code, 200)
        portal.refresh_from_db()
        self.assertEqual((portal.count, portal.used), (4, True))
        # The new person can sign in with the password from the first step.
        later = self.visitor()
        later.post(reverse("login"), {"username": ADDRESS, "password": NEW_PASSWORD})
        self.assertEqual(self.signed_in_as(later), str(account.pk))

    def test_the_photo_is_optional_and_steps_may_be_opened_again(self):
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.set_password(client, token)
        self.fill_employee(client, token)
        for url in self.pages(token)[:3]:
            self.assertRedirects(
                client.get(url), reverse("employee-bank-details", args=[token])
            )
        # A photo sent late does not start the steps over.
        client.post(
            reverse("profile-view", args=[token]),
            {"profile": SimpleUploadedFile("me.gif", PIXEL, content_type="image/gif")},
        )
        self.fill_bank(client, token)
        self.assertTrue(EmployeeBankDetails.objects.filter(account_number="ACC-1"))

    def test_the_bank_step_can_be_finished_in_another_browser(self):
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.fill_bank(self.visitor(), token)
        self.assertEqual(
            EmployeeBankDetails.objects.get(account_number="ACC-1").employee_id.email,
            ADDRESS,
        )

    def test_without_the_password_step_the_visitor_is_sent_back_to_it(self):
        token = self.send_link()
        client = self.visitor()
        self.assertRedirects(
            self.fill_employee(client, token), reverse("user-creation", args=[token])
        )
        self.assertFalse(Employee.objects.filter(email=ADDRESS).exists())

    def test_the_password_of_one_visitor_is_not_used_for_another_link(self):
        other = make_candidate(
            recruitment=self.recruitment, email="second@cand.test", name="Second"
        )
        first, second = self.send_link(), self.send_link(candidate=other)
        client = self.visitor()
        self.set_password(client, first)
        self.assertRedirects(
            self.fill_employee(client, second), reverse("user-creation", args=[second])
        )
        self.assertFalse(HorillaUser.objects.filter(username="second@cand.test"))

    def test_no_state_is_kept_in_the_module(self):
        import onboarding.views as views

        self.assertFalse(hasattr(views, "portal_user"))

    def test_a_used_link_is_over(self):
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.fill_bank(client, token)
        other = self.visitor()
        for url in self.pages(token):
            other.get(url)
            other.post(url, {})
        self.set_password(other, token)
        self.fill_employee(other, token)
        self.fill_bank(other, token, "ACC-2")
        self.assertIsNone(self.signed_in_as(other))
        self.assertFalse(EmployeeBankDetails.objects.filter(account_number="ACC-2"))
        account = HorillaUser.objects.get(username=ADDRESS)
        self.assertEqual(HorillaUser.objects.filter(username=ADDRESS).count(), 1)
        self.assertTrue(account.check_password(NEW_PASSWORD))

    def test_an_expired_link_is_over_and_a_new_one_works(self):
        old = self.send_link()
        OnboardingPortal.objects.update(created_at=timezone.now() - timedelta(days=60))
        self.fill_employee(self.visitor(), old)
        self.assertFalse(Employee.objects.filter(email=ADDRESS).exists())
        token = self.send_link("hr_manager")
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.assertTrue(Employee.objects.filter(email=ADDRESS).exists())


class ExistingAccountTests(PortalCase):
    """The link never signs in, or changes, an account it did not create."""

    def walk(self, token, first_step=True):
        client = self.visitor()
        if first_step:
            self.set_password(client, token)
        self.fill_employee(client, token)
        self.fill_bank(client, token, "ACC-9")
        return client

    def assertUntouched(self, client, account, password):
        self.assertIsNone(self.signed_in_as(client))
        account.refresh_from_db()
        self.assertEqual(account.password, password)
        self.assertFalse(
            EmployeeBankDetails.objects.filter(account_number="ACC-9").exists()
        )

    def test_the_address_is_changed_to_that_of_an_account_after_sending(self):
        """With and without an employee record, with and without the first step."""
        lone = make_user("root@corp.test", email="root@corp.test", is_superuser=True)
        renamed = make_user("boss@corp.test", email="boss@corp.test", is_superuser=True)
        make_employee(
            company=self.company_a,
            email="new.boss@corp.test",
            first_name="Boss",
            user=renamed,
        )
        for account in (lone, renamed):
            for first_step in (True, False):
                with self.subTest(account=account.username, first_step=first_step):
                    self.readdress(ADDRESS)
                    before = Employee.objects.count()
                    token = self.send_link()
                    self.readdress(account.username)
                    password = account.password
                    client = self.walk(token, first_step)
                    self.assertUntouched(client, account, password)
                    self.assertEqual(Employee.objects.count(), before)

    def test_the_address_is_changed_between_two_steps(self):
        account = make_user("root@corp.test", email="root@corp.test", is_superuser=True)
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.readdress("root@corp.test")
        password = account.password
        self.fill_employee(client, token)
        self.assertUntouched(client, account, password)

    def test_an_account_made_after_the_link_was_sent_is_not_taken(self):
        for username, email in (
            (ADDRESS, ADDRESS),
            (ADDRESS.upper(), ""),
            ("somebody", ADDRESS.title()),
        ):
            with self.subTest(username=username, email=email):
                HorillaUser.objects.filter(username__in=[ADDRESS, "somebody"]).delete()
                token = self.send_link()
                account = make_user(username, password=PASSWORD, email=email)
                client = self.walk(token)
                self.assertUntouched(client, account, account.password)
                self.assertFalse(Employee.objects.filter(email=ADDRESS).exists())
                account.delete()

    def test_an_employee_found_by_address_gets_no_bank_details(self):
        """A portal at the bank step without an account of its own stops."""
        token = self.send_link()
        account = make_user(ADDRESS, email=ADDRESS)
        victim = make_employee(
            company=self.company_a, email=ADDRESS, first_name="Vic", user=account
        )
        EmployeeBankDetails.objects.create(
            employee_id=victim, bank_name="B", account_number="SECRET-7788"
        )
        OnboardingPortal.objects.update(count=3)
        Candidate.objects.filter(pk=self.candidate.pk).update(
            converted_employee_id=self.colleague
        )
        client = self.visitor()
        page = client.get(reverse("employee-bank-details", args=[token]))
        self.assertNotLeaked(page, "7788")
        self.fill_bank(client, token, "ACC-9")
        self.assertFalse(
            EmployeeBankDetails.objects.filter(account_number="ACC-9").exists()
        )

    def test_the_bank_step_uses_the_portals_own_employee(self):
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        Candidate.objects.filter(pk=self.candidate.pk).update(
            converted_employee_id=self.colleague
        )
        self.fill_bank(client, token)
        self.assertEqual(
            EmployeeBankDetails.objects.get(account_number="ACC-1").employee_id.email,
            ADDRESS,
        )

    def test_the_visitor_sees_a_neutral_page_and_hr_is_told_once(self):
        make_user("root@corp.test", email="root@corp.test", is_superuser=True)
        token = self.send_link()
        self.readdress("root@corp.test")
        Notification.objects.all().delete()
        client = self.visitor()
        page = client.get(reverse("user-creation", args=[token]))
        self.assertContains(page, CLOSED, status_code=page.status_code)
        self.assertNotLeaked(page, "root@corp.test", "account", "Opening")
        self.assertClosed(token)
        told = Notification.objects.filter(recipient=self.manager_user)
        self.assertEqual(told.count(), 1)
        self.assertIn("Nia", told.get().get_translated_verb())
        self.assertIn("Send the portal link again", told.get().get_translated_verb())

    def test_hr_is_told_what_to_do_instead_of_sending(self):
        """Internal candidate, former employee, and a login without an employee."""
        account = make_user(ADDRESS, email=ADDRESS)
        make_employee(
            company=self.company_a, email=ADDRESS, first_name="Ina", user=account
        )
        self.assertIsNone(self.send_link())
        self.assertContains(self.answer_page(), "current employee")
        Employee.objects.filter(email=ADDRESS).update(is_active=False)
        self.assertIsNone(self.send_link("hr_manager"))
        self.assertContains(self.answer_page(), "former employee")
        self.assertFalse(OnboardingPortal.objects.exists())
        # An account without an employee record, or one of another company.
        Employee.objects.entire().filter(email=ADDRESS).update(
            email="gone@test.horilla", employee_user_id=self.new_login()
        )
        self.assertIsNone(self.send_link())
        self.assertContains(self.answer_page(), "already uses")

    def new_login(self):
        return make_user("gone@test.horilla", email="gone@test.horilla")

    def answer_page(self):
        """The page that shows the messages queued by the last request."""
        return self.sender.get("/", follow=True)

    def test_onboarding_without_a_link_still_starts_for_an_internal_candidate(self):
        make_user(ADDRESS, email=ADDRESS)
        self.send_link(no_portal=True)
        self.candidate.refresh_from_db()
        self.assertTrue(self.candidate.start_onboard)
        self.assertEqual(len(mail.outbox), 0)


class ChangedAddressTests(PortalCase):
    def test_a_changed_address_ends_the_link_and_a_new_one_works(self):
        old = self.send_link()
        self.readdress("corrected@cand.test")
        self.assertClosed(old)
        token = self.send_link()
        self.assertEqual(mail.outbox[0].to, ["corrected@cand.test"])
        self.assertClosed_or_missing(old)
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.assertTrue(
            Employee.objects.filter(
                email="corrected@cand.test",
                employee_user_id__username="corrected@cand.test",
            ).exists()
        )

    def assertClosed_or_missing(self, token):
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.assertIsNone(self.signed_in_as(client))

    def test_a_different_spelling_of_the_same_address_keeps_the_link(self):
        token = self.send_link()
        self.readdress(ADDRESS.upper())
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.assertIsNotNone(self.signed_in_as(client))

    def test_a_change_after_the_account_was_made_ends_the_link(self):
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.readdress("another@cand.test")
        self.fill_bank(client, token, "ACC-9")
        self.assertFalse(EmployeeBankDetails.objects.filter(account_number="ACC-9"))
        self.assertIn(
            "bank",
            str(Notification.objects.filter(recipient=self.manager_user).latest("pk")),
        )

    def test_an_archived_account_ends_the_link(self):
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        HorillaUser.objects.filter(username=ADDRESS).update(is_active=False)
        self.fill_bank(self.visitor(), token, "ACC-9")
        self.assertFalse(EmployeeBankDetails.objects.filter(account_number="ACC-9"))


class PortalApiTests(PortalCase):
    def api(self, method, path, data):
        from rest_framework.test import APIClient

        client = APIClient(raise_request_exception=False)
        client.force_authenticate(user=self.users["hr_manager"])
        return getattr(client, method)(path, data, format="json")

    def url(self, prefix, pk=None):
        base = f"/{prefix}/onboarding/onboarding-portal/"
        return f"{base}{pk}/" if pk else base

    def test_a_portal_made_through_the_api_is_bound_to_the_candidate(self):
        response = self.api(
            "post",
            self.url("api/v1"),
            {"candidate_id_write": self.candidate.pk, "token": "abc123"},
        )
        self.assertEqual(response.status_code, 201, response.content)
        portal = OnboardingPortal.objects.get(candidate_id=self.candidate)
        self.assertEqual(portal.issued_email, ADDRESS)
        client = self.visitor()
        self.set_password(client, "abc123")
        self.fill_employee(client, "abc123")
        self.assertIsNotNone(self.signed_in_as(client))

    def test_the_binding_cannot_be_written_through_the_api(self):
        self.send_link()
        portal = OnboardingPortal.objects.get()
        for prefix in ("api", "api/v1"):
            self.api(
                "put",
                self.url(prefix, portal.pk),
                {
                    "account_id": self.super_user.pk,
                    "account_id_id": self.super_user.pk,
                    "issued_email": "superuser@test.horilla",
                    "count": 3,
                },
            )
            portal.refresh_from_db()
            self.assertIsNone(portal.account_id)
            self.assertEqual(portal.issued_email, ADDRESS)

    def test_a_new_token_does_not_inherit_the_account(self):
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        portal = OnboardingPortal.objects.get()
        self.assertIsNotNone(portal.account_id)
        response = self.api(
            "put", self.url("api/v1", portal.pk), {"token": "chosen1", "count": 3}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.fill_bank(self.visitor(), "chosen1", "ACC-9")
        self.assertFalse(EmployeeBankDetails.objects.filter(account_number="ACC-9"))


class OpenPortalUpgradeTests(PortalCase):
    """Links that are open while the new version is installed."""

    def upgrade(self):
        OnboardingPortal.objects.update(issued_email="", account_id=None)
        module = importlib.import_module(
            "onboarding.migrations.0005_bind_open_onboarding_portals"
        )
        module.bind_open_portals(apps, None)

    def test_a_link_that_was_just_sent_keeps_working(self):
        token = self.send_link()
        self.upgrade()
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.fill_bank(client, token)
        self.assertTrue(EmployeeBankDetails.objects.filter(account_number="ACC-1"))

    def test_a_link_at_the_bank_step_keeps_its_own_account(self):
        token = self.send_link()
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.upgrade()
        self.assertEqual(OnboardingPortal.objects.get().account_id.username, ADDRESS)
        self.fill_bank(client, token)
        self.assertTrue(EmployeeBankDetails.objects.filter(account_number="ACC-1"))

    def test_an_account_the_portal_did_not_make_is_not_linked(self):
        token = self.send_link()
        OnboardingPortal.objects.update(count=3)
        Candidate.objects.filter(pk=self.candidate.pk).update(
            converted_employee_id=self.colleague
        )
        self.upgrade()
        self.assertIsNone(OnboardingPortal.objects.get().account_id)
        self.fill_bank(self.visitor(), token, "ACC-9")
        self.assertFalse(EmployeeBankDetails.objects.filter(account_number="ACC-9"))

    def test_an_address_changed_since_the_link_was_sent_needs_a_new_link(self):
        token = self.send_link()
        self.candidate.refresh_from_db()
        self.candidate.email = "root@corp.test"
        self.candidate.save()
        self.upgrade()
        self.assertEqual(OnboardingPortal.objects.get().issued_email, "")
        self.assertClosed(token)
        self.assertTrue(Notification.objects.filter(recipient=self.manager_user))

    def test_an_address_changed_before_the_link_was_sent_is_no_obstacle(self):
        self.candidate.email = "corrected@cand.test"
        self.candidate.save()
        token = self.send_link()
        self.upgrade()
        self.assertEqual(
            OnboardingPortal.objects.get().issued_email, "corrected@cand.test"
        )
        client = self.visitor()
        self.set_password(client, token)
        self.fill_employee(client, token)
        self.assertIsNotNone(self.signed_in_as(client))

    def test_finished_links_are_left_alone(self):
        self.send_link()
        OnboardingPortal.objects.update(used=True, count=4)
        self.upgrade()
        self.assertEqual(OnboardingPortal.objects.get().issued_email, "")


class AllocationTests(PortalCase):
    """Opening the allocation of a candidate makes a new employee, never takes one."""

    def allocate(self):
        return self.client_as("manager_of_one").get(
            reverse("allocation-view", args=[self.candidate.pk]),
            {"model": "recruitment.models.Candidate"},
            **self.HTMX,
        )

    def test_an_employee_with_the_same_details_is_not_taken(self):
        victim = make_user(ADDRESS, email=ADDRESS, is_superuser=True)
        employee = make_employee(
            company=self.company_a, email=ADDRESS, first_name="Nia", user=victim
        )
        same = {
            "phone": "5550001",
            "address": "1 Road",
            "country": "X",
            "city": "Y",
            "zip": "1",
            "dob": "1990-01-01",
            "gender": "female",
        }
        Employee.objects.filter(pk=employee.pk).update(state="X", **same)
        same["mobile"] = same.pop("phone")
        Candidate.objects.filter(pk=self.candidate.pk).update(state="X", **same)
        self.allocate()
        self.candidate.refresh_from_db()
        victim.refresh_from_db()
        self.assertTrue(victim.is_active)
        self.assertIsNone(self.candidate.converted_employee_id)

    def test_control_a_new_employee_is_made_and_the_open_link_ends(self):
        token = self.send_link()
        self.assertEqual(self.allocate().status_code, 200)
        self.candidate.refresh_from_db()
        employee = self.candidate.converted_employee_id
        self.assertEqual(employee.email, ADDRESS)
        self.assertFalse(employee.employee_user_id.is_active)
        self.assertClosed(token)
