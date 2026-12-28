from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.template import Context, Template
from django.test import SimpleTestCase

from leave.threading import LeaveMailSendThread


class LeaveNotificationEmailTests(SimpleTestCase):
    def setUp(self):
        self.employee = MagicMock()
        self.employee.get_full_name.return_value = "Example Employee"
        self.employee.__str__.return_value = "Example Employee (EMP-001)"

        self.manager = MagicMock()
        self.manager.get_full_name.return_value = "Example Manager"
        self.manager.__str__.return_value = "Example Manager (EMP-002)"

        self.request = SimpleNamespace(
            get_host=lambda: "example.com",
            is_secure=lambda: True,
        )
        self.leave_request = SimpleNamespace(employee_id=self.employee, id=42)

    def notifications(self, action, manager=True):
        self.employee.get_reporting_manager.return_value = (
            self.manager if manager else None
        )
        thread = LeaveMailSendThread(self.request, self.leave_request, action)

        with patch.object(thread, "send_email") as send:
            thread.run()

        return [call.args for call in send.call_args_list]

    def test_request_uses_full_names(self):
        manager_mail, employee_mail = self.notifications("request")

        self.assertIn("Example Employee", manager_mail[0])
        self.assertIn("Example Employee", manager_mail[1])
        self.assertIn("Example Manager", employee_mail[1])
        self.assertIn("to address the leave request", employee_mail[1])
        self.assertNotIn("EMP-001", manager_mail[1])
        self.assertNotIn("EMP-002", employee_mail[1])

    def test_cancellation_uses_full_names(self):
        manager_mail, employee_mail = self.notifications("cancel")

        self.assertIn("Example Employee", manager_mail[1])
        self.assertIn("Example Manager", employee_mail[1])
        self.assertNotIn("EMP-001", manager_mail[1])
        self.assertNotIn("EMP-002", employee_mail[1])

    def test_decision_notifications(self):
        subjects = {
            "approve": "Your leave request has been successfully approved",
            "reject": "Your leave request has been rejected",
            "cancel_approve": "Your leave cancellation request has been approved",
            "cancel_reject": "Your leave cancellation request has been rejected",
        }

        for action, subject in subjects.items():
            with self.subTest(action=action):
                mail = self.notifications(action)[0]
                self.assertEqual(mail[0], subject)
                self.assertIn("Example Manager", mail[1])
                self.assertNotIn("EMP-002", mail[1])

    def test_missing_reporting_manager(self):
        for action in (
            "request",
            "approve",
            "reject",
            "cancel",
            "cancel_approve",
            "cancel_reject",
        ):
            with self.subTest(action=action):
                mail = self.notifications(action, manager=False)[-1]
                self.assertIn("your reporting manager", mail[1])
                self.assertNotIn("None", mail[1])

    @patch(
        "base.templatetags.horillafilters._resolve_company_theme",
        return_value=None,
    )
    def test_notification_template_footers(self, _theme):
        root = Path(__file__).resolve().parents[2]

        for app in ("base", "horilla_theme"):
            with self.subTest(app=app):
                path = (
                    root
                    / app
                    / "templates/base/mail_templates"
                    / "leave_request_template.html"
                )
                source = path.read_text(encoding="utf-8")
                html = Template(source).render(
                    Context(
                        {
                            "white_label_company_name": "Example Company",
                            "instance": SimpleNamespace(
                                get_full_name=lambda: "Example Employee"
                            ),
                            "subject": "Your leave request has been rejected",
                            "link": "#",
                        }
                    )
                )

                self.assertIn(
                    "This is an automated notification from Example Company.",
                    html,
                )
                self.assertRegex(
                    html,
                    r"Hello Example Employee,<br>\s*Your leave request has been rejected!",
                )
                self.assertNotIn("Unsubscribe here", html)
                self.assertNotIn("instance.recruitment_id", source)
