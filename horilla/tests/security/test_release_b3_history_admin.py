"""
The administration site shows earlier versions of a record. They are read there; putting
one back is switched off (``SIMPLE_HISTORY_REVERT_DISABLED``) and is refused on the server.
"""

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.urls import reverse
from simple_history.admin import SimpleHistoryAdmin

from .base import SecurityProofCase


class EarlierVersionTests(SecurityProofCase):
    def setUp(self):
        super().setUp()
        self.info = self.report.employee_work_info
        for location in ("North", "South"):
            self.info.location = location
            self.info.save()
        first = self.info.history.filter(location="North").earliest("history_id")
        self.url = reverse(
            "admin:employee_employeeworkinformation_simple_history",
            args=[self.info.pk, first.history_id],
        )

    def client_of(self, *codenames):
        user = self.users["colleague"]
        user.is_staff = True
        user.save()
        user.user_permissions.set(Permission.objects.filter(codename__in=codenames))
        return self.client_as("colleague")

    def location(self):
        self.info.refresh_from_db()
        return self.info.location

    def test_an_earlier_version_is_not_put_back(self):
        data = {"location": "North", "employee_id": self.report.pk}
        for permissions in (
            ("view_employeeworkinformation",),
            ("change_employeeworkinformation",),
        ):
            with self.subTest(permissions=permissions):
                response = self.client_of(*permissions).post(self.url, data)
                self.assertEqual(self.location(), "South")
                self.assertEqual(response.status_code, 403)
        response = self.client_as("superuser").post(self.url, data)
        self.assertEqual(self.location(), "South")
        self.assertEqual(response.status_code, 403)

    def test_an_earlier_version_is_read(self):
        response = self.client_of("view_employeeworkinformation").get(self.url)
        self.assertContains(response, "North")

    def test_every_model_with_a_history_follows_the_rule(self):
        plain = [
            model._meta.label
            for model, model_admin in admin.site._registry.items()
            if isinstance(model_admin, SimpleHistoryAdmin)
            and type(model_admin).history_form_view
            is SimpleHistoryAdmin.history_form_view
        ]
        self.assertEqual(plain, [])
