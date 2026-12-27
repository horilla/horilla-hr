"""
The files of the area: the survey export follows the export access setting, and
no name runs as a formula in the roster template.
"""

import io
from datetime import date, timedelta

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from base.models import DefaultExportPermission, Roster
from employee.models import Employee
from horilla.testkit.factories import make_shift
from horilla.tests.security.test_release_b2_people_records import PeopleCase
from surveys.models import Survey


class SurveyExportTests(PeopleCase):
    def setUp(self):
        super().setUp()
        self.survey = Survey.objects.create(title="Pulse", company_id=self.company_a)
        self.survey.managers.add(self.manager)
        self.give("hr_manager", "surveys.view_survey", "surveys.view_surveyresponse")

    def switch(self, on):
        DefaultExportPermission.objects.all().delete()
        for company in (None, self.company_a):
            DefaultExportPermission.objects.create(company_id=company, is_enabled=on)

    def export(self, persona):
        response = self.client_as(persona).get(
            reverse("survey-export", args=[self.survey.pk])
        )
        return response.headers.get("Content-Type", "").startswith("text/csv")

    def results_offer_the_export(self, persona):
        return reverse("survey-export", args=[self.survey.pk]) in self.body(
            self.client_as(persona),
            reverse("survey-results-tab", args=[self.survey.pk]),
        )

    def test_with_export_access_on(self):
        self.switch(True)
        for persona in ("hr_manager", "manager_of_one", "superuser"):
            with self.subTest(persona=persona):
                self.assertTrue(self.export(persona))
                self.assertTrue(self.results_offer_the_export(persona))
        self.assertFalse(self.export("employee"))

    def test_with_export_access_off(self):
        self.switch(False)
        for persona in ("hr_manager", "manager_of_one"):
            with self.subTest(persona=persona):
                self.assertFalse(self.export(persona))
                self.assertFalse(self.results_offer_the_export(persona))
        self.assertTrue(self.export("superuser"))
        self.give("hr_manager", "surveys.export_survey")
        self.assertTrue(self.export("hr_manager"))
        self.assertTrue(self.results_offer_the_export("hr_manager"))


class RosterTemplateTests(PeopleCase):
    NAME = '=HYPERLINK("x","y")'

    def setUp(self):
        super().setUp()
        self.day = date.today() + timedelta(days=1)
        self.shift = make_shift("=Night")
        Employee.objects.filter(pk=self.report.pk).update(employee_first_name=self.NAME)

    def template(self):
        response = self.client_as("superuser").get(
            reverse("roster-template-download"),
            {"start_date": self.day.isoformat(), "end_date": self.day.isoformat()},
        )
        return openpyxl.load_workbook(io.BytesIO(response.content))

    def test_no_name_is_a_formula(self):
        book = self.template()
        cells = [cell for sheet in book for row in sheet.iter_rows() for cell in row]
        self.assertEqual([c.value for c in cells if c.data_type == "f"], [])
        values = [str(cell.value) for cell in cells]
        self.assertTrue(any(value.startswith("'" + self.NAME) for value in values))
        self.assertIn("'=Night", values)
        rule = book["Roster"].data_validations.dataValidation[0]
        self.assertIn("'=Night", rule.formula1)

    def test_the_filled_template_is_imported(self):
        for text in ("'=Night", "=Night"):
            with self.subTest(text=text):
                Roster.objects.all().delete()
                book = self.template()
                sheet = book["Roster"]
                row = next(
                    row
                    for row in range(2, sheet.max_row + 1)
                    if sheet.cell(row, 2).value == self.report.pk
                )
                cell = sheet.cell(row, 3)
                cell.value = text
                cell.data_type = "s"
                buffer = io.BytesIO()
                book.save(buffer)
                self.client_as("superuser").post(
                    reverse("roster-import"),
                    {"file": SimpleUploadedFile("roster.xlsx", buffer.getvalue())},
                    **self.HTMX,
                )
                entry = Roster.objects.get(employee=self.report, date=self.day)
                self.assertEqual(entry.shift, self.shift)
