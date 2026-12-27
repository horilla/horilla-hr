"""A breadcrumb shows the name of a record only to a person who may read the record."""

from __future__ import annotations

import datetime

from django.contrib.auth.models import Permission

from helpdesk.models import FAQCategory, Ticket, TicketType
from horilla.testkit import factories
from horilla.tests.security.base import SecurityProofCase

DAY = datetime.date(2026, 12, 1)


class BreadcrumbNameTests(SecurityProofCase):
    """``manager_of_one`` has one report and manages one recruitment."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        recruitment = factories.make_recruitment(company=cls.company_a, title="Post")
        recruitment.recruitment_managers.add(cls.manager)
        candidate = factories.make_candidate(
            recruitment=recruitment, email="zed@test.horilla", name="Applicant Zed"
        )
        ticket_type = TicketType.objects.create(
            title="Query", type="complaint", prefix="QRY"
        )

        def records(owner):
            owner = type(owner).objects.get(pk=owner.pk)  # with the stored badge id
            contract = factories.make_contract(
                employee=owner, start_date=DAY, name=f"Deal {owner.pk}"
            )
            payslip = factories.make_payslip(
                employee=owner,
                start_date=DAY,
                end_date=DAY + datetime.timedelta(days=30),
            )
            ticket = Ticket.objects.bulk_create(
                [
                    Ticket(
                        title=f"Complaint {owner.pk}",
                        employee_id=owner,
                        ticket_type=ticket_type,
                        description="x",
                        priority="low",
                        assigning_type="individual",
                        raised_on=str(cls.hr.pk),
                        deadline=DAY,
                        status="new",
                    )
                ]
            )[0]
            ticket = Ticket.objects.get(title=ticket.title)
            return {
                "employee": (
                    f"/employee/employee-view/{owner.pk}/",
                    str(owner).strip(),
                ),
                "contract": (
                    f"/payroll/update-contract/{contract.pk}/",
                    contract.contract_name,
                ),
                "payslip": (f"/payroll/view-payslip/{payslip.pk}/", "Payslip for"),
                "ticket": (f"/helpdesk/ticket-detail/{ticket.pk}/", ticket.title),
            }

        cls.own = records(cls.employee)
        cls.reports = records(cls.report)
        cls.colleagues = records(cls.colleague)
        # the names of colleagues are in the directory that everybody has
        cls.colleague_page = cls.colleagues.pop("employee")
        cls.candidate = (
            f"/recruitment/candidate-view/{candidate.pk}/",
            candidate.name,
        )
        faq = FAQCategory.objects.create(title="Office hours", description="x")
        cls.faq = (f"/helpdesk/faq-view/{faq.pk}/", faq.title)

    def named(self, persona, pages):
        """The keys of ``pages`` whose record the crumb names for ``persona``."""
        client = self.client_as(persona)
        names = set()
        for key, (path, name) in pages.items():
            response = client.get("/breadcrumbs-fragment/", {"path": path})
            self.assertEqual(response.status_code, 200)
            if name in response.content.decode():
                names.add(key)
        return names

    def test_a_colleagues_records_are_not_named(self):
        pages = {**self.colleagues, "candidate": self.candidate}
        self.assertEqual(self.named("employee", pages), set())
        self.assertEqual(self.named("other_company_employee", pages), set())
        self.assertEqual(
            self.named("manager_of_one", self.colleagues), set(), "not their report"
        )

    def test_people_see_the_names_of_the_records_they_may_open(self):
        self.assertEqual(self.named("employee", self.own), set(self.own))
        self.assertEqual(
            self.named("manager_of_one", {**self.reports, "candidate": self.candidate}),
            {"employee", "ticket", "candidate"},
        )
        self.assertEqual(
            self.named("superuser", {**self.colleagues, "candidate": self.candidate}),
            {*self.colleagues, "candidate"},
        )
        shared = {"faq": self.faq, "colleague": self.colleague_page}
        self.assertEqual(self.named("employee", shared), set(shared))
        self.assertEqual(self.named("other_company_employee", shared), {"faq"})

    def test_the_permission_of_the_model_shows_its_names_only(self):
        self.employee_user.user_permissions.add(
            Permission.objects.get(codename="view_payslip"),
            Permission.objects.get(codename="change_contract"),
        )
        self.assertEqual(
            self.named("employee", self.colleagues), {"payslip", "contract"}
        )

    def test_a_refused_and_a_missing_record_look_the_same(self):
        client = self.client_as("employee")

        def crumbs(path):
            response = client.get("/breadcrumbs-fragment/", {"path": path})
            return [crumb["name"] for crumb in response.context["breadcrumbs"]]

        path = self.colleagues["ticket"][0]
        pk = path.rstrip("/").rsplit("/", 1)[-1]
        self.assertEqual(crumbs(path), crumbs(path.replace(pk, "999999")))
        self.assertEqual(crumbs(path)[-1], "Ticket")

    def test_a_page_that_refuses_the_record_does_not_name_it(self):
        path, name = self.colleagues["payslip"]
        response = self.client_as("employee").get(path)
        self.assertNotIn(name, response.content.decode())
