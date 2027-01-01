"""
Seed the recruitment app with demo data for manual testing.

    python manage.py seed_recruitment_demo

Dates are relative to today. Safe to re-run: it stops if the demo data exists.
All candidate addresses are @example.com and outgoing mail is discarded.
"""

import json
import random
from datetime import time, timedelta

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test.utils import override_settings
from django.utils import timezone

from base.models import Company, JobPosition
from employee.models import Employee
from recruitment.models import (
    Candidate,
    CandidateDocument,
    CandidateDocumentRequest,
    CandidateRating,
    InterviewSchedule,
    Recruitment,
    RecruitmentGeneralSetting,
    RecruitmentSurvey,
    RecruitmentSurveyAnswer,
    RejectedCandidate,
    RejectReason,
    Skill,
    SkillZone,
    SkillZoneCandidate,
    Stage,
    StageNote,
    SurveyTemplate,
)

# title, positions with vacancies, company index, start/end offsets in days, flags
RECRUITMENTS = [
    (
        "Demo - Engineering Hiring",
        {"Backend Engineer": 3, "Frontend Engineer": 2},
        0,
        -30,
        30,
        {},
    ),
    ("Demo - Sales Drive", {"Sales Associate": 4}, 0, -20, 40, {}),
    ("Demo - Marketing Team", {"Digital Marketing Specialist": 2}, 1, -10, 25, {}),
    ("Demo - Finance Analyst", {"Financial Analyst": 1}, 2, -15, 15, {}),
    (
        "Demo - HR Recruiter (Draft)",
        {"Recruiter": 2},
        0,
        0,
        60,
        {"is_published": False},
    ),
    (
        "Demo - Mobile Developer (Closed)",
        {"Mobile Engineer": 1},
        0,
        -120,
        -45,
        {"closed": True},
    ),
]

# Offer letter status of the shortlisted candidate; "accepted" if not listed
OFFER_STATUSES = {
    "Demo - Sales Drive": "sent",
    "Demo - Finance Analyst": "rejected",
}

# Stages added after the automatic "Applied" and "Initial" ones
STAGES = [
    ("Technical Test", "test"),
    ("Interview", "interview"),
    ("Shortlisted", "shortlisted"),
    ("Rejected", "cancelled"),
]

FIRST_NAMES = [
    "Aarav",
    "Bianca",
    "Chen",
    "Divya",
    "Elena",
    "Farhan",
    "Grace",
    "Hiro",
    "Imani",
    "Jonas",
    "Kavya",
    "Liam",
    "Mira",
    "Noah",
    "Omar",
    "Priya",
    "Quinn",
    "Rahul",
    "Sofia",
    "Tomas",
    "Uma",
    "Victor",
    "Wen",
    "Yara",
]
LAST_NAMES = ["Sharma", "Rossi", "Okafor", "Tanaka", "Novak", "Haddad", "Silva"]
PLACES = [
    ("India", "Kerala", "Kochi"),
    ("India", "Karnataka", "Bengaluru"),
    ("Germany", "Berlin", "Berlin"),
    ("United States", "California", "San Jose"),
]


def pdf_file(filename, text):
    """A small, valid one page PDF."""
    stream = f"BT /F1 18 Tf 60 750 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (
        len(objects) + 1,
        xref,
    )
    return ContentFile(out, name=filename)


