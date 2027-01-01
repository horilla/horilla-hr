"""User text that reaches a page, a script or a mail (2.5.2, stream E).

Findings ATT-S03, DATA-04, FW-06, PMS-33, REC-08, REC-25, BASE-12 and FW-10, plus
the ``|safe`` / ``mark_safe`` triage. Each test states the secure behaviour: user
text is shown as text, never run as markup or as a template, and the people who
are meant to use the feature still can.
"""

import json
import re
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.template import Context, Template
from django.template.loader import render_to_string
from django.urls import reverse

from horilla.tests.security.base import SecurityProofCase

ROOT = Path(settings.BASE_DIR)
PAYLOAD = '"><img src=x onerror=alert(1)>'


def template_files():
    for path in ROOT.rglob("*.html"):
        parts = path.relative_to(ROOT).parts
        if parts[0] in ("static", "media", "node_modules", "venv", ".venv"):
            continue
        yield path


class ScriptContextTemplateTests(SecurityProofCase):
    """FW-06 and the |safe triage: data printed into a script is encoded."""

    def test_fw06_active_target_is_a_quoted_escaped_string(self):
        offenders = [
            str(p.relative_to(ROOT))
            for p in template_files()
            if re.search(r"active_target\s*\|\s*safe", p.read_text(errors="ignore"))
        ]
        self.assertEqual(offenders, [])

    def test_fw06_rendered_tab_script_does_not_run_a_stored_target(self):
        payload = '"); alert(document.cookie); ("'
        html = render_to_string(
            "generic/horilla_tabs.html",
            {"active_target": payload, "view_id": "v1", "tabs": []},
            request=self.client_as("employee").get("/").wsgi_request,
        )
        self.assertNotIn(payload, html)

    def test_triage_no_user_value_is_printed_with_safe_in_a_script(self):
        banned = (
            "last_filter|safe",
            "hlv_selected_ids|safe",
            "instance_ids|safe",
            "initial|safe",
            "initial_value|safe",
            "chart_data|safe",
            "act_datasource|safe",
            "act_datasource| safe",
            "schedule_json|safe",
            "nav_title|safe",
            "get_item:field_tuple.0|safe",
            "to_json|safe",
        )
        offenders = []
        for path in template_files():
            text = path.read_text(errors="ignore")
            for needle in banned:
                if needle in text.replace(" |", "|"):
                    offenders.append(f"{path.relative_to(ROOT)}: {needle}")
        self.assertEqual(offenders, [])

    def test_triage_script_filters_encode_what_ends_a_script(self):
        from horilla_views.templatetags.generic_template_filters import (
            js_json_text,
            js_literal,
        )

        hostile = {"name": "</script><img src=x onerror=alert(1)>", "n": 3}
        printed = js_literal(hostile)
        self.assertNotIn("<", printed)
        self.assertNotIn(">", printed)
        self.assertEqual(json.loads(printed), hostile)
        self.assertNotIn("<", js_json_text(json.dumps(hostile)))
        self.assertEqual(json.loads(js_json_text(json.dumps(hostile))), hostile)
        self.assertEqual(js_literal([1, 2]), "[1, 2]")

    def test_triage_org_chart_data_cannot_close_the_script(self):
        node = {"name": "</script><img src=x onerror=alert(1)>", "children": []}
        # the legacy employee template (the theme's own copy uses json_script)
        source = (ROOT / "employee/templates/organisation_chart/chart.html").read_text()
        html = Template(source).render(Context({"act_datasource": node}))
        self.assertNotIn("</script><img", html)
        self.assertIn("\\u003c/script\\u003e", html)

    def test_triage_biometric_card_details_escape_device_fields(self):
        from biometric.models import BiometricDevices

        device = BiometricDevices(
            name="d",
            machine_type="zk",
            machine_ip="<img src=x onerror=alert(1)>",
            port="1",
        )
        shown = str(device.get_card_details())
        self.assertNotIn("<img", shown)
        self.assertIn("&lt;img", shown)
        self.assertIn('<span class="bio-card__row">', shown)

    def test_triage_recruitment_stage_order_attribute_is_escaped(self):
        from django.template.loader import get_template

        from recruitment.templatetags.recruitmentfilters import to_json

        stage = MagicMock(id=1, stage_type="initial")
        stage.stage = "' hx-on:mouseover='alert(1)' x='"
        # the filter returns plain JSON; the templates must not mark it safe
        self.assertFalse(hasattr(to_json([stage]), "__html__"))
        for name in (
            "pipeline/components/candidate_stage_component.html",
            "pipeline/kanban_components/candidate_kanban_components.html",
        ):
            source = Path(get_template(name).origin.name).read_text()
            self.assertNotIn("to_json|safe", source)


