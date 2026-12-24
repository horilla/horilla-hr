"""First-run setup: who can open it, and that it never replaces an account."""

from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from base.models import Company
from employee.models import Employee
from horilla.testkit import make_company, make_employee
from horilla_auth.models import HorillaUser

HX = {"hx-request": "true"}
SETUP_PASSWORD = "unit-test-only-setup-pass"
OWN_PASSWORD = "Own-Pass-7310-z!"
SIGNUP = {
    "firstname": "New",
    "lastname": "Admin",
    "email": "new@test.horilla",
    "phone": "9999999999",
    "badge_id": "N001",
    "username": "root",
    "password": "Str0ng-Pass-9182-q!",
    "confirm_password": "Str0ng-Pass-9182-q!",
}


@override_settings(DB_INIT_PASSWORD=SETUP_PASSWORD, IS_PRODUCTION=True)
class SetupCase(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def verify(self, password=SETUP_PASSWORD, client=None, **extra):
        client = client or self.client
        client.post(reverse("initialize-database"), {"password": password}, **extra)
        return bool(client.session.get("db_init_verified"))

    def signup(self, **over):
        return self.client.post(
            reverse("initialize-database-user"), {**SIGNUP, **over}, headers=HX
        )


class FreshInstallation(SetupCase):
    def test_setup_works_from_start_to_company(self):
        self.assertContains(
            self.client.get(reverse("login")), reverse("initialize-database")
        )
        self.assertTrue(self.verify())
        response = self.signup()
        self.assertContains(response, reverse("initialize-database-company"))
        user = HorillaUser.objects.get(username="root")
        self.assertTrue(user.is_superuser and user.employee_get)

    def test_an_existing_account_is_never_replaced(self):
        # Accounts can exist before the first superuser, for example after an import.
        before = HorillaUser.objects.create_user("root", password=OWN_PASSWORD)
        self.assertTrue(self.verify())
        self.assertContains(self.signup(), "That username is taken.")
        after = HorillaUser.objects.get(username="root")
        self.assertEqual((after.pk, after.password), (before.pk, before.password))
        self.assertFalse(after.is_superuser)

    def test_a_known_or_missing_setup_password_opens_nothing(self):
        for value in ("", None, "change-me-db-init-password", "short"):
            with self.subTest(value=value), override_settings(
                DB_INIT_PASSWORD=value, IS_LOCAL_DEBUG=False
            ):
                cache.clear()
                self.assertFalse(self.verify(value or "", client=Client()))


DOCUMENTED = "dev-init-password-change-in-production"
NETWORK = "198.51.100.7"


@override_settings(
    DB_INIT_PASSWORD=DOCUMENTED,
    IS_PRODUCTION=False,
    IS_LOCAL_DEBUG=True,
    HORILLA_DEV_COMPOSE=False,
    HORILLA_TRUSTED_PROXIES=[],
    ALLOWED_HOSTS=["localhost"],
)
class DocumentedPassword(SetupCase):
    """The development setup password is public: it works on the same computer only."""

    def opens(self, peer, **extra):
        cache.clear()
        return self.verify(
            DOCUMENTED, Client(), REMOTE_ADDR=peer, HTTP_HOST="localhost", **extra
        )

    def test_accepted_from_the_same_computer(self):
        for peer in ("127.0.0.1", "127.0.0.9", "::1", "::ffff:127.0.0.1"):
            with self.subTest(peer=peer):
                self.assertTrue(self.opens(peer))

    def test_refused_from_the_network_whatever_the_headers_say(self):
        for peer in (NETWORK, "192.168.1.20", "172.18.0.1", "0.0.0.0", "", "unknown"):
            with self.subTest(peer=peer):
                self.assertFalse(self.opens(peer))
        with override_settings(HORILLA_TRUSTED_PROXIES=[NETWORK]):
            self.assertFalse(self.opens(NETWORK, HTTP_X_FORWARDED_FOR="127.0.0.1"))

    def test_refused_through_a_reverse_proxy(self):
        # The peer is then the proxy, and the browser can be anywhere.
        for peer, compose in (("127.0.0.1", False), ("172.18.0.5", True)):
            with self.subTest(peer=peer), override_settings(
                HORILLA_TRUSTED_PROXIES=[peer], HORILLA_DEV_COMPOSE=compose
            ):
                self.assertFalse(self.opens(peer, HTTP_X_FORWARDED_FOR=NETWORK))

    def test_refused_when_a_header_shows_an_unknown_proxy(self):
        # A proxy or tunnel on the same computer that nobody configured.
        for header in (
            "HTTP_X_FORWARDED_FOR",
            "HTTP_X_FORWARDED_HOST",
            "HTTP_X_FORWARDED_PROTO",
            "HTTP_X_REAL_IP",
            "HTTP_FORWARDED",
            "HTTP_VIA",
        ):
            for peer, compose in (("127.0.0.1", False), ("172.18.0.1", True)):
                with self.subTest(header=header, peer=peer), override_settings(
                    HORILLA_DEV_COMPOSE=compose
                ):
                    self.assertFalse(self.opens(peer, **{header: "127.0.0.1"}))

    def test_the_development_compose_file_accepts_the_docker_gateway(self):
        with override_settings(HORILLA_DEV_COMPOSE=True):
            self.assertTrue(self.opens("172.18.0.1"))
            with override_settings(IS_LOCAL_DEBUG=False, IS_PRODUCTION=True):
                self.assertFalse(self.opens("172.18.0.1"))
                self.assertFalse(self.opens("127.0.0.1"))

    def test_an_own_password_works_from_the_network(self):
        with override_settings(DB_INIT_PASSWORD=SETUP_PASSWORD):
            self.assertTrue(
                self.verify(client=Client(), REMOTE_ADDR=NETWORK, HTTP_HOST="localhost")
            )

    def test_the_demo_form_follows_the_same_rule(self):
        for peer, expected in ((NETWORK, False), ("127.0.0.1", True)):
            with self.subTest(peer=peer), mock.patch(
                "base.demo_data.fixtures.demo_fixture_files",
                side_effect=RuntimeError("accepted"),
            ):
                try:
                    Client().post(
                        reverse("load-demo-database"),
                        {"load_data_password": DOCUMENTED},
                        REMOTE_ADDR=peer,
                        HTTP_HOST="localhost",
                    )
                    accepted = False
                except RuntimeError:
                    accepted = True
                self.assertEqual(accepted, expected)


class WrongSetupPasswords(SetupCase):
    def test_an_address_is_stopped_after_some_wrong_passwords(self):
        for _attempt in range(5):
            self.assertFalse(self.verify("wrong"))
        self.assertFalse(self.verify())
        self.assertTrue(self.verify(client=Client(), REMOTE_ADDR="198.51.100.7"))

    def test_all_addresses_together_are_limited(self):
        for number in range(50):
            self.verify("wrong", Client(), REMOTE_ADDR=f"198.51.100.{number + 1}")
        self.assertFalse(self.verify(client=Client(), REMOTE_ADDR="203.0.113.9"))

    def test_the_demo_form_shares_the_limit(self):
        with override_settings(IS_PRODUCTION=False), mock.patch(
            "base.demo_data.fixtures.demo_fixture_files"
        ) as files:
            for _attempt in range(5):
                self.client.post(
                    reverse("load-demo-database"), {"load_data_password": "wrong"}
                )
            self.client.post(
                reverse("load-demo-database"), {"load_data_password": SETUP_PASSWORD}
            )
        files.assert_not_called()
        self.assertFalse(self.verify())


class DemoData(SetupCase):
    def load(self):
        with mock.patch(
            "base.demo_data.fixtures.demo_fixture_files", return_value=[]
        ) as files, mock.patch("base.demo_data.media.copy_demo_media"), mock.patch(
            "base.demo_data.run_enterprise_demo_seeder"
        ), mock.patch(
            "base.views.normalize_demo_payslips"
        ), mock.patch(
            "base.demo_roles.assign_demo_user_groups", return_value=0
        ):
            self.client.post(
                reverse("load-demo-database"), {"load_data_password": SETUP_PASSWORD}
            )
        return files.called

    def test_refused_in_production(self):
        self.assertNotContains(self.client.get(reverse("login")), "Load Demo Data")
        self.assertFalse(self.load())

    @override_settings(IS_PRODUCTION=False)
    def test_available_for_trying_the_product(self):
        self.assertContains(self.client.get(reverse("login")), "Load Demo Data")
        self.assertTrue(self.load())

    @override_settings(IS_PRODUCTION=False)
    def test_closed_once_a_superuser_exists(self):
        HorillaUser.objects.create_superuser("root", password=OWN_PASSWORD)
        self.assertFalse(self.load())


class SuperuserMadeOnTheCommandLine(SetupCase):
    """`manage.py createsuperuser` makes an account without an employee record."""

    def setUp(self):
        super().setUp()
        self.root = HorillaUser.objects.create_superuser(
            "root", email="root@test.horilla", password=OWN_PASSWORD
        )
        self.url = reverse("initialize-database-admin")

    def sign_in(self, username="root", password=OWN_PASSWORD):
        return self.client.post(
            reverse("login"), {"username": username, "password": password}
        )

    def test_the_setup_password_opens_nothing_any_more(self):
        self.assertNotContains(
            self.client.get(reverse("login")), reverse("initialize-database")
        )
        self.assertFalse(self.verify())
        session = self.client.session
        session["db_init_verified"] = True
        session.save()
        self.signup()
        self.signup(username="second")
        self.root.refresh_from_db()
        self.assertTrue(self.root.check_password(OWN_PASSWORD))
        self.assertEqual(HorillaUser.objects.count(), 1)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_owner_signs_in_and_completes_the_setup(self):
        self.assertRedirects(self.sign_in(), self.url)
        page = self.client.get(self.url)
        self.assertContains(page, 'name="firstname"')
        self.assertNotContains(page, 'name="password"')
        response = self.client.post(self.url, SIGNUP, headers=HX)
        self.assertContains(response, reverse("initialize-database-company"))
        self.root.refresh_from_db()
        self.assertEqual(self.root.username, "root")
        self.assertTrue(self.root.check_password(OWN_PASSWORD))
        self.assertEqual(self.root.employee_get.badge_id, "N001")
        self.assertEqual(self.client.session["_auth_user_id"], str(self.root.pk))
        step = self.client.get(reverse("initialize-database-company"), headers=HX)
        self.assertEqual(step.status_code, 200)

    def test_missing_details_are_asked_for_again(self):
        self.sign_in()
        response = self.client.post(self.url, {**SIGNUP, "email": "no"}, headers=HX)
        self.assertContains(response, "Enter a valid email address.")
        self.assertFalse(Employee.objects.exists())

    def test_details_of_another_employee_are_refused_with_a_reason(self):
        other = make_employee(company=make_company("Acme"), email="taken@test.horilla")
        Employee.objects.filter(pk=other.pk).update(badge_id="T001")
        self.sign_in()
        for over in ({"email": "taken@test.horilla"}, {"badge_id": "T001"}):
            with self.subTest(**over):
                response = self.client.post(self.url, {**SIGNUP, **over}, headers=HX)
                self.assertContains(response, "rg-error")
        self.assertEqual(Employee.objects.count(), 1)

    def test_nobody_else_reaches_the_step(self):
        self.assertRedirects(self.client.get(self.url), reverse("login"))
        self.sign_in(password="wrong")
        self.client.post(self.url, SIGNUP, headers=HX)
        HorillaUser.objects.create_user("plain", password=OWN_PASSWORD)
        self.sign_in("plain")
        self.client.post(self.url, SIGNUP, headers=HX)
        self.assertFalse(Employee.objects.exists())

    def test_a_changed_password_ends_the_step(self):
        self.sign_in()
        self.root.set_password("Another-Pass-5521-k!")
        self.root.save()
        self.client.post(self.url, SIGNUP, headers=HX)
        self.assertFalse(Employee.objects.exists())

    def test_not_offered_when_another_administrator_finished_the_setup(self):
        done = HorillaUser.objects.create_superuser("done", password=OWN_PASSWORD)
        make_employee(company=make_company("Acme"), email="d@test.horilla", user=done)
        self.assertRedirects(self.sign_in(), reverse("login"))
        self.client.post(self.url, SIGNUP, headers=HX)
        self.assertFalse(
            hasattr(HorillaUser.objects.get(pk=self.root.pk), "employee_get")
        )
