"""Adding a candidate of the talent pool to a recruitment, with several companies."""

from django.contrib.auth.models import Group, Permission
from django.urls import reverse

from base.models import Department, JobPosition
from horilla.tests.security.test_release_b3_company_records import CompanyAdminCase
from recruitment.models import Candidate, Recruitment, SkillZone, SkillZoneCandidate


class AddToRecruitmentTests(CompanyAdminCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        department = Department.objects.create(department="Pool")
        cls.position = JobPosition.objects.create(
            job_position="Pool Engineer", department_id=department
        )
        cls.recruitments, cls.entries = {}, {}
        for name, company, year in (
            ("a", cls.company_a, 2026),
            ("b", cls.company_b, 2027),
        ):
            first, second = [
                Recruitment.objects.create(
                    title=f"{title} {name}",
                    company_id=company,
                    job_position_id=cls.position,
                    vacancy=1,
                    start_date=day,
                )
                for title, day in (("Old", f"{year}-01-01"), ("New", f"{year}-02-01"))
            ]
            for recruitment in (first, second):
                recruitment.open_positions.add(cls.position)
            candidate = Candidate.objects.create(
                name=f"Pooled {name}",
                email=f"pooled-{name}@test.horilla",
                mobile="9999999999",
                recruitment_id=first,
                job_position_id=cls.position,
                resume=f"recruitment/resume/pooled-{name}.pdf",
                stage_id=first.get_or_create_applied_stage(),
            )
            pool = SkillZone.objects.create(
                title=f"Pool {name}", description="Pool", company_id=company
            )
            cls.recruitments[name] = second
            cls.entries[name] = SkillZoneCandidate.objects.create(
                skill_zone_id=pool, candidate_id=candidate, reason="Strong"
            )

    def add(self, client, entry, target):
        """Does the candidate of pool ``entry`` get into recruitment ``target``?"""
        before = Candidate._base_manager.count()
        client.post(
            reverse("skill-zone-cand-recruit", args=[self.entries[entry].pk]),
            {"position": f"{self.recruitments[target].pk}:{self.position.pk}"},
            **self.HTMX,
        )
        return Candidate._base_manager.count() > before

    def test_a_candidate_of_the_other_company_is_not_copied(self):
        self.assertFalse(self.add(self.selected("all"), "b", "a"))

    def test_a_candidate_is_not_added_to_the_other_company(self):
        """Reading the candidates of both companies, adding them in one."""
        reader = Group.objects.get(name="nothing")
        reader.permissions.add(
            *Permission.objects.filter(
                content_type__app_label="recruitment", codename__startswith="view_"
            )
        )
        client = self.selected("all")
        url = reverse("skill-zone-cand-recruit", args=[self.entries["a"].pk])
        page = client.get(url, **self.HTMX)
        self.assertContains(page, "New a")
        self.assertNotContains(page, "New b")
        self.assertFalse(self.add(client, "a", "b"))

    def test_a_manager_reaches_the_candidates_of_the_own_recruitments(self):
        """No permission at all, but manager of one recruitment."""
        self.assign(self.company_a, Group.objects.create(name="no permission"))
        Group.objects.get(name="everything").permissions.clear()
        self.recruitments["a"].recruitment_managers.add(self.adm)
        client = self.selected(self.company_a)
        self.assertFalse(self.add(client, "a", "a"))
        self.entries["a"].candidate_id.recruitment_id.recruitment_managers.add(self.adm)
        self.assertTrue(self.add(client, "a", "a"))

    def test_control_the_own_company_and_a_superuser(self):
        self.assertTrue(self.add(self.selected("all"), "a", "a"))
        self.assertTrue(self.add(self.selected("all", "superuser"), "b", "b"))
