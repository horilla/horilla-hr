"""Every edit made by hand to a punch is logged with who made it and when, and the editor lists the log for the day."""

import json

from django.urls import reverse

from attendance.methods.punch_pairing import pair_employee
from attendance.models import Attendance, PunchChange, PunchFixRequest, PunchLog
from attendance.tests.test_punch_fix import DAY, PunchFixBase, iso


class PunchChangeTests(PunchFixBase):
    def setUp(self):
        super().setUp()
        pair_employee(self.worker, attendance=True)
        self.record = Attendance.objects.get(
            employee_id=self.worker, attendance_date=DAY
        )
        self.manager_user.is_superuser = True
        self.manager_user.save()
        self.login(self.manager_user)

    def save(self, ops):
        url = reverse("attendance-regularize", args=[self.record.pk])
        return self.client.post(
            url, {"action": "batch", "ops": json.dumps(ops)}, HTTP_HX_REQUEST="true"
        )

    def test_a_retimed_punch_is_logged_with_what_it_was(self):
        self.save(
            [
                {
                    "op": "update",
                    "id": self.left.pk,
                    "code": PunchLog.OUT,
                    "time": iso(18),
                }
            ]
        )
        change = PunchChange.objects.get()
        self.assertEqual(change.kind, "changed")
        self.assertEqual(
            (change.old_time.astimezone().hour, change.time.astimezone().hour), (17, 18)
        )
        self.assertEqual(change.created_by_id, self.manager_user.pk)

    def test_an_added_and_a_removed_punch_are_logged(self):
        self.save(
            [
                {"op": "add", "code": PunchLog.OUT, "time": iso(12)},
                {"op": "delete", "id": self.left.pk},
            ]
        )
        self.assertEqual(
            sorted(PunchChange.objects.values_list("kind", flat=True)),
            ["added", "removed"],
        )

    def test_an_unchanged_punch_writes_nothing(self):
        self.save(
            [
                {
                    "op": "update",
                    "id": self.left.pk,
                    "code": PunchLog.OUT,
                    "time": iso(17),
                }
            ]
        )
        self.assertFalse(PunchChange.objects.exists())

    def test_an_approved_request_is_logged_through_the_request(self):
        self.login(self.worker_user)
        self.submit(self.later_out())
        fix = PunchFixRequest.objects.get()
        self.login(self.manager_user)
        self.client.post(
            reverse("punch-fix-review", args=[fix.pk]),
            {"action": "approve", "version": fix.version},
            HTTP_HX_REQUEST="true",
        )
        change = PunchChange.objects.get()
        self.assertEqual((change.via, change.request_id), ("request", fix.pk))

    def test_the_editor_lists_the_history_of_the_day(self):
        self.save(
            [
                {
                    "op": "update",
                    "id": self.left.pk,
                    "code": PunchLog.OUT,
                    "time": iso(18),
                }
            ]
        )
        page = self.client.get(
            reverse("attendance-regularize", args=[self.record.pk]),
            HTTP_HX_REQUEST="true",
        )
        items = page.context["data"]["override"]["items"]
        self.assertEqual([i["kind"] for i in items], ["changed"])
        self.assertTrue(items[0]["was"].startswith("Check Out · 17"))
        self.assertTrue(items[0]["now"].startswith("Check Out · 18"))
        self.assertTrue(items[0]["at"])

    def test_a_punch_saved_by_something_else_is_not_listed(self):
        PunchLog.objects.filter(pk=self.left.pk).update(
            modified_by=self.manager_user
        )  # as an api save leaves it
        page = self.client.get(
            reverse("attendance-regularize", args=[self.record.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertFalse(page.context["data"]["override"]["any"])
        self.assertFalse(any(p["manual"] for p in page.context["data"]["punches"]))
