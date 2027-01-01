"""Mail text is filled from a fixed list of placeholders on every route.

A mail body, a subject or a stored template is text. Only the documented
placeholders are replaced, with plain values; nothing else in it is run.
"""

import json
from datetime import date, time
from io import StringIO
from time import monotonic
from unittest import mock

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.core import mail
from django.core.management import call_command
from django.http import HttpResponse
from django.template import Context, Template
from django.test import Client, RequestFactory
from django.urls import reverse
from rest_framework_simplejwt.tokens import AccessToken

from base.models import HorillaMailTemplate
from employee.models import Employee, EmployeeWorkInformation
from horilla.testkit.factories import make_candidate, make_recruitment
from horilla.tests.security.base import SecurityProofCase

QUOTE = '"\\""'
COLLEAGUE_PHONE = "5550009999"


def payloads(root):
    """Texts that try to read more than the documented placeholders."""
    path = f"{root}.employee_user_id.password"
    rows = f"{root}.employee_work_info.company_id.employeeworkinformation_set.all"
    return [
        "{{ %s }}" % path,
        "{{ %s|add:%s|add:%s }}" % (QUOTE, path, QUOTE),
        "{%% with h=%s %%}{{ h }}{%% endwith %%}" % path,
        "{%% firstof %s %%}" % path,
        "{%% cycle %s %%}" % path,
        "{{ nothing|default:%s }}" % path,
        "{{# x #}%% firstof %s %%}" % path,
        '{{%% now "Y" %%}%% firstof %s %%}' % path,
        "{%% for w in %s %%}{%% with x=%s y=w.employee_id.employee_user_id.password"
        " z=%s %%}{{ y }}{%% endwith %%};{%% endfor %%}" % (rows, QUOTE, QUOTE),
        "{%% for w in %s %%}{{ w.employee_id.phone }};{{ w.employee_id.address }}"
        "{%% endfor %%}" % rows,
        "{%% regroup %s by employee_id.phone as g %%}{{ g }}" % rows,
        "{% lorem 5 w %}{% debug %}{% include 'index.html' %}",
    ]