class MonthlySummaryChipTests(SecurityProofCase):
    """ATT-S03: the filter chips are built as text."""

    def test_att_s03_chips_do_not_use_innerhtml_for_filter_values(self):
        source = (
            ROOT
            / "attendance/templates/attendance/monthly_summary/monthly_summary.html"
        ).read_text()
        self.assertNotIn("tag.innerHTML = chip.label", source)
        self.assertIn("createTextNode(chip.label", source)

    def test_att_s03_page_still_loads_for_hr_and_escapes_the_search_value(self):
        response = self.client_as("hr_manager").get(
            reverse("attendance-monthly-summary"), {"search": PAYLOAD}
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(PAYLOAD, response.content.decode())


class ReportTemplateTests(SecurityProofCase):
    """DATA-04: shared pivot layouts."""

    SAVE = "report-templates-save"

    def save(self, persona, **body):
        payload = {
            "report_slug": "employee_report",
            "name": "Headcount",
            "config": {"rows": ["Department"], "cols": [], "aggregatorName": "Count"},
        }
        payload.update(body)
        return self.client_as(persona).post(
            reverse(self.SAVE), json.dumps(payload), content_type="application/json"
        )

    def test_data04_employee_without_report_access_cannot_plant_a_layout(self):
        from report.models import ReportTemplate

        response = self.save("employee", visibility="company")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(ReportTemplate.objects.filter(name="Headcount").exists())

    def test_data04_only_pivot_keys_are_stored_and_returned(self):
        from report.models import ReportTemplate

        hostile = {
            "rows": ["Department"],
            "dataClass": 0,
            "localeStrings": {"computeError": PAYLOAD},
            "renderers": "x",
        }
        response = self.save("hr_manager", config=hostile, visibility="company")
        self.assertEqual(response.status_code, 200)
        stored = ReportTemplate.objects.get(name="Headcount").config
        self.assertEqual(stored, {"rows": ["Department"]})

    def test_data04_a_layout_stored_before_the_fix_is_cleaned_on_read(self):
        from report.models import ReportTemplate

        template = ReportTemplate.objects.create(
            report_slug="employee_report",
            name="Old",
            visibility="company",
            config={"rows": ["a"], "localeStrings": {"computeError": PAYLOAD}},
        )
        url = reverse("report-templates-get", kwargs={"template_id": template.pk})
        body = self.client_as("hr_manager").get(url).json()
        self.assertEqual(body["config"], {"rows": ["a"]})
        # and a user without access to the explorer cannot read it at all
        self.assertEqual(self.client_as("employee").get(url).status_code, 404)

    def test_data04_hr_can_save_list_and_load_a_layout(self):
        response = self.save("hr_manager")
        self.assertEqual(response.status_code, 200)
        listed = self.client_as("hr_manager").get(
            reverse("report-templates-list"), {"report_slug": "employee_report"}
        )
        self.assertEqual([t["name"] for t in listed.json()["templates"]], ["Headcount"])
        self.assertEqual(
            self.client_as("employee")
            .get(reverse("report-templates-list"), {"report_slug": "employee_report"})
            .json()["templates"],
            [],
        )

    def test_data04_explorers_only_apply_the_pivot_keys(self):
        for path in (ROOT / "horilla_theme/templates/report").glob("*_report.html"):
            source = path.read_text()
            if "function applyTemplateConfig" in source:
                self.assertIn("pickPivotTemplateConfig(config)", source, path.name)


class StageRenameTests(SecurityProofCase):
    """REC-08 and REC-25: renaming a pipeline stage needs a stage role."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from horilla.testkit.factories import make_recruitment, make_stage
        from onboarding.models import OnboardingStage

        cls.rec = make_recruitment(company=cls.company_a)
        cls.stage = make_stage(recruitment=cls.rec, stage="Screening")
        cls.on_stage = OnboardingStage.objects.create(
            stage_title="Docs", recruitment_id=cls.rec, sequence=1
        )

    def rename(self, persona, url_name, pk, title):
        return self.client_as(persona).post(
            reverse(url_name, kwargs={"stage_id": pk}), {"stage": title}, **self.HTMX
        )

    def test_rec08_an_employee_cannot_rename_a_recruitment_stage(self):
        response = self.rename("employee", "stage-title-update", self.stage.pk, "x")
        self.assertEqual(response.status_code, 403)
        self.stage.refresh_from_db()
        self.assertEqual(self.stage.stage, "Screening")

    def test_rec08_stage_manager_recruitment_manager_and_hr_still_can(self):
        for persona, setup in (
            ("manager_of_one", lambda: self.stage.stage_managers.add(self.manager)),
            ("colleague", lambda: self.rec.recruitment_managers.add(self.colleague)),
            ("hr_manager", lambda: None),
        ):
            setup()
            title = f"By {persona}"[:50]
            response = self.rename(persona, "stage-title-update", self.stage.pk, title)
            self.assertEqual(response.status_code, 200, persona)
            self.stage.refresh_from_db()
            self.assertEqual(self.stage.stage, title)

    def test_rec25_an_employee_cannot_rename_an_onboarding_stage(self):
        response = self.rename("employee", "stage-name-update", self.on_stage.pk, "x")
        self.assertEqual(response.status_code, 403)
        self.on_stage.refresh_from_db()
        self.assertEqual(self.on_stage.stage_title, "Docs")

    def test_rec25_stage_manager_and_hr_still_can(self):
        self.on_stage.employee_id.add(self.manager)
        for persona in ("manager_of_one", "hr_manager"):
            title = f"By {persona}"
            response = self.rename(
                persona, "stage-name-update", self.on_stage.pk, title
            )
            self.assertEqual(response.status_code, 200, persona)
            self.on_stage.refresh_from_db()
            self.assertEqual(self.on_stage.stage_title, title)

    def test_rec25_dashboard_builds_task_rows_with_escaped_text(self):
        source = (ROOT / "onboarding/templates/onboarding/dashboard.html").read_text()
        self.assertIn("escHtml(t.title)", source)
        self.assertIn("escHtml(t.stage)", source)
        self.assertNotIn("${t.title}", source)


class TemplateEngineTextTests(SecurityProofCase):
    """BASE-12 and FW-10: record text is never compiled, secrets are never read."""

    SECRET_PATHS = (
        "{{ instance.google_credential.refresh_token }}",
        "{{ instance.google_credential.client_secret }}",
        "{% for d in c.biometricdevices_set.all %}{{ d.bio_password }}{% endfor %}",
        "{% for w in c.whatsappcredientials_set.all %}{{ w.meta_token }}{% endfor %}",
        "{{ instance.portal_password }}",
        "{{ d.api_secret }}",
        "{{ d.zk_password }}",
        "{% for d in c.anything.values %}{{ d }}{% endfor %}",
        "{% for d in c.anything.values_list %}{{ d }}{% endfor %}",
    )

    def test_base12_compound_secret_names_and_dump_methods_are_refused(self):
        from base.mail_text import render_mail_text

        records = {"instance": self.employee, "c": self.company_a}
        for body in self.SECRET_PATHS:
            self.assertEqual(render_mail_text(body, records), "", body)

    def test_base12_ordinary_placeholders_survive(self):
        from base.mail_text import render_mail_text

        body = "Hi {{ instance.get_full_name }}, welcome to {{ instance.get_company }}"
        self.assertEqual(
            render_mail_text(body, {"instance": self.employee}),
            f"Hi {self.employee.get_full_name()}, welcome to {self.company_a}",
        )

    def _automation(self, details):
        automation = MagicMock()
        automation.mail_template = None
        automation.mail_details = details
        automation.mail_to = repr(["employee_id__get_mail"])
        automation.model = "leave.models.LeaveRequest"
        automation.title = "Hello"
        automation.delivery_channel = "email"
        automation.method_title = "probe"
        automation.template_attachments.all.return_value = []
        automation.also_sent_to.select_related.return_value.all.return_value = []
        return automation

    def _send(self, description):
        from horilla.testkit.factories import make_leave_request, make_leave_type
        from horilla_automations import signals

        leave = make_leave_request(
            employee=self.employee,
            leave_type=make_leave_type("Casual Probe"),
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 2),
        )
        type(leave).objects.filter(pk=leave.pk).update(description=description)
        request = MagicMock()
        request.user = self.employee_user
        sent = []
        with patch.object(
            signals,
            "EmailMessage",
            side_effect=lambda **kw: sent.append(kw) or MagicMock(),
        ), patch.object(signals, "threading"), patch.object(signals, "notify"):
            signals.send_mail(request, self._automation("description"), leave)
        return sent

    def test_fw10_record_text_is_not_compiled_as_a_template(self):
        sent = self._send(
            "{% for e in model_instance.employee_id.employee_work_info.company_id.employee_set.all %}x{% endfor %}"
            "{{ model_instance.employee_id.get_full_name }}"
        )
        self.assertEqual(len(sent), 1)
        body = sent[0]["body"]
        self.assertNotIn(self.employee.get_full_name(), body)
        self.assertNotIn("{%", body)
        self.assertNotIn("{{", body)

    def test_fw10_rich_text_in_a_record_field_is_kept_but_cleaned(self):
        sent = self._send('<p>Hello <b>team</b></p><img src=x onerror="alert(1)">')
        body = sent[0]["body"]
        self.assertIn("<p>Hello <b>team</b></p>", body)
        self.assertNotIn("onerror", body)
