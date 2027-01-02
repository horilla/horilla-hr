from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory, TestCase, override_settings
from django.urls import resolve, reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from accessibility.module_access import ModuleAccessMiddleware, can_open
from horilla.config import get_MENUS
from horilla.testkit import make_company, make_employee, make_user


@override_settings(
    HORILLA_RESTRICTED_MODULES=["asset", "directory", "onboarding"],
    COMPANY_SCOPED_PERMISSIONS=False,
)
class ModuleAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Modules")
        cls.user = make_user("staff")
        cls.person = make_employee(company=company, user=cls.user, email="a@example.test")
        cls.other = make_employee(company=company, email="b@example.test")
        cls.grant = Permission.objects.get(
            content_type__app_label="base", codename="access_asset"
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.assets = reverse("asset-request-allocation-view")

    def menus(self):
        request = self.client.get(reverse("home-page")).wsgi_request
        return {
            app["app"]: [str(item["redirect"]) for item in app["submenu"]]
            for app in get_MENUS(request)["sidebar"]
        }

    def allowed(self, url):
        request = RequestFactory().get(url)
        request.resolver_match = resolve(url)
        return can_open(self.user, request)

    @override_settings(HORILLA_RESTRICTED_MODULES=[])
    def test_defaults_keep_self_service(self):
        self.assertIn("asset", self.menus())
        self.assertTrue(self.allowed(self.assets))

    @override_settings(HORILLA_RESTRICTED_MODULES=["typo"])
    def test_unknown_module_is_a_configuration_error(self):
        with self.assertRaises(ImproperlyConfigured):
            ModuleAccessMiddleware(None)

    def test_superusers_keep_access(self):
        self.user.is_superuser = True
        self.assertTrue(self.allowed(self.assets))
        self.assertTrue(self.allowed(reverse("employee-view")))

    def test_sidebar_and_direct_paths_agree(self):
        menus = self.menus()
        self.assertNotIn("asset", menus)
        self.assertNotIn(reverse("employee-view"), menus["employee"])
        self.assertIn(reverse("policies-discipline-view"), menus["employee"])
        self.assertIn("leave", menus)
        for name in (
            "employee-view",
            "employees-list",
            "organisation-chart",
            "employee-dashboard",
            "asset-request-allocation-view",
        ):
            with self.subTest(name=name):
                url = reverse(name)
                self.assertEqual(self.client.get(url).status_code, 403)
                fragment = self.client.get(url, HTTP_HX_REQUEST="true")
                self.assertEqual(fragment.status_code, 403)
        self.assertEqual(self.client.post(self.assets).status_code, 403)

    def test_direct_grant_only_removes_the_extra_gate(self):
        self.user.user_permissions.add(self.grant)
        self.assertIn("asset", self.menus())
        self.assertTrue(self.allowed(self.assets))
        self.assertFalse(self.user.has_perm("asset.view_asset"))
        self.assertFalse(self.allowed(reverse("employee-view")))

    def test_group_revocation_takes_effect_next_request(self):
        group = Group.objects.create(name="Asset self-service")
        group.permissions.add(self.grant)
        self.user.groups.add(group)
        self.assertIn("asset", self.menus())
        group.permissions.remove(self.grant)
        self.assertNotIn("asset", self.menus())
        self.assertEqual(self.client.get(self.assets).status_code, 403)

    def test_directory_is_separate_from_self_and_invitation(self):
        self.assertTrue(self.allowed(reverse("employee-profile")))
        for name in ("profile-new", "employee-view-individual", "api-employee-detail"):
            self.assertTrue(self.allowed(reverse(name, args=[self.person.pk])))
            self.assertFalse(self.allowed(reverse(name, args=[self.other.pk])))
        self.assertTrue(self.allowed(reverse("profile-view", args=["invitation"])))
        self.assertFalse(self.allowed(reverse("onboarding-view")))

    def test_bearer_access_in_both_api_versions(self):
        api = APIClient()
        token = RefreshToken.for_user(self.user).access_token
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        for root in ("/api/", "/api/v1/"):
            for path in ("asset/assets/", "employee/list/employees/"):
                self.assertEqual(api.get(root + path).status_code, 403)
            self.assertEqual(api.get(root + "employee/employee-type/").status_code, 200)