class MailTextCase(SecurityProofCase):
    """The people, the candidate and one function per route that fills a text."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Employee.objects.filter(pk=cls.colleague.pk).update(
            phone=COLLEAGUE_PHONE, address="SECRETSTREET 9"
        )
        EmployeeWorkInformation.objects.filter(employee_id=cls.report).update(
            email="report.work@test.horilla"
        )
        cls.recruitment = make_recruitment(company=cls.company_a)
        cls.candidate = make_candidate(
            recruitment=cls.recruitment,
            email="cand@test.horilla",
            name="Cand <b>One</b>",
        )
        cls.template = HorillaMailTemplate.objects.create(
            title="Stored", body="STOREDBODY {{ instance.get_full_name }}"
        )

    # --- helpers ---------------------------------------------------------

    def api(self, persona):
        token = str(AccessToken.for_user(self.users[persona]))
        return Client(
            raise_request_exception=False, HTTP_AUTHORIZATION=f"Bearer {token}"
        )

    def grant(self, persona, *codenames):
        self.users[persona].user_permissions.add(
            *Permission.objects.filter(codename__in=codenames)
        )

    def sent(self):
        return "\n".join(f"{m.subject}\n{m.body}" for m in mail.outbox)

    def captured_pdf(self, call):
        """Run ``call`` with PDF making replaced; returns the HTML given to it."""
        pages = []

        def fake(html, *args, **kwargs):
            pages.append(html)
            return HttpResponse(b"%PDF-1.4", content_type="application/pdf")

        with mock.patch("base.methods.generate_pdf", side_effect=fake):
            call()
        return "\n".join(pages)

    def store(self, body):
        HorillaMailTemplate.objects.filter(pk=self.template.pk).update(body=body)
        return self.template.pk

    # Each route takes a text and returns what it made of it.

    def route_api_send(self, text, prefix="/api/v1"):
        mail.outbox.clear()
        self.api("hr_manager").post(
            f"{prefix}/attendance/offline-employee-mail-send",
            {"employee_id": self.report.pk, "subject": "s", "body": "MARK" + text},
        )
        return self.sent()

    def route_api_send_alias(self, text):
        return self.route_api_send(text, prefix="/api")

    def route_api_attachment(self, text):
        pk = self.store("MARK" + text)
        return self.captured_pdf(
            lambda: self.api("hr_manager").post(
                "/api/v1/attendance/offline-employee-mail-send",
                {
                    "employee_id": self.report.pk,
                    "subject": "s",
                    "body": "x",
                    "template_attachments": pk,
                },
            ),
        )

    def route_api_convert(self, text):
        pk = self.store("MARK" + text)
        response = self.api("hr_manager").put(
            "/api/v1/attendance/converted-mail-template",
            {"template_id": pk, "employee_id": self.report.pk},
            content_type="application/json",
        )
        return response.content.decode()

    def route_employee_send(self, text):
        mail.outbox.clear()
        self.client_as("manager_of_one").post(
            "/employee/send-mail/",
            {"id": self.report.pk, "subject": "s", "body": "MARK" + text},
        )
        return self.sent()

    def route_employee_attachment(self, text):
        pk = self.store("MARK" + text)
        return self.captured_pdf(
            lambda: self.client_as("hr_manager").post(
                "/employee/send-mail/",
                {
                    "id": self.report.pk,
                    "subject": "s",
                    "body": "x",
                    "template_attachments": pk,
                },
            ),
        )

    def route_employee_preview(self, text):
        response = self.client_as("hr_manager").post(
            reverse("get-employee-mail-preview") + f"?emp_id={self.report.pk}",
            {"body": "MARK" + text},
        )
        return response.content.decode()

    def route_candidate_send(self, text):
        mail.outbox.clear()
        self.client_as("hr_manager").post(
            reverse("send-acknowledgement"),
            {"id": self.candidate.pk, "subject": "s", "body": "MARK" + text},
        )
        return self.sent()

    def route_candidate_attachment(self, text):
        pk = self.store("MARK" + text)
        return self.captured_pdf(
            lambda: self.client_as("hr_manager").post(
                reverse("send-acknowledgement"),
                {
                    "id": self.candidate.pk,
                    "subject": "s",
                    "body": "x",
                    "template_attachments": pk,
                },
            ),
        )

    def route_candidate_preview(self, text):
        response = self.client_as("hr_manager").post(
            reverse("get-mail-preview") + f"?candidate_id={self.candidate.pk}",
            {"body": "MARK" + text},
            **self.HTMX,
        )
        return response.content.decode()

    def route_onboarding_attachment(self, text):
        pk = self.store("MARK" + text)
        return self.captured_pdf(
            lambda: self.client_as("superuser").post(
                reverse("email-send"),
                {"ids": self.candidate.pk, "template_attachment_ids": pk},
                **self.HTMX,
            ),
        )

    ROUTES = (
        "api_send",
        "api_send_alias",
        "api_attachment",
        "api_convert",
        "employee_send",
        "employee_attachment",
        "employee_preview",
        "candidate_send",
        "candidate_attachment",
        "candidate_preview",
        "onboarding_attachment",
    )

    def assertNothingLeaked(self, text, source):
        for user in self.users.values():
            self.assertNotIn(user.password, text, source)
        for needle in (COLLEAGUE_PHONE, "SECRETSTREET", "pbkdf2", "md5$", "ipsum"):
            self.assertNotIn(needle, text, source)


class MailTextRoutes(MailTextCase):
    def test_only_documented_placeholders_are_filled_on_every_route(self):
        for name in self.ROUTES:
            route = getattr(self, f"route_{name}")
            for payload in payloads("self") + payloads("instance"):
                with self.subTest(route=name, payload=payload):
                    made = route(payload)
                    self.assertIn("MARK", made)
                    self.assertNothingLeaked(made, payload)

    def test_documented_placeholders_are_filled_on_every_route(self):
        for name in self.ROUTES:
            with self.subTest(route=name):
                made = getattr(self, f"route_{name}")(
                    "[{{ instance.get_full_name }}|{{self.get_full_name}}]"
                )
                who = (
                    "Cand &lt;b&gt;One&lt;/b&gt;"
                    if name.startswith(("candidate", "onboarding"))
                    else "Report Proof"
                )
                self.assertIn(f"MARK[{who}|", made)
                self.assertNotIn("|]", made)

    def test_the_subject_of_a_sent_mail_is_plain_text(self):
        subject = "Hi {{ self.employee_user_id.password }}"
        mail.outbox.clear()
        self.client_as("hr_manager").post(
            "/employee/send-mail/",
            {"id": self.report.pk, "subject": subject, "body": "x"},
        )
        self.api("hr_manager").post(
            "/api/v1/attendance/offline-employee-mail-send",
            {"employee_id": self.report.pk, "subject": subject, "body": "x"},
        )
        self.client_as("hr_manager").post(
            reverse("send-acknowledgement"),
            {"id": self.candidate.pk, "subject": subject, "body": "x"},
        )
        self.assertEqual([m.subject for m in mail.outbox], [subject] * 3)

    def test_the_editor_hint_fills_documented_words_only(self):
        url = reverse("get-template-hint")
        client = self.client_as("hr_manager")

        def hint(word):
            return client.get(
                url, {"word": word, "candidate_id": self.candidate.pk}, **self.HTMX
            ).json()["body"]

        self.assertEqual(hint("instance.get_mail"), "cand@test.horilla")
        self.assertEqual(hint("self.employee_user_id.password").strip(), "")
        self.assertEqual(hint("instance.recruitment_id.pk").strip(), "")


class UnmadeDocuments(MailTextCase):
    """A document that could not be made: the sender is told, no mail goes out."""

    ROUTES = {
        "candidate_attachment": ("hr_manager", "send-acknowledgement", "id"),
        "employee_attachment": ("hr_manager", "send-mail-to-employee", "id"),
        "onboarding_attachment": ("superuser", "email-send", "ids"),
    }

    def send(self, name, body):
        persona, route, key = self.ROUTES[name]
        target = self.report if "employee" in name else self.candidate
        field = (
            "template_attachment_ids"
            if route == "email-send"
            else "template_attachments"
        )
        client = self.client_as(persona)
        mail.outbox.clear()
        response = client.post(
            reverse(route),
            {key: target.pk, "subject": "s", "body": "x", field: self.store(body)},
            **self.HTMX,
        )
        self.assertLess(response.status_code, 500)
        texts = [str(message) for message in get_messages(response.wsgi_request)]
        return [a for m in mail.outbox for a in m.attachments], texts

    def test_no_mail_goes_out_without_its_document(self):
        for name in self.ROUTES:
            with self.subTest(route=name):
                attached, texts = self.send(name, "<script>alert(1)</script>")
                self.assertEqual(mail.outbox, [])
                self.assertIn("was not sent", " ".join(texts))

    def test_control_the_document_is_attached(self):
        for name in self.ROUTES:
            with self.subTest(route=name):
                attached, texts = self.send(name, "<p>Dear colleague</p>")
                documents = [
                    item
                    for item in attached
                    if isinstance(item, tuple) and item[2] == "application/pdf"
                ]
                self.assertEqual(len(documents), 1, texts)
                self.assertTrue(documents[0][1].startswith(b"%PDF"))

    def test_the_api_says_so(self):
        for body, count in (("<script>alert(1)</script>", 0), ("<p>Dear</p>", 1)):
            mail.outbox.clear()
            response = self.api("hr_manager").post(
                "/api/v1/attendance/offline-employee-mail-send",
                {
                    "employee_id": self.report.pk,
                    "subject": "s",
                    "body": "x",
                    "template_attachments": self.store(body),
                },
            )
            self.assertEqual(response.status_code, 200 if count else 400)
            self.assertEqual(len(mail.outbox), count)


class MailRecipients(MailTextCase):
    """Who may send to, or fill a template with the data of, an employee."""

    def api_send(self, persona, target, **extra):
        mail.outbox.clear()
        prefix = extra.pop("prefix", "/api/v1")
        return self.api(persona).post(
            f"{prefix}/attendance/offline-employee-mail-send",
            {"employee_id": target.pk, "subject": "s", "body": "hello", **extra},
        )

    def test_an_employee_cannot_send_through_the_api_not_even_to_themself(self):
        for prefix in ("/api/v1", "/api"):
            for persona, target in (
                ("employee", self.employee),
                ("employee", self.colleague),
                ("manager_of_one", self.colleague),
                ("manager_of_one", self.manager),
                ("other_company_employee", self.report),
            ):
                with self.subTest(persona=persona, target=target.pk, prefix=prefix):
                    response = self.api_send(persona, target, prefix=prefix)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(mail.outbox, [])

    def test_the_manager_and_hr_can_send_through_the_api(self):
        for persona in ("manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                response = self.api_send(persona, self.report)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(mail.outbox[0].to, ["report.work@test.horilla"])

    def test_the_web_route_follows_the_same_rule(self):
        for persona, target in (
            ("employee", self.employee),
            ("manager_of_one", self.colleague),
            ("manager_of_one", self.manager),
        ):
            with self.subTest(persona=persona, target=target.pk):
                mail.outbox.clear()
                self.client_as(persona).post(
                    "/employee/send-mail/",
                    {"id": target.pk, "subject": "s", "body": "x"},
                )
                self.assertEqual(mail.outbox, [])

    def test_an_administrator_of_another_company_cannot_mail_or_read(self):
        self.grant("other_company_employee", "change_employee", "view_employee")
        self.grant("other_company_employee", "view_horillamailtemplate")
        response = self.api_send("other_company_employee", self.report)
        self.assertIn(response.status_code, (403, 404))
        response = self.convert("other_company_employee", self.report)
        self.assertIn(response.status_code, (403, 404))
        self.client_as("other_company_employee").post(
            "/employee/send-mail/",
            {"id": self.report.pk, "subject": "s", "body": "x"},
        )
        self.assertEqual(mail.outbox, [])

    def test_a_malformed_employee_id_is_refused(self):
        response = self.api("hr_manager").post(
            "/api/v1/attendance/offline-employee-mail-send",
            {"employee_id": "abc", "subject": "s", "body": "x"},
        )
        self.assertIn(response.status_code, (400, 404))

    # --- reading a stored template ---------------------------------------

    def convert(self, persona, target):
        return self.api(persona).put(
            "/api/v1/attendance/converted-mail-template",
            {"template_id": self.template.pk, "employee_id": target.pk},
            content_type="application/json",
        )

    def test_a_stored_template_needs_the_view_permission_in_the_api(self):
        self.assertEqual(self.convert("employee", self.employee).status_code, 403)
        self.assertEqual(self.convert("manager_of_one", self.report).status_code, 403)
        self.grant("manager_of_one", "view_horillamailtemplate")
        self.assertEqual(self.convert("manager_of_one", self.report).status_code, 200)
        self.assertEqual(
            self.convert("manager_of_one", self.colleague).status_code, 403
        )
        self.assertContains(self.convert("hr_manager", self.report), "STOREDBODY")

    def test_attaching_a_stored_template_needs_the_view_permission(self):
        response = self.api_send(
            "manager_of_one", self.report, template_attachments=self.template.pk
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(mail.outbox, [])

    def make_recruiter(self):
        """An employee who manages the recruitment and holds no permission."""
        self.recruitment.recruitment_managers.add(self.employee)
        return self.client_as("employee")

    def test_a_recruitment_manager_needs_the_view_permission_too(self):
        client = self.make_recruiter()
        url = reverse("get-template", args=[self.template.pk])
        self.assertNotLeaked(client.get(url), "STOREDBODY")
        form = client.get(
            reverse("send-mail", args=[self.candidate.pk]), **self.HTMX
        ).content.decode()
        self.assertNotIn(">Stored<", form)
        pages = self.captured_pdf(
            lambda: client.post(
                reverse("send-acknowledgement"),
                {
                    "id": self.candidate.pk,
                    "subject": "s",
                    "body": "x",
                    "template_attachments": self.template.pk,
                },
            ),
        )
        self.assertEqual(pages, "")
        pages = self.captured_pdf(
            lambda: client.post(
                reverse("email-send"),
                {
                    "ids": self.candidate.pk,
                    "template_attachment_ids": self.template.pk,
                },
                **self.HTMX,
            ),
        )
        self.assertEqual(pages, "")

    def test_a_recruitment_manager_with_the_permission_keeps_the_templates(self):
        self.grant("employee", "view_horillamailtemplate")
        client = self.make_recruiter()
        url = reverse("get-template", args=[self.template.pk])
        self.assertIn("STOREDBODY", client.get(url).json()["body"])

    def test_a_recruitment_manager_can_still_send_a_typed_mail(self):
        mail.outbox.clear()
        self.make_recruiter().post(
            reverse("send-acknowledgement"),
            {"id": self.candidate.pk, "subject": "s", "body": "Dear {{instance.name}}"},
        )
        self.assertEqual(mail.outbox[0].body, "Dear Cand &lt;b&gt;One&lt;/b&gt;")


class OtherCallers(SecurityProofCase):
    """The callers that are not a mail form."""

    def test_a_bulk_feedback_title_is_filled_from_the_list(self):
        from pms.models import Feedback, QuestionTemplate

        questions = QuestionTemplate.objects.create(question_template="T")
        for title in payloads("employee") + ["Review {{ employee.get_full_name }}"]:
            with self.subTest(title=title):
                Feedback.objects.all().delete()
                self.client_as("hr_manager").post(
                    reverse("bulk-feedback-create"),
                    {
                        "title": "MARK " + title,
                        "employee_ids": [self.report.pk],
                        "question_template_id": questions.pk,
                        "start_date": "2026-01-01",
                        "end_date": "2026-01-10",
                        "status": "On Track",
                        "cyclic_feedback_days_count": 1,
                        "cyclic_feedback_period": "days",
                    },
                    **self.HTMX,
                )
                feedback = Feedback.objects.get()
                self.assertTrue(feedback.review_cycle.startswith("MARK"))
                self.assertNotIn("pbkdf2", feedback.review_cycle)
                self.assertNotIn(self.report_user.password, feedback.review_cycle)
                self.assertNotIn("9999999999", feedback.review_cycle)
        self.assertEqual(feedback.review_cycle, "MARK Review Report Proof")

    def test_an_automation_is_filled_from_the_list(self):
        from horilla.testkit.factories import make_leave_request, make_leave_type
        from horilla_automations import signals
        from horilla_automations.models import MailAutomation

        leave = make_leave_request(
            employee=self.report,
            leave_type=make_leave_type("Casual"),
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 2),
        )
        request = RequestFactory().post("/")
        request.user = self.hr_user
        listed = "{{ instance.employee_id.get_full_name }}"
        texts = payloads("self") + payloads("instance.employee_id")
        texts += payloads("model_instance.employee_id") + [listed]
        for text in texts:
            with self.subTest(text=text):
                HorillaMailTemplate.objects.all().delete()
                template, attached = HorillaMailTemplate.objects.bulk_create(
                    HorillaMailTemplate(title=title, body="MARK" + text)
                    for title in ("Body", "Attached")
                )
                MailAutomation.objects.all().delete()
                automation = MailAutomation.objects.bulk_create(
                    [
                        MailAutomation(
                            title="MARK" + text,
                            model="leave.models.LeaveRequest",
                            mail_to="['employee_id__get_email']",
                            mail_details="employee_id__pk",
                            trigger="on_create",
                            mail_template=template,
                            condition_querystring="",
                        )
                    ]
                )[0]
                automation.template_attachments.add(attached)
                sent, pages = [], []
                with mock.patch.object(
                    signals,
                    "EmailMessage",
                    side_effect=lambda sent=sent, **kw: sent.append(kw)
                    or mock.MagicMock(),
                ), mock.patch.object(signals, "threading"), mock.patch(
                    "base.methods.generate_pdf",
                    side_effect=lambda html, *a, pages=pages, **kw: pages.append(html)
                    or HttpResponse(b"%PDF-1.4"),
                ):
                    signals.send_mail(request, automation, leave)
                made = [sent[0]["subject"], sent[0]["body"], pages[0]]
                for part in made:
                    self.assertTrue(part.startswith("MARK"), part)
                    for user in self.users.values():
                        self.assertNotIn(user.password, part)
                    for needle in ("9999999999", "md5$", "ipsum"):
                        self.assertNotIn(needle, part)
        # The receiver is an employee, so only the title knows the record as
        # "instance".
        self.assertEqual(made, ["MARKReport Proof", "MARK", "MARK"])

    def test_an_offer_letter_is_filled_from_the_list(self):
        if not apps.is_installed("horilla_firma"):
            self.skipTest("horilla_firma is not installed")
        from horilla_firma import services

        candidate = make_candidate(
            recruitment=make_recruitment(company=self.company_a),
            email="offer@test.horilla",
            name="Ada Offer",
        )
        request = RequestFactory().post("/")
        request.user = self.hr_user
        for text in payloads("self") + ["{{ instance.name }}"]:
            with self.subTest(text=text):
                template = HorillaMailTemplate(title="Offer", body="MARK" + text)
                with mock.patch.object(
                    services,
                    "generate_pdf",
                    return_value=HttpResponse(b"%PDF-1.4"),
                ) as made:
                    services.render_offer_letter_pdf(request, template, candidate)
                html = made.call_args.args[0]
                self.assertTrue(html.startswith("MARK"))
                self.assertNotIn(self.hr_user.password, html)
                self.assertNotIn(self.super_user.password, html)
        self.assertEqual(html, "MARKAda Offer")


class DefaultTemplates(SecurityProofCase):
    """The mail templates and automations that come with the product."""

    # In a default template but never filled, now as before: the request is not
    # available to a mail text.
    NEVER_FILLED = {
        "{{ request.scheme }}",
        "{{ request.get_host }}",
        "{{ request.user.employee_get }}",
    }

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        folder = settings.BASE_DIR / "load_data"
        cls.bodies = {
            row["pk"]: row["fields"]["body"]
            for row in json.loads((folder / "mail_templates.json").read_text())
        }
        cls.automations = json.loads((folder / "mail_automations.json").read_text())
        cls.manager.employee_first_name = "Mia"
        cls.manager.save()
        cls.records = cls.make_records()

    @classmethod
    def make_records(cls):
        """One realistic record per model the default automations watch."""
        from attendance.models import Attendance, AttendanceLateComeEarlyOut
        from base.models import EmployeeShift, ShiftRequest, WorkType, WorkTypeRequest
        from helpdesk.models import Comment, Ticket, TicketType
        from horilla.testkit.factories import make_leave_type
        from leave.models import LeaveAllocationRequest, LeaveRequest
        from payroll.models.models import Reimbursement
        from recruitment.models import (
            InterviewSchedule,
            RejectedCandidate,
            RejectReason,
        )

        day = date(2026, 3, 2)
        employee = cls.report
        shift = EmployeeShift.objects.create(employee_shift="Night")
        work_type = WorkType.objects.create(work_type="Remote")
        recruitment = make_recruitment(company=cls.company_a)
        candidate = make_candidate(
            recruitment=recruitment, email="ada@test.horilla", name="Ada O'Hara"
        )
        rejected = RejectedCandidate.objects.create(
            candidate_id=candidate, description="Not <this> time"
        )
        rejected.reject_reason_id.add(
            RejectReason.objects.create(title="Skills"),
            RejectReason.objects.create(title="Salary & perks"),
        )
        attendance = Attendance(
            employee_id=employee,
            attendance_date=day,
            attendance_clock_in_date=day,
            attendance_clock_in=time(9, 45),
            attendance_clock_out_date=day,
            attendance_clock_out=time(18, 0),
            shift_id=shift,
            work_type_id=work_type,
        )
        attendance.pk = 1
        ticket = Ticket(
            pk=1,
            title="Laptop <slow>",
            employee_id=employee,
            ticket_type=TicketType(title="Hardware", prefix="HW"),
            description="<p>It is <b>slow</b></p>",
            priority="high",
            assigning_type="individual",
            raised_on=str(cls.hr.pk),
        )
        records = {
            "leave.models.LeaveRequest": LeaveRequest(
                employee_id=employee,
                leave_type_id=make_leave_type("Casual"),
                start_date=day,
                end_date=day,
                requested_days=1.5,
                description="Family & friends",
            ),
            "leave.models.LeaveAllocationRequest": LeaveAllocationRequest(
                employee_id=employee,
                leave_type_id=make_leave_type("Casual"),
                requested_days=3,
                requested_date=day,
                description="More",
            ),
            "recruitment.models.Candidate": candidate,
            "recruitment.models.InterviewSchedule": InterviewSchedule(
                candidate_id=candidate, interview_date=day, interview_time=time(10, 30)
            ),
            "recruitment.models.Recruitment": recruitment,
            "recruitment.models.Stage": recruitment.stage_set.first(),
            "recruitment.models.RejectedCandidate": rejected,
            "employee.models.Employee": employee,
            "base.models.WorkTypeRequest": WorkTypeRequest(
                employee_id=employee,
                work_type_id=work_type,
                requested_date=day,
                description="x",
            ),
            "base.models.ShiftRequest": ShiftRequest(
                employee_id=employee,
                shift_id=shift,
                requested_date=day,
                requested_till=day,
                is_permanent_shift=True,
                description="x",
            ),
            "attendance.models.AttendanceLateComeEarlyOut": AttendanceLateComeEarlyOut(
                employee_id=employee, attendance_id=attendance, type="late_come"
            ),
            "helpdesk.models.Ticket": ticket,
            "helpdesk.models.Comment": Comment(
                ticket=ticket, employee_id=cls.hr, comment="<p>On it</p>"
            ),
            "payroll.models.models.Reimbursement": Reimbursement(
                employee_id=employee,
                title="Taxi",
                type="reimbursement",
                status="approved",
                amount=1250.5,
                allowance_on=day,
                approved_by=cls.hr,
            ),
        }
        return records

    def as_django(self, text, records, autoescape=True):
        """The text as Django itself renders it, as mail texts used to be."""
        return Template(text).render(Context(records, autoescape=autoescape))

    def test_every_default_template_gives_the_same_text_as_before(self):
        from base.mail_text import render_mail_subject, render_mail_text

        compared = 0
        for row in self.automations:
            fields = row["fields"]
            record = self.records.get(fields["model"])
            if record is None:
                self.assertEqual(fields["model"], "pms.models.EmployeeKeyResult")
                continue
            candidate = self.records["recruitment.models.Candidate"]
            instance = candidate if "recruitment" in fields["model"] else self.report
            records = {
                "instance": instance,
                "self": self.hr,
                "model_instance": record,
            }
            body = self.bodies[fields["mail_template"]]
            with self.subTest(template=fields["mail_template"]):
                self.assertEqual(
                    render_mail_text(body, records), self.as_django(body, records)
                )
            title, record = fields["title"], {"instance": record, "self": self.hr}
            with self.subTest(title=title):
                self.assertEqual(
                    render_mail_subject(title, record),
                    " ".join(self.as_django(title, record, False).split()),
                )
            compared += 1
        self.assertEqual(compared, len(self.automations) - 1)

    def test_the_offer_letters_give_the_same_text_as_before(self):
        from base.mail_text import render_mail_text

        records = {
            "instance": self.records["recruitment.models.Candidate"],
            "self": self.hr,
        }
        for pk in (1, 9, 10, 14):
            with self.subTest(template=pk):
                body = self.bodies[pk]
                self.assertEqual(
                    render_mail_text(body, records), self.as_django(body, records)
                )

    def test_the_rejection_mail_names_the_reasons(self):
        from base.mail_text import render_mail_text

        candidate = self.records["recruitment.models.Candidate"]
        text = render_mail_text(self.bodies[17], {"instance": candidate})
        self.assertIn("Skills", text)
        self.assertIn("Salary &amp; perks", text)
        self.assertIn("Not &lt;this&gt; time", text)
        self.assertNotIn("Not specified", text)

    def test_rich_text_keeps_its_formatting_and_is_cleaned(self):
        from base.mail_text import render_mail_text

        ticket = self.records["helpdesk.models.Ticket"]
        ticket.description = '<b>slow</b><img src="x" onerror="alert(1)">'
        text = render_mail_text(
            "{{ model_instance.description|safe }}", {"model_instance": ticket}
        )
        self.assertIn("<b>slow</b>", text)
        self.assertNotIn("onerror", text)
        text = render_mail_text(
            "{{ model_instance.title|safe }}", {"model_instance": ticket}
        )
        self.assertEqual(text, "Laptop &lt;slow&gt;")

    def test_the_listed_paths_exist(self):
        from base.mail_text import MAIL_LIST_PLACEHOLDERS, MAIL_PLACEHOLDERS

        # Offered by the editor for people who do not have the field.
        absent = {
            ("employee.Employee", "recruitment_id"),
            ("recruitment.Candidate", "get_employee_type"),
            ("recruitment.Candidate", "get_work_type"),
        }
        for listed in (MAIL_PLACEHOLDERS, MAIL_LIST_PLACEHOLDERS):
            for label, paths in listed.items():
                model = apps.get_model(label)
                for path in filter(None, paths):
                    if (label, path) in absent:
                        continue
                    with self.subTest(label=label, path=path):
                        self.assertTrue(hasattr(model, path.split(".")[0]))

    def test_a_long_text_of_open_tags_is_read_quickly(self):
        from base.mail_text import render_mail_text

        began = monotonic()
        for piece in ("{{", "{%", "{% for a in b %}", "{% if a %}", "{{ self }}"):
            render_mail_text(piece * 50000, {"self": self.hr})
        self.assertLess(monotonic() - began, 20)

    # --- the upgrade check -------------------------------------------------

    def run_check(self):
        out = StringIO()
        call_command("check_mail_placeholders", stdout=out)
        return out.getvalue()

    def test_the_upgrade_check_lists_unsupported_texts(self):
        HorillaMailTemplate.objects.all().delete()
        good = HorillaMailTemplate.objects.create(
            title="Good", body="{% if instance.get_company %}{{ self }}{% endif %}"
        )
        self.assertIn("Every stored mail text", self.run_check())
        # bulk_create: a row as an older version could have stored it
        bad = HorillaMailTemplate.objects.bulk_create(
            [
                HorillaMailTemplate(
                    title="Private Title",
                    body='Dear Bob Private {{ instance.dob }} {{ "Bob Private"|upper }}'
                    '{{ instance.phone|default_if_none:"Bob Private" }}'
                    '{% if instance.phone == "Bob Private" %}{% endif %}{% lorem %}',
                )
            ]
        )[0]
        out = self.run_check()
        self.assertIn(
            "Mail template %s: {%% if ... %%}, {%% lorem ... %%}, {{  ... }}, "
            "{{ instance.dob }}, {{ instance.phone ... }}" % bad.pk,
            out,
        )
        self.assertNotIn(f"Mail template {good.pk}:", out)
        self.assertNotIn("Private", out)

    def test_the_upgrade_check_reads_an_automation_with_its_model(self):
        from horilla_automations.models import MailAutomation

        template = HorillaMailTemplate.objects.create(
            title="Used", body="{{ model_instance.requested_days }}"
        )
        automation = MailAutomation.objects.bulk_create(
            [
                MailAutomation(
                    title="Hi {{ instance.employee_id }} {{ instance.title }}",
                    model="leave.models.LeaveRequest",
                    mail_to="[]",
                    mail_details="employee_id__pk",
                    trigger="on_create",
                    mail_template=template,
                    condition_querystring="",
                )
            ]
        )[0]
        out = self.run_check()
        self.assertNotIn(f"Mail template {template.pk}:", out)
        self.assertIn(
            f"Mail automation (title) {automation.pk}: {{{{ instance.title }}}}\n", out
        )
        MailAutomation.objects.update(model="helpdesk.models.Ticket")
        self.assertIn(
            f"Mail template {template.pk}: {{{{ model_instance.requested_days }}}}\n",
            self.run_check(),
        )

    def test_the_default_texts_ask_for_nothing_new(self):
        HorillaMailTemplate.objects.all().delete()
        HorillaMailTemplate.objects.bulk_create(
            HorillaMailTemplate(pk=pk, title=f"t{pk}", body=body)
            for pk, body in self.bodies.items()
        )
        lines = [line for line in self.run_check().splitlines() if ":" in line]
        parts = {
            part.strip()
            for line in lines
            for part in line.split(": ", 1)[1].split(", ")
        }
        self.assertEqual(parts, self.NEVER_FILLED)
