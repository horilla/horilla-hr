"""Group By on the monthly summary: nested levels, totals per group, paging by group."""

from django.test import SimpleTestCase

from attendance.views.summary import build_group_items, parse_group_fields


class FakeDept:
    def __init__(self, department):
        self.department = department


class FakeInfo:
    def __init__(self, department=None, job_position=None):
        self.department_id = FakeDept(department) if department else None
        self.job_position_id = (
            type("J", (), {"job_position": job_position})() if job_position else None
        )
        self.shift_id = self.work_type_id = self.company_id = (
            self.reporting_manager_id
        ) = None


class FakeEmployee:
    def __init__(self, name, department=None, job_position=None):
        self.name = name
        self.employee_work_info = FakeInfo(department, job_position)


def row(name, department=None, job_position=None, present=1, absent=0, worked=3600):
    return {
        "employee": FakeEmployee(name, department, job_position),
        "present": present,
        "absent": absent,
        "paid_leave": 0,
        "unpaid_leave": 0,
        "week_off": 0,
        "holiday": 0,
        "conflict_days": 0,
        "resolved_conflicts": 0,
        "worked_seconds": worked,
        "regular_seconds": worked,
        "overtime_seconds": 0,
    }


class ParseTests(SimpleTestCase):
    def test_only_known_levels_once_and_at_most_three(self):
        self.assertEqual(
            parse_group_fields(
                [
                    "department",
                    "",
                    "bogus",
                    "department",
                    "shift",
                    "work_type",
                    "company",
                ]
            ),
            ["department", "shift", "work_type"],
        )


class TreeTests(SimpleTestCase):
    def setUp(self):
        self.rows = [
            row("a", "Sales", "Rep", present=10, absent=1),
            row("b", "Sales", "Manager", present=8, absent=3),
            row("c", "Engineering", "Dev", present=9, absent=2),
            row("d", None, None, present=5, absent=0),
        ]

    def test_one_level_groups_with_totals_and_the_unset_bucket_last(self):
        top, flatten = build_group_items(self.rows, ["department"])
        self.assertEqual([n["label"] for n in top], ["Engineering", "Sales", "Not Set"])
        sales = top[1]
        self.assertEqual(
            (sales["count"], sales["totals"]["present"], sales["totals"]["absent"]),
            (2, 18, 4),
        )
        self.assertTrue(top[2]["is_unset"])

    def test_two_levels_nest_and_the_parent_total_is_the_sum_of_its_children(self):
        top, flatten = build_group_items(self.rows, ["department", "job_position"])
        sales = next(n for n in top if n["label"] == "Sales")
        self.assertEqual([c["label"] for c in sales["children"]], ["Manager", "Rep"])
        self.assertEqual(
            sum(c["totals"]["present"] for c in sales["children"]),
            sales["totals"]["present"],
        )

    def test_every_employee_appears_once(self):
        top, flatten = build_group_items(self.rows, ["department", "job_position"])
        names = [i["row"]["employee"].name for i in flatten(top) if i["kind"] == "row"]
        self.assertEqual(sorted(names), ["a", "b", "c", "d"])
