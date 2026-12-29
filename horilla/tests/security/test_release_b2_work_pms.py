"""Performance: anonymous feedback, company-wide setup records, reviews and key results."""

from __future__ import annotations

import datetime

from django.contrib.auth.models import Permission
from django.urls import reverse

from horilla.tests.security.test_records_and_api import TODAY
from horilla.tests.security.test_records_and_api import PmsCase as _PmsCase
from horilla.tests.security.test_records_and_api import api_client

LATER = TODAY + datetime.timedelta(days=20)


class WorkPmsCase(_PmsCase):
    def post(self, persona, name, data=None, **kwargs):
        return self.client_as(persona).post(
            reverse(name, kwargs=kwargs), data or {}, **self.HTMX
        )

    def grant(self, persona, *codenames):
        self.users[persona].user_permissions.add(
            *Permission.objects.filter(
                codename__in=codenames, content_type__app_label="pms"
            )
        )

    def exists(self, obj):
        return type(obj).objects.filter(pk=obj.pk).exists()

    def key_result(self, title="Fewer returns", **extra):
        from pms.models import KeyResult

        data = {"description": "kr", "progress_type": "%", "target_value": 80}
        data.update(extra)
        return KeyResult.objects.create(title=title, duration=30, **data)

    def employee_key_result(self, objective, key_result=None):
        from pms.models import EmployeeKeyResult

        return EmployeeKeyResult.objects.create(
            employee_objective_id=objective,
            key_result_id=key_result or self.key_result(),
            progress_type="%",
            start_value=0,
            current_value=40,
            target_value=80,
            start_date=TODAY,
            end_date=LATER,
        )