class Command(BaseCommand):
    help = "Seed the recruitment app with demo data for testing."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force", action="store_true", help="Run it although DEBUG is off."
        )

    def handle(self, *args, **options):
        if not settings.DEBUG and not options["force"]:
            raise CommandError(
                "This adds demo recruitments to the data. Use --force to run it here."
            )
        if Recruitment.default.filter(title__startswith="Demo - ").exists():
            self.stdout.write("Recruitment demo data already exists. Nothing to do.")
            return
        with override_settings(
            EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend"
        ), transaction.atomic():
            self.seed()
        self.stdout.write(self.style.SUCCESS("Recruitment demo data created."))

    def seed(self):
        rng = random.Random(7)
        today = timezone.localdate()

        companies = list(Company.objects.order_by("pk")[:3])
        if not companies:
            raise CommandError("Create a company first.")
        employees = {
            company.pk: list(
                Employee.objects.entire()
                .filter(is_active=True, employee_work_info__company_id=company)
                .order_by("pk")[:8]
            )
            for company in companies
        }
        if not all(employees.values()):
            raise CommandError("Every company needs at least one active employee.")

        for company in companies:
            RecruitmentGeneralSetting.objects.entire().get_or_create(
                company_id=company,
                defaults={"candidate_self_tracking": True, "show_overall_rating": True},
            )

        skills = [
            Skill.objects.get_or_create(title=title)[0]
            for title in [
                "Python",
                "Django",
                "Javascript",
                "Sales",
                "Seo",
                "Accounting",
            ]
        ]

        reasons = {
            company.pk: [
                RejectReason.objects.create(title=title, company_id=company)
                for title in ["Skill mismatch", "Salary expectation", "No response"]
            ]
            for company in companies
        }

        templates = {}
        for company in companies:
            template = SurveyTemplate.objects.create(
                title=f"Demo screening {company.pk}",
                description="Basic screening questions",
                company_id=company,
            )
            templates[company.pk] = template
            for sequence, (question, kind, choices) in enumerate(
                [
                    ("Are you willing to relocate?", "checkbox", ""),
                    ("Highest qualification?", "options", "Diploma, Bachelor, Master"),
                    ("Years of experience?", "number", ""),
                    ("Why do you want to join us?", "textarea", ""),
                    ("Earliest joining date?", "date", ""),
                ]
            ):
                survey = RecruitmentSurvey.objects.create(
                    question=question, type=kind, options=choices, sequence=sequence
                )
                survey.template_id.add(template)

        candidates = []
        number = 0
        for title, lines, company_index, start, end, flags in RECRUITMENTS:
            company = companies[company_index % len(companies)]
            staff = employees[company.pk]
            positions = {}
            for name, vacancy in lines.items():
                position = (
                    JobPosition.objects.entire().filter(job_position=name).first()
                )
                if position is None:
                    raise CommandError(f"Job position not found: {name}")
                positions[position] = vacancy

            recruitment = Recruitment.objects.create(
                title=title,
                description=f"<p>Demo opening for {', '.join(lines)}.</p>",
                is_event_based=len(lines) > 1,
                company_id=company,
                vacancy=sum(lines.values()),
                start_date=today + timedelta(days=start),
                end_date=today + timedelta(days=end),
                **flags,
            )
            recruitment.open_positions.set(positions)
            recruitment.set_vacancy_lines(positions)
            recruitment.recruitment_managers.set(staff[:2])
            recruitment.skills.set(rng.sample(skills, 3))
            recruitment.survey_templates.add(templates[company.pk])

            stage_objects = {
                stage.stage_type: stage
                for stage in Stage._base_manager.filter(recruitment_id=recruitment)
            }
            for sequence, (name, kind) in enumerate(STAGES, 2):
                stage_objects[kind] = Stage.objects.create(
                    recruitment_id=recruitment,
                    stage=name,
                    stage_type=kind,
                    sequence=sequence,
                )
            for stage in stage_objects.values():
                stage.stage_managers.set(staff[1:3] or staff[:1])

            if flags.get("is_published") is False:
                continue

            kinds = [
                "applied",
                "applied",
                "initial",
                "test",
                "interview",
                "interview",
                "shortlisted",
                "cancelled",
            ]
            if flags.get("closed"):
                kinds = ["shortlisted", "cancelled", "cancelled"]
            position_list = list(positions)
            for index, kind in enumerate(kinds):
                first = FIRST_NAMES[number % len(FIRST_NAMES)]
                last = LAST_NAMES[number % len(LAST_NAMES)]
                number += 1
                country, state, city = rng.choice(PLACES)
                position = position_list[index % len(position_list)]
                candidate = Candidate(
                    name=f"{first} {last}",
                    email=f"{first}.{last}.{number}@example.com".lower(),
                    mobile=f"+91 90000 {number:05d}",
                    recruitment_id=recruitment,
                    job_position_id=position,
                    stage_id=stage_objects[kind],
                    gender=rng.choice(["male", "female", "other"]),
                    source=rng.choice(["application", "software", "other"]),
                    referral_source=rng.choice(
                        ["job_board", "social_media", "company_career_site"]
                    ),
                    referral=staff[-1] if index % 4 == 0 else None,
                    dob=today - timedelta(days=rng.randint(22, 40) * 365),
                    country=country,
                    state=state,
                    city=city,
                    zip=f"{rng.randint(100000, 999999)}",
                    address=f"{rng.randint(1, 200)} Demo Street, {city}",
                    sequence=index,
                    resume=pdf_file(f"{first}_{last}.pdf", f"Resume of {first} {last}"),
                )
                if kind == "shortlisted":
                    candidate.joining_date = today + timedelta(days=14)
                    # Feeds the dashboard's acceptance rate
                    candidate.offer_letter_status = OFFER_STATUSES.get(
                        title, "accepted"
                    )
                candidate.save()
                candidates.append(candidate)

                if kind == "cancelled":
                    rejected = RejectedCandidate.objects.create(
                        candidate_id=candidate,
                        description="Did not meet the requirements for this role.",
                    )
                    rejected.reject_reason_id.add(rng.choice(reasons[company.pk]))

                if kind not in ("applied", "cancelled"):
                    CandidateRating.objects.create(
                        candidate_id=candidate,
                        employee_id=staff[0],
                        rating=rng.randint(2, 5),
                    )
                    StageNote.objects.create(
                        candidate_id=candidate,
                        stage_id=candidate.stage_id,
                        description="Good communication, proceed to the next step.",
                        updated_by=staff[0],
                        candidate_can_view=index % 2 == 0,
                    )

                if kind == "interview" or (kind == "test" and not flags.get("closed")):
                    # Past completed, past missed, and upcoming interviews
                    offset, done = [(-5, True), (-2, False), (0, False), (4, False)][
                        number % 4
                    ]
                    interview = InterviewSchedule.objects.create(
                        candidate_id=candidate,
                        interview_date=today + timedelta(days=offset),
                        interview_time=time(10 + number % 6, 30),
                        description="Technical discussion",
                        completed=done,
                    )
                    interview.employee_id.set(staff[:2])

                if index % 3 == 0:
                    RecruitmentSurveyAnswer.objects.create(
                        candidate_id=candidate,
                        recruitment_id=recruitment,
                        job_position_id=position,
                        answer_json=json.dumps(
                            {
                                "Are you willing to relocate?": "Yes",
                                "Highest qualification?": "Bachelor",
                                "Years of experience?": str(rng.randint(1, 10)),
                                "Why do you want to join us?": "Growth opportunities.",
                            }
                        ),
                    )

        for company in companies:
            own = [c for c in candidates if c.recruitment_id.company_id == company]
            if not own:
                continue
            pool = SkillZone.objects.create(
                title=f"Demo Future Talent {company.pk}",
                description="Promising candidates for later openings",
                company_id=company,
            )
            for candidate in own[2:4]:
                SkillZoneCandidate.objects.create(
                    skill_zone_id=pool,
                    candidate_id=candidate,
                    reason="Strong profile",
                )

        # Adding the candidates creates one document row for each of them
        shortlisted = [c for c in candidates if c.hired]
        for title in ["ID Proof", "Experience Certificate"]:
            request = CandidateDocumentRequest.objects.create(
                title=title, format="pdf", max_size=5
            )
            request.candidate_id.add(*shortlisted)
        documents = CandidateDocument._base_manager.filter(
            candidate_id__in=shortlisted
        ).order_by("pk")
        for index, document in enumerate(documents):
            status = ["requested", "approved", "rejected"][index % 3]
            document.status = status
            if status != "requested" or index % 2:
                document.document = pdf_file("document.pdf", document.title)
            if status == "rejected":
                document.reject_reason = "Scan is not readable."
            document.save()

        self.stdout.write(
            f"  {len(RECRUITMENTS)} recruitments, {len(candidates)} candidates"
        )
