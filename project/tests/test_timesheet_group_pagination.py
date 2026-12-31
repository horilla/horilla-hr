from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from base.models import CompanyGroupAssignment, DynamicPagination
from horilla.testkit import make_company, make_employee, make_user
from horilla_views.generic.cbv.views import _prefetch_group_page
from project.cbv.timesheet import MyTimeSheetList, TaskTimeSheet
from project.models import Project, Task, TimeSheet


class TimeSheetGroupPaginationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Timesheet company")
        other_company = make_company("Other timesheet company", hq=False)
        cls.user = make_user("timesheet-manager")
        manager = make_employee(
            company=company, email="manager@test.horilla", user=cls.user
        )
        peer = make_employee(company=company, email="peer@test.horilla")
        workers = [manager] + [
            make_employee(company=company, email=f"worker-{i}@test.horilla")
            for i in range(5)
        ]
        role = Group.objects.create(name="Timesheet empty role")
        for assigned_company in (company, other_company):
            CompanyGroupAssignment.objects.create(
                user=cls.user, company=assigned_company, group=role
            )
        visible = []
        for i in range(6):
            project = Project.objects.create(
                title=f"Project {i}",
                company_id=company,
                start_date=date(2026, 1, 1),
                description="Synthetic",
            )
            project.managers.add(manager, peer)
            task = Task.objects.create(
                title=f"Task {i}", project=project, description="Synthetic"
            )
            task.task_managers.add(manager, peer)
            visible.extend(
                TimeSheet(
                    employee_id=worker,
                    project_id=project,
                    task_id=task,
                    description="Synthetic",
                )
                for worker in workers
            )
        TimeSheet.objects.bulk_create(visible)
        cls.visible_ids = {row.pk for row in visible}
        hidden = []
        for index, hidden_company in enumerate((company, other_company)):
            project = Project.objects.create(
                title=f"Unmanaged {index}",
                company_id=hidden_company,
                start_date=date(2026, 1, 1),
                description="Synthetic",
            )
            project.managers.add(peer)
            task = Task.objects.create(
                title=f"Unmanaged task {index}",
                project=project,
                description="Synthetic",
            )
            task.task_managers.add(peer)
            hidden.append(
                TimeSheet(
                    employee_id=peer,
                    project_id=project,
                    task_id=task,
                    description="Hidden",
                )
            )
        TimeSheet.objects.bulk_create(hidden)
        cls.hidden_ids = {row.pk for row in hidden}
        DynamicPagination.objects.bulk_create(
            [DynamicPagination(user_id=cls.user, company_id=None, pagination=5)]
        )

    def setUp(self):
        cache.clear()
        self.client.force_login(self.user)
        session = self.client.session
        session["selected_company"] = "all"
        session.save()
        self.assertFalse(self.user.is_superuser)
        self.assertFalse(self.user.has_perm("project.view_timesheet"))

    def grouped(self, params, context, template):
        response = self.client.get(
            reverse("time-sheet-list"), params, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, template)
        self.assertContains(response, "hlv-pagination")
        return response.context[context]

    def test_group_and_record_pages_follow_preference_and_permissions(self):
        for field in ("employee_id", "project_id"):
            for param, context, template in (
                ("field", "groups", "generic/group_by_table.html"),
                (
                    "nested_fields",
                    "nested_groups",
                    "generic/nested_group_by_table.html",
                ),
            ):
                with self.subTest(field=field, param=param):
                    cache.clear()
                    base = {param: field, "filter_applied": "on"}
                    seen_groups, seen_ids = set(), []
                    for outer in (1, 2):
                        groups = self.grouped(
                            {**base, "page": outer}, context, template
                        )
                        self.assertEqual(groups.paginator.per_page, 5)
                        self.assertEqual(groups.paginator.count, 6)
                        self.assertEqual(groups.paginator.num_pages, 2)
                        self.assertEqual(groups.number, outer)
                        for group in groups.object_list:
                            group_id = group["grouper"].pk
                            self.assertNotIn(group_id, seen_groups)
                            seen_groups.add(group_id)
                            self.assertEqual(group["list"].paginator.per_page, 5)
                            self.assertEqual(group["list"].paginator.count, 6)
                            rows = list(group["list"])
                            with self.assertNumQueries(0):
                                for row in rows:
                                    str(row.employee_id)
                                    list(row.project_id.managers.all())
                                    list(row.task_id.task_managers.all())
                            later = self.grouped(
                                {**base, "page": outer, group["dynamic_name"]: 2},
                                context,
                                template,
                            )
                            second = next(
                                g
                                for g in later.object_list
                                if g["grouper"].pk == group_id
                            )
                            self.assertEqual(second["list"].number, 2)
                            ids = [row.pk for row in rows] + [
                                row.pk for row in second["list"]
                            ]
                            expected = set(
                                TimeSheet.objects.filter(
                                    pk__in=self.visible_ids, **{field: group_id}
                                ).values_list("pk", flat=True)
                            )
                            self.assertEqual(len(ids), len(set(ids)))
                            self.assertEqual(set(ids), expected)
                            seen_ids.extend(ids)
                    self.assertEqual(len(seen_groups), 6)
                    self.assertEqual(len(seen_ids), len(set(seen_ids)))
                    self.assertEqual(set(seen_ids), self.visible_ids)
                    self.assertTrue(self.hidden_ids.isdisjoint(seen_ids))

    def test_group_pagination_defaults_to_ten(self):
        DynamicPagination.objects.filter(user_id=self.user).delete()
        for field in ("employee_id", "project_id"):
            for param, context, template in (
                ("field", "groups", "generic/group_by_table.html"),
                (
                    "nested_fields",
                    "nested_groups",
                    "generic/nested_group_by_table.html",
                ),
            ):
                with self.subTest(field=field, param=param):
                    cache.clear()
                    response = self.client.get(
                        reverse("time-sheet-list"),
                        {param: field, "filter_applied": "on"},
                        HTTP_HX_REQUEST="true",
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertTemplateUsed(response, template)
                    groups = response.context[context]
                    self.assertEqual(groups.paginator.per_page, 10)
                    self.assertEqual(groups.paginator.count, 6)
                    self.assertEqual(
                        groups.object_list[0]["list"].paginator.per_page, 10
                    )

    def test_other_timesheet_views_are_not_opted_in(self):
        self.assertEqual(TaskTimeSheet.paginated_group_fields, ())
        self.assertEqual(MyTimeSheetList.paginated_group_fields, ())


class GroupPrefetchBatchTests(SimpleTestCase):
    def test_visible_rows_are_prefetched_in_bounded_batches(self):
        groups = [{"list": list(range(2500))}]
        with patch(
            "horilla_views.generic.cbv.views.prefetch_related_objects"
        ) as prefetch:
            _prefetch_group_page(groups, "project_id")
        self.assertEqual(
            [len(call.args[0]) for call in prefetch.call_args_list], [200] * 12 + [100]
        )
        self.assertTrue(
            all(call.args[1:] == ("project_id",) for call in prefetch.call_args_list)
        )