class ParentListTests(WorkPmsCase):
    """The lists behind the tabs keep to the records of the user on their own address too."""

    def test_feedback_list(self):
        self.feedback()
        url = reverse("feedback-list-page")
        self.assertHides(self.get("employee", url), "H1 review")
        for persona in ("colleague", "manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertShows(self.get(persona, url), "H1 review")

    def test_objective_list(self):
        self.objective()
        url = reverse("list-objectives-view")
        self.assertHides(self.get("employee", url), "Q1 revenue")
        for persona in ("colleague", "manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertShows(self.get(persona, url), "Q1 revenue")

    def test_own_answers_page_names_only_reviews_of_the_user(self):
        feedback, _question = self.feedback()
        url = reverse("feedback-answer-view", kwargs={"id": feedback.pk})
        self.assertHides(self.get("employee", url), "H1 review")
        self.assertEqual(self.get("colleague", url).status_code, 200)

    def test_tab_counts_and_lists_still_match(self):
        self.feedback()
        self.assertShows(
            self.get("colleague", reverse("self-feedback-tab")), "H1 review"
        )
        self.assertShows(
            self.get("manager_of_one", reverse("requested-feedback-tab")), "H1 review"
        )


class AnonymousFeedbackTests(WorkPmsCase):
    """``colleague`` wrote it about ``report``."""

    def setUp(self):
        super().setUp()
        from pms.models import AnonymousFeedback

        self.author_ref = "7770001"
        user = self.users["colleague"]
        self.note = AnonymousFeedback.objects.create(
            feedback_subject="Loud calls",
            based_on="employee",
            employee_id=self.report,
            feedback_description="Please use a room",
            anonymous_feedback_id=str(user.pk),
        )
        self.tab = reverse("anonymous-feedback-tab")

    def test_recipient_context_has_no_author(self):
        response = self.get("report", self.tab)
        self.assertShows(response, "Loud calls")
        self.assertNotIn("created_user", response.context)

    def test_recipient_cannot_find_the_author_with_a_filter(self):
        """A filter on the author does nothing: right and wrong guess look the same."""
        author = self.users["colleague"].pk
        for guess in (author, 999999):
            with self.subTest(guess=guess):
                url = f"{self.tab}?anonymous_feedback_id={guess}"
                self.assertShows(self.get("report", url), "Loud calls")
                response = api_client(self.users["report"]).get(
                    f"/api/pms/anonymous-feedback/?anonymous_feedback_id={guess}"
                )
                self.assertIn("Loud calls", response.content.decode())

    def test_filter_form_has_no_author(self):
        from pms.filters import AnonymousFeedbackFilter, AnonymousFilter

        for filter_class in (AnonymousFilter, AnonymousFeedbackFilter):
            self.assertNotIn("anonymous_feedback_id", filter_class.base_filters)

    def test_author_finds_the_own_feedback(self):
        self.assertShows(self.get("colleague", self.tab), "Loud calls")

    def test_others_do_not_see_it(self):
        self.assertHides(self.get("employee", self.tab), "Loud calls")

    def test_the_list_needs_the_permission_of_anonymous_feedback(self):
        self.grant("payroll_manager", "view_feedback")
        self.assertHides(self.get("payroll_manager", self.tab), "Loud calls")
        self.grant("payroll_manager", "view_anonymousfeedback")
        self.assertShows(self.get("payroll_manager", self.tab), "Loud calls")

    def test_old_search_page_needs_the_permission_too(self):
        url = reverse("feedback-list-search")
        self.grant("payroll_manager", "view_feedback")
        response = self.get("payroll_manager", url)
        self.assertNotIn(self.note, response.context["anonymous_feedback"])
        response = self.get("report", url)
        self.assertIn(self.note, response.context["anonymous_feedback"])

    def test_archiving_follows_the_rule(self):
        self.post("report", "archive-anonymous-feedback", obj_id=self.note.pk)
        self.note.refresh_from_db()
        self.assertFalse(self.note.archive)
        for persona, state in (("colleague", True), ("hr_manager", False)):
            with self.subTest(persona=persona):
                self.post(persona, "archive-anonymous-feedback", obj_id=self.note.pk)
                self.note.refresh_from_db()
                self.assertEqual(self.note.archive, state)

    def test_edit_by_somebody_else_keeps_the_author(self):
        form = self.get(
            "hr_manager",
            reverse("edit-anonymous-feedback", kwargs={"pk": self.note.pk}),
        )
        self.assertHides(form, "anonymous_feedback_id")
        self.post(
            "hr_manager",
            "edit-anonymous-feedback",
            {
                "feedback_subject": "Loud calls again",
                "based_on": "employee",
                "employee_id": self.report.pk,
                "feedback_description": "x",
                "anonymous_feedback_id": self.users["hr_manager"].pk,
            },
            pk=self.note.pk,
        )
        self.note.refresh_from_db()
        self.assertEqual(self.note.feedback_subject, "Loud calls again")
        self.assertEqual(
            self.note.anonymous_feedback_id, str(self.users["colleague"].pk)
        )


class FeedbackArchiveTests(WorkPmsCase):
    def test_archive_follows_the_people_of_the_review(self):
        from employee.models import EmployeeWorkInformation

        feedback, _question = self.feedback()
        # payroll_manager manages somebody, but nobody of this review
        EmployeeWorkInformation.objects.filter(employee_id=self.employee).update(
            reporting_manager_id=self.payroll
        )
        for persona, archived in (
            ("payroll_manager", False),
            ("manager_of_one", True),
        ):
            with self.subTest(persona=persona):
                self.post(persona, "feedback-archive", id=feedback.pk)
                feedback.refresh_from_db()
                self.assertEqual(bool(feedback.archive), archived)


class SetupRecordTests(WorkPmsCase):
    """Periods, key results, question templates and questions belong to the company."""

    def setUp(self):
        super().setUp()
        from pms.models import Period, Question, QuestionTemplate

        self.period = Period.objects.create(
            period_name="Spring", start_date=TODAY, end_date=LATER
        )
        self.kr = self.key_result()
        self.template = QuestionTemplate.objects.create(question_template="Growth talk")
        self.question = Question.objects.create(
            question="What went well?", question_type="1", template_id=self.template
        )
        self.other_kr = self.key_result("Other result")
        # Without a company they would belong to every company.
        for record in (self.period, self.template):
            record.company_id.set([self.company_a])
        for record in (self.kr, self.other_kr):
            type(record)._base_manager.filter(pk=record.pk).update(
                company_id=self.company_a
            )

    def edits(self):
        """name -> (route, kwargs, data, record, field)"""
        return {
            "period": (
                "period-update",
                {"pk": self.period.pk},
                {
                    "period_name": "Changed",
                    "start_date": TODAY.isoformat(),
                    "end_date": LATER.isoformat(),
                    "company_id": [self.company_a.pk],
                },
                self.period,
                "period_name",
            ),
            "key result": (
                "update-key-result",
                {"pk": self.kr.pk},
                {
                    "title": "Changed",
                    "description": "d",
                    "progress_type": "%",
                    "target_value": 50,
                    "duration": 10,
                },
                self.kr,
                "title",
            ),
            "template": (
                "question-template-update",
                {"pk": self.template.pk},
                {
                    "question_template": "Changed",
                    "company_id": [self.company_a.pk],
                },
                self.template,
                "question_template",
            ),
            "question form": (
                "question-form-update",
                {"pk": self.question.pk},
                {"question": "Changed", "question_type": "1"},
                self.question,
                "question",
            ),
            "question": (
                "question-update",
                {"temp_id": self.template.pk, "q_id": self.question.pk},
                {"question": "Changed", "question_type": "1"},
                self.question,
                "question",
            ),
        }

    def changed(self, persona, edit):
        route, kwargs, data, record, field = edit
        old = getattr(record, field)
        self.post(persona, route, data, **kwargs)
        record.refresh_from_db()
        done = getattr(record, field) == "Changed"
        type(record).objects.filter(pk=record.pk).update(**{field: old})
        record.refresh_from_db()
        return done

    def test_a_change_needs_the_permission(self):
        for name, edit in self.edits().items():
            with self.subTest(name):
                self.assertFalse(self.changed("manager_of_one", edit))
                self.assertTrue(self.changed("hr_manager", edit))

    def test_the_edit_form_needs_the_permission(self):
        for name, (route, kwargs, _data, record, field) in self.edits().items():
            if name == "question":
                continue  # this route takes only a post
            with self.subTest(name):
                url = reverse(route, kwargs=kwargs)
                self.assertHides(
                    self.get("manager_of_one", url), str(getattr(record, field))
                )
                self.assertShows(
                    self.get("hr_manager", url), str(getattr(record, field))
                )

    def test_a_deletion_needs_the_permission(self):
        for route, kwarg, record in (
            ("question-delete", "id", self.question),
            ("question-template-delete", "template_id", self.template),
            ("period-delete", "period_id", self.period),
            ("key-result-delete", "key_id", self.kr),
            ("delete-key-result", "obj_id", self.other_kr),
        ):
            with self.subTest(route):
                self.post("manager_of_one", route, **{kwarg: record.pk})
                self.assertTrue(self.exists(record))
                self.post("hr_manager", route, **{kwarg: record.pk})
                self.assertFalse(self.exists(record))

    def test_key_result_deletion_asks_for_its_own_permission(self):
        self.grant("payroll_manager", "delete_keyresult")
        self.post("payroll_manager", "key-result-delete", key_id=self.kr.pk)
        self.assertFalse(self.exists(self.kr))

    def test_questions_of_a_template_in_use_stay(self):
        feedback, question = self.feedback()
        del feedback
        data = {"question": "Changed", "question_type": "1"}
        for route, kwargs in (
            ("question-form-update", {"pk": question.pk}),
            (
                "question-update",
                {"temp_id": question.template_id_id, "q_id": question.pk},
            ),
        ):
            with self.subTest(route):
                self.post("hr_manager", route, data, **kwargs)
                question.refresh_from_db()
                self.assertEqual(question.question, "How did it go?")
        self.post("hr_manager", "question-delete", id=question.pk)
        self.assertTrue(self.exists(question))

    def test_the_question_belongs_to_the_named_template(self):
        from pms.models import QuestionTemplate

        other = QuestionTemplate.objects.create(question_template="Other")
        self.post(
            "hr_manager",
            "question-update",
            {"question": "Changed", "question_type": "1"},
            temp_id=other.pk,
            q_id=self.question.pk,
        )
        self.question.refresh_from_db()
        self.assertEqual(self.question.question, "What went well?")

    def test_a_manager_still_creates_and_uses_them(self):
        from pms.models import KeyResult, Period, Question, QuestionTemplate

        self.post(
            "manager_of_one",
            "period-create",
            {
                "period_name": "Summer",
                "start_date": TODAY.isoformat(),
                "end_date": LATER.isoformat(),
                "company_id": [self.company_a.pk],
            },
        )
        self.assertTrue(Period.objects.filter(period_name="Summer").exists())
        self.post(
            "manager_of_one",
            "create-key-result",
            {
                "title": "More calls",
                "description": "d",
                "progress_type": "#",
                "target_value": 50,
                "duration": 10,
            },
        )
        self.assertTrue(KeyResult.objects.filter(title="More calls").exists())
        self.post(
            "manager_of_one",
            "question-template-creation",
            {"question_template": "Team talk", "company_id": [self.company_a.pk]},
        )
        template = QuestionTemplate.objects.get(question_template="Team talk")
        self.post(
            "manager_of_one",
            "question-form-create",
            {"question": "Any plans?", "question_type": "1"},
            template_id=template.pk,
        )
        self.assertTrue(Question.objects.filter(question="Any plans?").exists())
        for route, text in (
            ("period-hx-view", "Spring"),
            ("filter-key-result", "Fewer returns"),
            ("question-template-hx-view", "Growth talk"),
        ):
            with self.subTest(route):
                self.assertShows(self.get("manager_of_one", reverse(route)), text)

    def test_the_buttons_follow_the_permission(self):
        for route, urls in (
            (
                reverse("period-hx-view"),
                (
                    reverse("period-update", kwargs={"pk": self.period.pk}),
                    reverse("period-delete", kwargs={"period_id": self.period.pk}),
                ),
            ),
            (
                reverse("filter-key-result"),
                (
                    reverse("update-key-result", kwargs={"pk": self.kr.pk}),
                    reverse("delete-key-result", kwargs={"obj_id": self.kr.pk}),
                    reverse("archive-key-result", kwargs={"pk": self.kr.pk}),
                ),
            ),
            (
                reverse("key-result-detail-view", kwargs={"pk": self.kr.pk}),
                (
                    reverse("update-key-result", kwargs={"pk": self.kr.pk}),
                    reverse("key-result-delete", kwargs={"key_id": self.kr.pk}),
                ),
            ),
            (
                reverse("question-template-hx-view"),
                (
                    reverse(
                        "question-template-update", kwargs={"pk": self.template.pk}
                    ),
                    reverse(
                        "question-template-delete",
                        kwargs={"template_id": self.template.pk},
                    ),
                ),
            ),
            (
                reverse("question-list-view", kwargs={"template_id": self.template.pk}),
                (
                    reverse("question-form-update", kwargs={"pk": self.question.pk}),
                    reverse("question-delete", kwargs={"id": self.question.pk}),
                ),
            ),
        ):
            manager = self.get("manager_of_one", route).content.decode()
            hr = self.get("hr_manager", route).content.decode()
            for url in urls:
                with self.subTest(route=route, url=url):
                    self.assertNotIn(url, manager)
                    self.assertIn(url, hr)

    def test_the_question_page_needs_the_view_rule(self):
        url = reverse("question-view", kwargs={"id": self.template.pk})
        self.assertHides(self.get("employee", url), "What went well?")
        self.assertHides(self.get("employee", url), "Growth talk")

    def test_api_details_need_the_permission(self):
        from pms.models import BonusPointSetting, QuestionOptions

        option = QuestionOptions.objects.create(
            question_id=self.question, option_a="Yes"
        )
        paths = [
            f"period/{self.period.pk}/",
            f"key-result/{self.kr.pk}/",
            f"question-template/{self.template.pk}/",
            f"question/{self.question.pk}/",
            f"question-options/{option.pk}/",
        ]
        setting = BonusPointSetting.objects.first()
        if setting is not None:
            paths.append(f"bonus-point-setting/{setting.pk}/")
        for path in paths:
            with self.subTest(path):
                url = f"/api/pms/{path}"
                self.assertEqual(
                    api_client(self.users["employee"]).get(url).status_code, 404
                )
                self.assertEqual(
                    api_client(self.users["hr_manager"]).get(url).status_code, 200
                )

    def test_api_key_result_of_the_own_objective_is_readable(self):
        _obj, emp_obj, _comment = self.objective()
        self.employee_key_result(emp_obj, self.kr)
        url = f"/api/pms/key-result/{self.kr.pk}/"
        for persona, status in (
            ("colleague", 200),
            ("manager_of_one", 200),
            ("employee", 404),
        ):
            with self.subTest(persona=persona):
                response = api_client(self.users[persona]).get(url)
                self.assertEqual(response.status_code, status)


class EmployeeKeyResultTests(WorkPmsCase):
    """``manager_of_one`` manages the objective of ``colleague`` but not the second one."""

    def setUp(self):
        super().setUp()
        from pms.models import EmployeeObjective, Objective

        _obj, self.own, _comment = self.objective()
        foreign = Objective.objects.create(
            title="Board plan", description="d", duration=30
        )
        foreign.managers.add(self.hr)
        self.foreign = EmployeeObjective.objects.create(
            objective_id=foreign,
            employee_id=self.employee,
            start_date=TODAY,
            end_date=LATER,
        )
        self.kr = self.key_result()

    def data(self, **extra):
        data = {
            "key_result_id": self.kr.pk,
            "start_value": 0,
            "current_value": 0,
            "target_value": 80,
            "start_date": TODAY.isoformat(),
            "end_date": LATER.isoformat(),
        }
        data.update(extra)
        return data

    def test_a_new_key_result_goes_to_the_objective_of_the_address(self):
        self.post(
            "manager_of_one",
            "employee-key-result-creation",
            self.data(employee_objective_id=self.foreign.pk),
            emp_obj_id=self.own.pk,
        )
        self.assertFalse(self.foreign.employee_key_result.exists())
        self.assertEqual(self.own.employee_key_result.count(), 1)

    def test_an_edit_does_not_move_the_key_result(self):
        item = self.employee_key_result(self.own, self.kr)
        self.post(
            "manager_of_one",
            "employee-key-result-update",
            self.data(employee_objective_id=self.foreign.pk, target_value=70),
            pk=item.pk,
        )
        item.refresh_from_db()
        self.assertEqual(item.employee_objective_id, self.own)
        self.assertEqual(item.target_value, 70)

    def test_old_forms_need_the_objective_too(self):
        from pms.models import EmployeeKeyResult

        data = self.data(
            key_result="Made up",
            key_result_description="d",
            progress_type="%",
            progress_percentage=0,
        )
        for route, kwargs in (
            (
                "key-result-creation",
                {"obj_id": str(self.foreign.pk), "obj_type": "individual"},
            ),
            (
                "key-result-creation",
                {"obj_id": f"[{self.foreign.pk}]", "obj_type": "multiple"},
            ),
            ("key-result-creation-htmx", {"id": self.foreign.pk}),
        ):
            with self.subTest(route=route, kwargs=kwargs):
                response = self.post("manager_of_one", route, data, **kwargs)
                self.assertLess(response.status_code, 500)
                self.assertFalse(self.foreign.employee_key_result.exists())
        self.post("hr_manager", "key-result-creation-htmx", data, id=self.foreign.pk)
        self.assertTrue(
            EmployeeKeyResult.objects.filter(
                employee_objective_id=self.foreign
            ).exists()
        )

    def create_for(self, persona, named, kind="multiple"):
        from pms.models import EmployeeKeyResult

        before = EmployeeKeyResult.objects.count()
        response = self.post(
            persona,
            "key-result-creation",
            self.data(
                key_result="Made up",
                key_result_description="d",
                progress_type="%",
                progress_percentage=0,
            ),
            obj_id=named,
            obj_type=kind,
        )
        self.assertLess(response.status_code, 500)
        return EmployeeKeyResult.objects.count() - before

    def test_every_objective_named_in_the_list_is_checked(self):
        from pms.models import EmployeeObjective

        def assign(objective, employee, **kwargs):
            return EmployeeObjective.objects.create(
                objective_id=objective,
                employee_id=employee,
                start_date=TODAY,
                end_date=LATER,
                **kwargs,
            ).pk

        own = assign(self.own.objective_id, self.report)
        foreign = assign(self.foreign.objective_id, self.hr)
        # ``true`` stands for the number 1 when it reaches the database.
        EmployeeObjective.objects.filter(pk=1).delete()
        assign(self.foreign.objective_id, self.payroll, pk=1)
        for named in (
            f"[{own}, {foreign}]",
            f"[{own}, {foreign}.0]",
            f'[{own}, "{foreign}.0"]',
            f"[{own}, true]",
            f"[{foreign}.0, true]",
            "[true]",
            f"[[{foreign}]]",
            f"[{own}, 99999]",
            "[]",
            "{}",
            "null",
            "abc",
            str(foreign),
        ):
            with self.subTest(named=named):
                self.assertEqual(self.create_for("manager_of_one", named), 0)
        for named in ("true", f"{foreign}.0", f"[{foreign}]", "abc"):
            with self.subTest(named=named, kind="individual"):
                self.assertEqual(
                    self.create_for("manager_of_one", named, "individual"), 0
                )

    def test_objectives_of_the_own_team_get_their_key_result(self):
        from pms.models import EmployeeObjective

        second = EmployeeObjective.objects.create(
            objective_id=self.own.objective_id,
            employee_id=self.report,
            start_date=TODAY,
            end_date=LATER,
        )
        own = self.own.pk
        self.assertEqual(
            self.create_for("manager_of_one", f"[{own}, {second.pk}, {own}]"), 2
        )
        self.assertEqual(self.own.employee_key_result.count(), 1)
        self.assertEqual(second.employee_key_result.count(), 1)
        self.assertEqual(self.create_for("manager_of_one", str(own), "individual"), 1)

    def test_an_employee_objective_is_not_moved_to_a_foreign_objective(self):
        from employee.models import EmployeeWorkInformation

        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            reporting_manager_id=self.manager
        )
        self.post(
            "manager_of_one",
            "update-employee-objective",
            {
                "employee_id": self.colleague.pk,
                "objective_id": self.foreign.objective_id_id,
                "start_date": TODAY.isoformat(),
                "end_date": LATER.isoformat(),
                "status": "On Track",
            },
            pk=self.own.pk,
        )
        before = self.own.objective_id_id
        self.own.refresh_from_db()
        self.assertEqual(self.own.objective_id_id, before)

    def test_refused_value_update_tells_nothing(self):
        item = self.employee_key_result(self.foreign, self.kr)
        body = {"emp_key_result_id": item.pk, "current_value": 60}
        response = self.post("manager_of_one", "key-result-current-value-update", body)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("progress", response.content.decode())
        item.refresh_from_db()
        self.assertEqual(item.current_value, 40)
        response = self.post("hr_manager", "key-result-current-value-update", body)
        self.assertEqual(response.status_code, 200)
        self.assertIn("kr_progress", response.json())
        item.refresh_from_db()
        self.assertEqual(item.current_value, 60)

    def test_value_update_takes_only_numbers(self):
        item = self.employee_key_result(self.own, self.kr)
        for value in ("5 * 5", "[1]", "", None):
            with self.subTest(value=value):
                data = {"emp_key_result_id": item.pk}
                if value is not None:
                    data["current_value"] = value
                self.post("hr_manager", "key-result-current-value-update", data)
                item.refresh_from_db()
                self.assertEqual(item.current_value, 40)

    def test_unknown_status_is_refused(self):
        item = self.employee_key_result(self.own, self.kr)
        before = item.status
        self.post(
            "hr_manager",
            "employee-keyresult-update-status",
            {"key_result_status": "made-up"},
            kr_id=item.pk,
        )
        item.refresh_from_db()
        self.assertEqual(item.status, before)
        feedback, _question = self.feedback()
        self.post(
            "hr_manager",
            "feedback-detailed-view-status",
            {"feedback_status": "made-up"},
            id=feedback.pk,
        )
        old = feedback.status
        feedback.refresh_from_db()
        self.assertEqual(feedback.status, old)

    def test_target_of_a_key_result_needs_a_reason_to_know(self):
        secret = self.key_result("Hidden", target_value=73)
        url = (
            reverse("get-keyresult-data")
            + f"?key_result_id={secret.pk}&data-update=target_value"
        )
        self.assertHides(self.get("employee", url), "73")
        for persona in ("manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertShows(self.get(persona, url), "73")


class ReviewFormTests(WorkPmsCase):
    """The review form of ``report``, who has nobody below; ``colleague`` reports to ``employee``."""

    def setUp(self):
        super().setUp()
        from employee.models import EmployeeWorkInformation
        from pms.models import Question, QuestionTemplate

        self.template = QuestionTemplate.objects.create(question_template="Review")
        Question.objects.create(
            question="How?", question_type="1", template_id=self.template
        )
        # colleague reports to report, so is a valid subordinate for the review
        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            reporting_manager_id=self.report
        )
        _obj, emp_obj, _comment = self.objective()
        self.foreign_kr = self.employee_key_result(emp_obj)
        from pms.models import EmployeeObjective

        own = EmployeeObjective.objects.create(
            objective_id=emp_obj.objective_id,
            employee_id=self.report,
            start_date=TODAY,
            end_date=LATER,
        )
        self.own_kr = self.employee_key_result(own)

    def data(self, **extra):
        data = {
            "review_cycle": "Year end",
            "employee_id": self.report.pk,
            "manager_id": self.manager.pk,
            "start_date": TODAY.isoformat(),
            "end_date": LATER.isoformat(),
            "question_template_id": self.template.pk,
            "cyclic_feedback_days_count": "",
            "cyclic_feedback_period": "",
        }
        data.update(extra)
        return data

    def stored(self):
        from pms.models import Feedback

        return Feedback.objects.filter(review_cycle="Year end").first()

    def test_valid_choices_are_saved(self):
        self.post(
            "manager_of_one",
            "feedback-creation",
            self.data(
                subordinate_id=[self.colleague.pk],
                employee_key_results_id=[self.own_kr.pk],
            ),
        )
        review = self.stored()
        self.assertIsNotNone(review)
        self.assertEqual(list(review.subordinate_id.all()), [self.colleague])
        self.assertEqual(list(review.employee_key_results_id.all()), [self.own_kr])

    def test_people_outside_the_team_are_refused(self):
        for extra in (
            {"subordinate_id": [self.superuser.pk]},
            {"subordinate_id": ["abc"]},
            {"employee_key_results_id": [self.foreign_kr.pk]},
        ):
            with self.subTest(extra=extra):
                response = self.post(
                    "manager_of_one", "feedback-creation", self.data(**extra)
                )
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(self.stored())

    def test_an_edit_uses_the_same_rule(self):
        self.post("manager_of_one", "feedback-creation", self.data())
        review = self.stored()
        self.assertIsNotNone(review)
        for route, kwargs in (
            ("feedback-update", {"id": review.pk}),
            ("feedback-update", {"pk": review.pk}),
        ):
            for extra in (
                {"subordinate_id": [self.superuser.pk]},
                {"employee_key_results_id": [self.foreign_kr.pk]},
            ):
                with self.subTest(route=route, extra=extra):
                    self.post("hr_manager", route, self.data(**extra), **kwargs)
                    self.assertFalse(review.subordinate_id.exists())
                    self.assertFalse(review.employee_key_results_id.exists())
            with self.subTest(route=route, allowed=True):
                self.post(
                    "hr_manager",
                    route,
                    self.data(
                        subordinate_id=[self.colleague.pk],
                        employee_key_results_id=[self.own_kr.pk],
                    ),
                    **kwargs,
                )
                self.assertEqual(list(review.subordinate_id.all()), [self.colleague])
                self.assertEqual(
                    list(review.employee_key_results_id.all()), [self.own_kr]
                )
                review.subordinate_id.clear()
                review.employee_key_results_id.clear()


class PeopleOfAReviewTests(WorkPmsCase):
    """The review form offers the people around the employee who was chosen."""

    def names(self, persona, employee, data):
        return (
            self.client_as(persona)
            .get(
                reverse("get-collegues"),
                {"employee_id": employee.pk, "data": data},
                **self.HTMX,
            )
            .content.decode()
        )

    def test_only_for_people_the_user_may_review(self):
        for persona, shown in (
            ("employee", False),
            ("colleague", False),
            ("report", True),
            ("manager_of_one", True),
            ("hr_manager", True),
        ):
            with self.subTest(persona=persona):
                self.assertEqual(
                    self.manager.get_full_name()
                    in self.names(persona, self.report, "manager"),
                    shown,
                )
        self.assertNotIn(
            self.report.get_full_name(),
            self.names("employee", self.manager, "subordinates"),
        )
