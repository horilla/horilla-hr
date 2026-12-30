"""
Tests for adding a talent pool candidate to a recruitment.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from base.models import Department, JobPosition
from employee.models import Employee
from recruitment.models import (
    Candidate,
    Recruitment,
    SkillZone,
    SkillZoneCandidate,
)


class TalentPoolRecruitTest(TestCase):
    """
    The "Add to Recruitment" action of a talent pool entry.
    """

    @classmethod
    def setUpTestData(cls):
        """
        Create two recruitments and a pooled candidate in the first.

        Parameters:
            None

        Returns:
            None
        """
        users = get_user_model().objects
        cls.admin = users.create_superuser("pooladmin", "a@x.com", "pass")
        cls.plain = users.create_user("poolplain", "p@x.com", "pass")
        for user in (cls.admin, cls.plain):
            Employee.objects.create(
                employee_user_id=user,
                employee_first_name=user.username,
                email=user.email,
                phone="9999999999",
            )
        department = Department.objects.create(department="Pool Dept")
        cls.position = JobPosition.objects.create(
            job_position="Pool Engineer", department_id=department
        )
        cls.old, cls.new = [
            Recruitment.objects.create(
                title=title,
                job_position_id=cls.position,
                vacancy=1,
                start_date=start_date,
            )
            for title, start_date in (
                ("Pool Old", "2026-01-01"),
                ("Pool New", "2026-02-01"),
            )
        ]
        for recruitment in (cls.old, cls.new):
            recruitment.open_positions.add(cls.position)
        cls.candidate = Candidate.objects.create(
            name="Pooled Person",
            email="pooled@x.com",
            mobile="9999999999",
            recruitment_id=cls.old,
            job_position_id=cls.position,
            resume="recruitment/resume/pooled.pdf",
            stage_id=cls.old.get_or_create_applied_stage(),
        )
        pool = SkillZone.objects.create(title="Pool", description="Pool")
        cls.entry = SkillZoneCandidate.objects.create(
            skill_zone_id=pool, candidate_id=cls.candidate, reason="Strong"
        )

    def post(self, recruitment):
        """
        Submit the form for a recruitment.

        Parameters:
            recruitment: the chosen recruitment.

        Returns:
            HttpResponse: the response.
        """
        return self.client.post(
            reverse("skill-zone-cand-recruit", args=[self.entry.pk]),
            {"position": f"{recruitment.pk}:{self.position.pk}"},
            HTTP_HX_REQUEST="true",
        )

    def test_creates_an_application_and_keeps_the_original(self):
        """
        The new candidate is in the Applied stage and the old one is unchanged.

        Parameters:
            None

        Returns:
            None
        """
        self.client.force_login(self.admin)
        self.assertEqual(self.post(self.new).status_code, 200)
        created = Candidate.objects.get(recruitment_id=self.new)
        self.assertEqual(created.email, self.candidate.email)
        self.assertEqual(created.resume.name, self.candidate.resume.name)
        self.assertEqual(created.stage_id.stage_type, "applied")
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.recruitment_id, self.old)

    def test_talent_pool_list_offers_the_action(self):
        """
        Each entry in the talent pool list links to the form.

        Parameters:
            None

        Returns:
            None
        """
        self.client.force_login(self.admin)
        response = self.client.get(reverse("skill-zone-filter"), HTTP_HX_REQUEST="true")
        self.assertContains(
            response, reverse("skill-zone-cand-recruit", args=[self.entry.pk])
        )

    def test_refuses_a_recruitment_the_email_is_already_in(self):
        """
        No second record is made in the same recruitment.

        Parameters:
            None

        Returns:
            None
        """
        self.client.force_login(self.admin)
        response = self.post(self.old)
        self.assertContains(response, "already in this recruitment")
        self.assertEqual(Candidate.objects.filter(recruitment_id=self.old).count(), 1)

    def test_user_without_permission_cannot_add(self):
        """
        A user who neither adds candidates nor manages a recruitment is refused.

        Parameters:
            None

        Returns:
            None
        """
        self.client.force_login(self.plain)
        self.post(self.new)
        self.assertFalse(Candidate.objects.filter(recruitment_id=self.new).exists())
