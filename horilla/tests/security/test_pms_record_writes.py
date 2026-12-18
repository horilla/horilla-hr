"""PMS per-record writes: the people a record belongs to (or holders of the
model permission) may change or delete it, nobody else.

Covers the PMS REST API PUT/DELETE/POST routes and the web routes that change
an existing objective, key result, feedback, meeting or bonus point by id.
"""

import datetime
import json

from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()


def api_client(user):
    client = APIClient()
    client.credentials(
        HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}"
    )
    return client


class PmsRecordWriteCase(SecurityProofCase):
    def setUp(self):
        from pms.models import (
            Comment,
            EmployeeBonusPoint,
            EmployeeKeyResult,
            EmployeeObjective,
            Feedback,
            KeyResult,
            Meetings,
            Objective,
            QuestionTemplate,
        )

        Objective.objects.create(title="Other", description="d", duration=5)
        self.kr = KeyResult.objects.create(
            company_id=self.company_a,
            title="KR",
            description="kr",
            progress_type="%",
            duration=30,
        )
        self.obj = Objective.objects.create(
            title="Q1 revenue",
            description="desc",
            duration=30,
            company_id=self.company_a,
        )
        self.obj.managers.add(self.manager)
        self.obj.assignees.add(self.colleague)
        self.obj.key_result_id.add(self.kr)
        self.emp_obj = EmployeeObjective.objects.create(
            objective_id=self.obj,
            employee_id=self.colleague,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        self.ekr = EmployeeKeyResult.objects.create(
            employee_objective_id=self.emp_obj,
            key_result_id=self.kr,
            start_value=0,
            current_value=0,
            target_value=10,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        self.comment = Comment.objects.create(
            comment="note",
            employee_id=self.colleague,
            employee_objective_id=self.emp_obj,
        )
        self.meeting = Meetings.objects.create(title="1:1", response="mom")
        Meetings.objects.filter(pk=self.meeting.pk).update(company_id=self.company_a)
        self.meeting.manager.add(self.manager)
        self.meeting.employee_id.add(self.colleague)
        self.template = QuestionTemplate.objects.create(question_template="Tpl")
        self.template.company_id.add(self.company_a)
        self.feedback = Feedback.objects.create(
            question_template_id=self.template,
            review_cycle="Cycle",
            employee_id=self.colleague,
            manager_id=self.manager,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        self.bonus = EmployeeBonusPoint.objects.create(
            employee_id=self.colleague, bonus_point=5, based_on="x"
        )

    def web(self, persona, name, kwargs=None, data=None, method="post"):
        client = self.client_as(persona)
        from django.urls import NoReverseMatch

        kwargs = kwargs or {}
        candidates = [kwargs]
        if len(kwargs) == 1:
            value = next(iter(kwargs.values()))
            candidates += [{"pk": value}, {"id": value}]
        for candidate in candidates:
            try:
                url = reverse(name, kwargs=candidate)
                break
            except NoReverseMatch:
                continue
        else:
            raise NoReverseMatch(name)
        return getattr(client, method)(url, data or {}, **self.HTMX)


def snapshot():
    """Every pms row with its many-to-many links, to see whether a request wrote."""
    from django.apps import apps
    from django.forms.models import model_to_dict

    state = {}
    for model in apps.get_app_config("pms").get_models():
        for row in model._base_manager.all():
            state[(model.__name__, row.pk)] = repr(model_to_dict(row))
    return state


class WebWriteProbe(PmsRecordWriteCase):
    def routes(self):
        o, e, k = self.obj.pk, self.emp_obj.pk, self.ekr.pk
        f, m, b = self.feedback.pk, self.meeting.pk, self.bonus.pk
        mine = self.employee.pk
        return [
            ("objective-delete", {"obj_id": o}, {}),
            ("objective-archive", {"id": o}, {}),
            ("archive-key-result", {"pk": self.kr.pk}, {}),
            ("key-result-delete", {"key_id": self.kr.pk}, {}),
            ("key-result-remove", {"obj_id": o, "kr_id": self.kr.pk}, {}),
            (
                "objective-manager-remove",
                {"obj_id": o, "manager_id": self.manager.pk},
                {},
            ),
            ("assignees-remove", {"obj_id": o, "emp_id": self.colleague.pk}, {}),
            (
                "add-assignees",
                {"obj_id": o},
                {"assignees": [mine], "start_date": str(TODAY)},
            ),
            (
                "objective-update",
                {"pk": o},
                {
                    "title": "pwned",
                    "description": "d",
                    "managers": [mine],
                    "assignees": [mine],
                    "key_result_id": [self.kr.pk],
                    "duration": 30,
                    "duration_unit": "days",
                    "start_date": str(TODAY),
                },
            ),
            (
                "update-key-result",
                {"pk": self.kr.pk},
                {
                    "title": "pwned",
                    "description": "d",
                    "progress_type": "%",
                    "duration": 30,
                },
            ),
            (
                "objective-detailed-view-objective-status",
                {"id": e},
                {"status": "Closed"},
            ),
            (
                "objective-detailed-view-key-result-status",
                {"obj_id": e, "kr_id": k},
                {"status": "Closed"},
            ),
            (
                "objective-detailed-view-current-value",
                {"kr_id": k},
                {"current_value": 9},
            ),
            ("objective-detailed-view-comment", {"id": e}, {"comment": "pwned"}),
            (
                "change-employee-objective-status",
                {},
                {"emp_obj_id": e, "status": "Closed"},
            ),
            ("employee-keyresult-update-status", {"kr_id": k}, {"status": "Closed"}),
            (
                "key-result-current-value-update",
                {},
                {"emp_kr_id": k, "current_value": 9},
            ),
            ("archive-employee-objective", {"emp_obj_id": e}, {}),
            ("delete-employee-objective", {"emp_obj_id": e}, {}),
            ("delete-employee-keyresult", {"kr_id": k}, {}),
            (
                "update-employee-objective",
                {"pk": e},
                {
                    "employee_id": mine,
                    "objective_id": o,
                    "start_date": str(TODAY),
                    "end_date": str(TODAY),
                },
            ),
            (
                "employee-key-result-update",
                {"pk": k},
                {
                    "employee_objective_id": e,
                    "key_result_id": self.kr.pk,
                    "start_value": 0,
                    "current_value": 5,
                    "target_value": 10,
                    "start_date": str(TODAY),
                },
            ),
            ("feedback-archive", {"id": f}, {}),
            ("feedback-delete", {"id": f}, {}),
            ("feedback-detailed-view-status", {"id": f}, {"status": "Closed"}),
            (
                "feedback-update",
                {"pk": f},
                {
                    "review_cycle": "pwned",
                    "employee_id": mine,
                    "manager_id": self.manager.pk,
                    "question_template_id": self.template.pk,
                    "start_date": str(TODAY),
                    "end_date": str(TODAY),
                    "status": "Not Started",
                },
            ),
            ("share-feedback", {"pk": f}, {"colleague_id": [mine]}),
            ("archive-meeting", {"obj_id": m}, {}),
            ("meetings-delete", {"obj_id": m}, {}),
            (
                "meeting-manager-remove",
                {"meet_id": m, "manager_id": self.manager.pk},
                {},
            ),
            (
                "meeting-employee-remove",
                {"meet_id": m, "employee_id": self.colleague.pk},
                {},
            ),
            ("meeting-answer-post", {"id": m}, {"answer": "x"}),
            (
                "update-meeting",
                {"pk": m},
                {
                    "title": "pwned",
                    "response": "pwned",
                    "manager": [mine],
                    "employee_id": [mine],
                    "date": str(TODAY),
                },
            ),
            ("add-response", {"id": m}, {"response": "pwned"}),
            (
                "update-employee-bonus-point",
                {"pk": b},
                {"employee_id": mine, "bonus_point": 99, "based_on": "x"},
            ),
            ("delete-employee-bonus-point", {"pk": b}, {}),
            ("question-template-delete", {"template_id": self.template.pk}, {}),
            (
                "objective-bulk-archive",
                {},
                {"ids": json.dumps([e]), "is_active": "False"},
            ),
            ("objective-bulk-delete", {}, {"ids": json.dumps([e])}),
            (
                "feedback-bulk-archive",
                {},
                {"ids": json.dumps([f]), "is_active": "False"},
            ),
            ("feedback-bulk-delete", {}, {"ids": json.dumps([f])}),
        ]

    def test_unrelated_caller_writes_nothing(self):
        """An employee with no tie to the records, and one from another company,
        change nothing through any web write route."""
        from django.db import transaction

        before = snapshot()
        wrote = []
        for name, kw, data in self.routes():
            for persona in ("employee", "other_company_employee"):
                with transaction.atomic():
                    r = self.web(persona, name, kw, data)
                    if snapshot() != before:
                        wrote.append((name, persona, r.status_code))
                    transaction.set_rollback(True)
        self.assertEqual(wrote, [], "unrelated caller wrote")


class ApiWriteTests(PmsRecordWriteCase):
    """PUT and DELETE on the PMS API detail routes."""

    def routes(self):
        return {
            "objective": (self.obj, {"title": "changed"}),
            "employee-objective": (self.emp_obj, {"start_date": str(TODAY)}),
            "employee-key-result": (self.ekr, {"current_value": 3}),
            "comment": (self.comment, {"comment": "changed"}),
            "feedback": (self.feedback, {"review_cycle": "changed"}),
            "meetings": (self.meeting, {"title": "changed"}),
            "employee-bonus-point": (self.bonus, {"bonus_point": 7}),
            "key-result": (self.kr, {"title": "changed"}),
            "question-template": (self.template, {"question_template": "changed"}),
        }

    def test_unrelated_callers_cannot_write_or_delete(self):
        for persona in (
            "employee",
            "colleague",
            "manager_of_one",
            "other_company_employee",
        ):
            client = api_client(self.users[persona])
            for name, (rec, payload) in self.routes().items():
                url = f"/api/pms/{name}/{rec.pk}/"
                with self.subTest(persona=persona, url=url):
                    before = snapshot()
                    self.assertIn(
                        client.put(url, payload, format="json").status_code,
                        (401, 403, 404),
                    )
                    self.assertIn(client.delete(url).status_code, (401, 403, 404))
                    self.assertEqual(snapshot(), before)

    def test_other_company_holder_of_permissions_cannot_write(self):
        from horilla.tests.security.base import grant_app_permissions

        grant_app_permissions(self.other_user, ["pms"])
        client = api_client(self.other_user)
        for name, (rec, payload) in self.routes().items():
            url = f"/api/pms/{name}/{rec.pk}/"
            with self.subTest(url=url):
                before = snapshot()
                self.assertIn(
                    client.put(url, payload, format="json").status_code, (401, 403, 404)
                )
                self.assertIn(client.delete(url).status_code, (401, 403, 404))
                self.assertEqual(snapshot(), before)

    def test_holder_of_permission_keeps_write_access(self):
        client = api_client(self.hr_user)
        r = client.put(
            f"/api/pms/objective/{self.obj.pk}/", {"title": "renamed"}, format="json"
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.obj.refresh_from_db()
        self.assertEqual(self.obj.title, "renamed")
        r = client.delete(f"/api/pms/comment/{self.comment.pk}/")
        self.assertEqual(r.status_code, 204, r.content)

    def test_holder_cannot_repoint_record_to_other_company_employee(self):
        client = api_client(self.hr_user)
        for name, field in (
            ("employee-objective", "employee_id_write"),
            ("comment", "employee_id_write"),
            ("feedback", "employee_id_write"),
            ("employee-bonus-point", "employee_id_write"),
        ):
            rec = self.routes()[name][0]
            r = client.put(
                f"/api/pms/{name}/{rec.pk}/", {field: self.other.pk}, format="json"
            )
            rec.refresh_from_db()
            self.assertNotEqual(rec.employee_id_id, self.other.pk, f"{name} repointed")
            self.assertGreaterEqual(r.status_code, 400, name)

    def _resolved(self, serializer_class, data, scoped=True):
        """Run only the field validation (partial) for the given payload."""
        from contextlib import nullcontext

        from django.contrib.auth import get_user_model

        from pms.access import scope_writes

        # a fresh user, as a real request has (the cached one may predate its work info)
        user = get_user_model().objects.get(pk=self.hr_user.pk)
        request = type("Request", (), {"user": user})()
        serializer = serializer_class(data=data, partial=True)
        with scope_writes(request) if scoped else nullcontext():
            ok = serializer.is_valid()
        return ok

    def test_padded_or_odd_ids_are_checked_like_plain_ones(self):
        from rest_framework.exceptions import PermissionDenied

        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        for value in (str(self.other.pk), f" {self.other.pk}", f"+{self.other.pk}"):
            with self.assertRaises(PermissionDenied, msg=repr(value)):
                self._resolved(
                    EmployeeObjectiveSerializer,
                    {"objective_id_write": self.obj.pk, "employee_id_write": value},
                )

    def test_every_employee_field_is_checked_not_just_a_list_of_names(self):
        from rest_framework.exceptions import PermissionDenied

        from horilla_api.api_serializers.pms.serializers import (
            FeedbackSerializer,
            MeetingsSerializer,
            ObjectiveSerializer,
        )

        cases = (
            (ObjectiveSerializer, {"managers_ids": [self.other.pk]}),
            (ObjectiveSerializer, {"assignees_ids": [self.other.pk]}),
            (FeedbackSerializer, {"manager_id_write": self.other.pk}),
            (FeedbackSerializer, {"colleague_id_ids": [self.other.pk]}),
            (FeedbackSerializer, {"subordinate_id_ids": [self.other.pk]}),
            (FeedbackSerializer, {"others_id_ids": [self.other.pk]}),
            (MeetingsSerializer, {"manager_ids": [self.other.pk]}),
            (MeetingsSerializer, {"answer_employees_ids": [self.other.pk]}),
        )
        for serializer_class, data in cases:
            with self.assertRaises(
                PermissionDenied, msg=f"{serializer_class.__name__} {data}"
            ):
                self._resolved(serializer_class, data)

    def test_an_employee_of_the_callers_company_is_accepted(self):
        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        self.assertTrue(
            self._resolved(
                EmployeeObjectiveSerializer,
                {
                    "objective_id_write": self.obj.pk,
                    "employee_id_write": self.report.pk,
                },
            )
        )

    def _denied(self, serializer_class, data):
        """True when the write is refused, by the scope check or by validation."""
        from rest_framework.exceptions import PermissionDenied

        try:
            return not self._resolved(serializer_class, data)
        except PermissionDenied:
            return True

    def test_records_of_another_company_cannot_be_referenced(self):
        from horilla_api.api_serializers.pms.serializers import (
            CommentSerializer,
            PeriodSerializer,
        )
        from pms.models import EmployeeObjective

        theirs = EmployeeObjective.objects.create(
            objective_id=self.obj,
            employee_id=self.other,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        self.assertTrue(
            self._denied(CommentSerializer, {"employee_objective_id_write": theirs.pk})
        )
        self.assertTrue(
            self._denied(PeriodSerializer, {"company_id_ids": [self.company_b.pk]})
        )

    def test_a_caller_without_a_company_may_not_name_company_records(self):
        from unittest import mock

        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        with mock.patch("pms.access._allowed_company_ids", return_value=set()):
            self.assertTrue(
                self._denied(
                    EmployeeObjectiveSerializer,
                    {
                        "objective_id_write": self.obj.pk,
                        "employee_id_write": self.report.pk,
                    },
                )
            )

    def test_the_check_is_inert_outside_a_write(self):
        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        self.assertTrue(
            self._resolved(
                EmployeeObjectiveSerializer,
                {"objective_id_write": self.obj.pk, "employee_id_write": self.other.pk},
                scoped=False,
            )
        )


class WebWriteRuleTests(PmsRecordWriteCase):
    def test_objective_manager_can_archive(self):
        self.web("manager_of_one", "objective-archive", {"id": self.obj.pk})
        self.obj.refresh_from_db()
        self.assertTrue(self.obj.archive)

    def test_employee_cannot_archive_objective(self):
        self.web("employee", "objective-archive", {"id": self.obj.pk})
        self.obj.refresh_from_db()
        self.assertFalse(self.obj.archive)

    def test_owner_updates_own_key_result_status(self):
        self.web(
            "colleague",
            "objective-detailed-view-key-result-status",
            {"obj_id": self.emp_obj.pk, "kr_id": self.ekr.pk},
            {"key_result_status": "On Track"},
        )
        self.ekr.refresh_from_db()
        self.assertEqual(self.ekr.status, "On Track")

    def test_key_result_must_belong_to_the_objective_named(self):
        self.web(
            "employee",
            "objective-detailed-view-key-result-status",
            {"obj_id": 99999, "kr_id": self.ekr.pk},
            {"key_result_status": "Closed"},
        )
        self.ekr.refresh_from_db()
        self.assertNotEqual(self.ekr.status, "Closed")


class MissingValueTests(PmsRecordWriteCase):
    def test_meeting_single_view_without_requests_ids(self):
        r = self.client_as("manager_of_one").get(
            reverse("meeting-single-view", kwargs={"id": self.meeting.pk}), **self.HTMX
        )
        self.assertEqual(r.status_code, 200)

    def test_meeting_single_view_with_bad_requests_ids(self):
        r = self.client_as("manager_of_one").get(
            reverse("meeting-single-view", kwargs={"id": self.meeting.pk})
            + "?requests_ids=notjson",
            **self.HTMX,
        )
        self.assertEqual(r.status_code, 400)

    def test_key_result_without_duration_saves(self):
        from pms.models import EmployeeKeyResult, KeyResult

        kr = KeyResult.objects.create(title="NoDur", description="d", progress_type="%")
        ekr = EmployeeKeyResult(
            employee_objective_id=self.emp_obj,
            key_result_id=kr,
            start_value=0,
            current_value=0,
            target_value=5,
            start_date=TODAY,
        )
        ekr.save()
        self.assertIsNone(ekr.end_date)
