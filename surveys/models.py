"""Employee surveys.

An HR-run survey: a questionnaire built in a constructor, sent to an audience
(everyone, departments, job positions or chosen employees), answered through a
personal link that needs no login, with the answers charted per question.

Two things shape the models:

* **Anonymity that still tells HR who has answered.** Each recipient gets a
  SurveyInvitation with a token; the response is tied to the invitation only
  while it is a draft, so the person can come back to it. Submitting an
  anonymous survey cuts that link inside the same transaction, with the account
  that was signed in and the time of day, and marks the invitation submitted.
  From then on the invitation says "answered" and the
  response says nothing about whom it came from.

* **Groups.** The answers of an anonymous survey reach the results and the export in
  groups (`is_released`): HR sees who has answered, so one answer that joined alone
  would be known to be theirs. For the same reason an anonymous survey takes no more
  questions once somebody has started to answer.

* **Drafts.** Answers are saved as they are typed; a half-finished response is
  a SurveyResponse with is_draft=True, reopened by the same link.

A survey starts blank or from the library: a Questionnaire is one
kept for reuse, and a survey made from it gets a copy of its questions, which
are then changed like any others.
"""

import secrets

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from base.horilla_company_manager import CompanyRowsManager, HorillaCompanyManager
from base.models import Company, Department, JobPosition
from employee.models import Employee
from horilla.models import HorillaModel
from horilla_views.cbv_methods import render_template

TOKEN_BYTES = 32  # 43 url-safe characters

QUESTIONS_ARE_FIXED = _(
    "The questions can no longer be changed: people have started to answer this "
    "anonymous survey, and a new or changed question would be answered only by those "
    "who come later."
)


def _pill(text, colour):
    """A status as a pill, inline-styled like the other modules' badges."""
    return format_html(
        '<span style="background-color:{};color:#fff;padding:3px 10px;'
        'border-radius:999px;font-size:.8rem;font-weight:600;white-space:nowrap">'
        "{}</span>",
        colour,
        text,
    )


def _moment(value):
    """A date and time of the audience list, in the local zone.

    Written the way the survey page writes "closes ...": the locale's short
    format ("11/12/2026 11:35 a.m.") does not fit the column.
    """
    from django.utils import formats

    if not value:
        return "—"
    return formats.date_format(timezone.localtime(value), "d.m.Y H:i")


class Survey(HorillaModel):
    """A questionnaire and whom it goes to."""

    STATUS_DRAFT, STATUS_OPEN, STATUS_CLOSED = "draft", "open", "closed"
    STATUSES = [
        (STATUS_DRAFT, _("Draft")),
        (STATUS_OPEN, _("Open")),
        (STATUS_CLOSED, _("Closed")),
    ]
    AUDIENCE_ALL, AUDIENCE_DEPARTMENTS, AUDIENCE_POSITIONS, AUDIENCE_EMPLOYEES = (
        "all",
        "departments",
        "positions",
        "employees",
    )
    AUDIENCES = [
        (AUDIENCE_ALL, _("All employees")),
        (AUDIENCE_DEPARTMENTS, _("Departments")),
        (AUDIENCE_POSITIONS, _("Job positions")),
        (AUDIENCE_EMPLOYEES, _("Selected employees")),
    ]

    title = models.CharField(max_length=150, verbose_name=_("Title"))
    description = models.TextField(blank=True, verbose_name=_("Description"))
    is_anonymous = models.BooleanField(
        default=True,
        verbose_name=_("Anonymous"),
        help_text=_(
            "Answers are stored without the employee; only who has answered is kept."
        ),
    )
    status = models.CharField(
        max_length=10, choices=STATUSES, default=STATUS_DRAFT, verbose_name=_("Status")
    )
    opens_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Opens at"))
    closes_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Closes at"))
    audience = models.CharField(
        max_length=20,
        choices=AUDIENCES,
        default=AUDIENCE_ALL,
        verbose_name=_("Audience"),
    )
    departments = models.ManyToManyField(
        Department, blank=True, verbose_name=_("Departments")
    )
    job_positions = models.ManyToManyField(
        JobPosition, blank=True, verbose_name=_("Job positions")
    )
    employees = models.ManyToManyField(
        Employee,
        blank=True,
        related_name="surveys_invited_to",
        verbose_name=_("Employees"),
    )
    managers = models.ManyToManyField(
        Employee,
        blank=True,
        related_name="surveys_managed",
        verbose_name=_("Managers"),
        help_text=_(
            "See the results and send reminders without the global permission."
        ),
    )
    company_id = models.ForeignKey(
        Company,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("Company"),
    )

    objects = HorillaCompanyManager("company_id")

    class Meta:
        verbose_name = _("Survey")
        verbose_name_plural = _("Surveys")
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if self.opens_at and self.closes_at and self.closes_at <= self.opens_at:
            raise ValidationError(
                {"closes_at": _("The survey must close after it opens.")}
            )

    # --- state -------------------------------------------------------------

    def is_accepting(self, now=None):
        """Whether an answer may be submitted right now."""
        now = now or timezone.now()
        if self.status != self.STATUS_OPEN:
            return False
        if self.opens_at and now < self.opens_at:
            return False
        if self.closes_at and now > self.closes_at:
            return False
        return True

    def was_opened(self):
        """Whether people were already told what kind of survey this is."""
        return (
            self.status != self.STATUS_DRAFT
            or SurveyInvitation._base_manager.filter(survey=self).exists()
        )

    def questions_are_fixed(self):
        """
        An anonymous survey keeps its questions as they are once somebody has started
        to answer: only the people who come later would answer a new or changed one.
        The order may still change, and a question without answers may go.
        """
        return (
            self.is_anonymous
            and SurveyResponse._base_manager.filter(survey=self).exists()
        )

    def check_questions_may_change(self):
        """
        Raise ValidationError when the questions are fixed. Call it in the
        transaction that stores the question: the survey stays locked until its end,
        so nobody starts to answer in between. ``SurveyQuestion.save()`` does it for
        every new or changed question; only ``bulk_create()`` and ``update()`` do not
        pass there.
        """
        locked = Survey._base_manager.select_for_update().get(pk=self.pk)
        if locked.questions_are_fixed():
            raise ValidationError(QUESTIONS_ARE_FIXED)

    # --- released answers --------------------------------------------------

    def submitted_responses(self):
        return SurveyResponse._base_manager.filter(survey=self, is_draft=False)

    def shown_responses(self):
        """The submitted answers that the results and the export are made of."""
        rows = self.submitted_responses()
        return rows.filter(is_released=True) if self.is_anonymous else rows

    def waiting_count(self):
        """Answers of an anonymous survey that wait for the rest of their group."""
        if not self.is_anonymous:
            return 0
        return self.submitted_responses().filter(is_released=False).count()

    def waiting_message(self):
        """How many answers wait and why, or "" when none does."""
        count = self.waiting_count()
        if not count:
            return ""
        waiting = ngettext(
            "%(count)s answer is waiting.", "%(count)s answers are waiting.", count
        ) % {"count": count}
        why = _(
            "This survey is anonymous, so its answers are shown in groups of at "
            "least %(minimum)s: nobody can tell whose answer came last."
        ) % {"minimum": settings.HORILLA_SURVEY_MIN_ANONYMOUS_ANSWERS}
        return f"{waiting} {why}"

    def release_waiting_answers(self):
        """
        Show the waiting answers once there are enough of them. Call it with the
        survey locked, in the transaction of the submission.
        """
        if self.waiting_count() >= max(
            settings.HORILLA_SURVEY_MIN_ANONYMOUS_ANSWERS, 1
        ):
            self.submitted_responses().filter(is_released=False).update(
                is_released=True
            )

    # --- audience ----------------------------------------------------------

    def audience_employees(self):
        """The active employees the survey goes to, by its audience rule."""
        base = Employee.objects.filter(is_active=True)
        if self.audience == self.AUDIENCE_DEPARTMENTS:
            return base.filter(
                employee_work_info__department_id__in=self.departments.all()
            )
        if self.audience == self.AUDIENCE_POSITIONS:
            return base.filter(
                employee_work_info__job_position_id__in=self.job_positions.all()
            )
        if self.audience == self.AUDIENCE_EMPLOYEES:
            return base.filter(pk__in=self.employees.all())
        return base

    def invite(self):
        """Create the missing invitations for the current audience.

        Returns the new ones.
        """
        existing = set(self.invitations.values_list("employee_id", flat=True))
        new = [
            SurveyInvitation(
                survey=self, employee=employee, token=SurveyInvitation.new_token()
            )
            for employee in self.audience_employees().exclude(pk__in=existing)
        ]
        return SurveyInvitation.objects.bulk_create(new)

    # --- for the list and the detail page -----------------------------------

    def get_detail_url(self):
        return reverse("survey-detail", args=[self.pk])

    def get_update_url(self):
        return reverse("survey-edit", args=[self.pk])

    def get_delete_url(self):
        return f"{reverse('generic-delete')}?model=surveys.Survey&pk={self.pk}"

    def status_badge(self):
        """The status as a pill, inline-styled like the other modules' badges."""
        colour = {
            self.STATUS_DRAFT: "#808080",
            self.STATUS_OPEN: "#3b82f6",
            self.STATUS_CLOSED: "#ef4444",
        }[self.status]
        return _pill(self.get_status_display(), colour)

    def audience_label(self):
        if self.audience == self.AUDIENCE_DEPARTMENTS:
            return (
                ", ".join(str(d) for d in self.departments.all())
                or self.get_audience_display()
            )
        if self.audience == self.AUDIENCE_POSITIONS:
            return (
                ", ".join(p.job_position for p in self.job_positions.all())
                or self.get_audience_display()
            )
        if self.audience == self.AUDIENCE_EMPLOYEES:
            return str(self.employees.count()) + " " + str(_("employees"))
        return self.get_audience_display()

    def invited_count(self):
        return self.invitations.count()

    def answered_count(self):
        return self.invitations.filter(status=SurveyInvitation.STATUS_SUBMITTED).count()

    def answered_label(self):
        total = self.invited_count()
        return (
            f"{self.answered_count()} / {total} ({self.response_rate()}%)"
            if total
            else "—"
        )

    def closes_label(self):
        from django.utils import formats

        return (
            formats.date_format(timezone.localtime(self.closes_at), "d.m.Y")
            if self.closes_at
            else "—"
        )

    def row_actions(self):
        # render_template, not render_to_string: the buttons depend on perms,
        # which only a context made with the request carries
        return render_template("surveys/row_actions.html", {"survey": self})

    # --- numbers -----------------------------------------------------------

    def response_rate(self):
        total = self.invitations.count()
        if not total:
            return 0
        return round(
            100
            * self.invitations.filter(status=SurveyInvitation.STATUS_SUBMITTED).count()
            / total
        )


class SurveyQuestion(HorillaModel):
    """One question of a survey; the options of a choice question are a list."""

    TYPE_TEXT, TYPE_TEXTAREA, TYPE_CHOICE, TYPE_MULTIPLE = (
        "text",
        "textarea",
        "choice",
        "multiple",
    )
    TYPE_RATING, TYPE_LIKERT, TYPE_YES_NO, TYPE_NUMBER, TYPE_DATE = (
        "rating",
        "likert",
        "yes_no",
        "number",
        "date",
    )
    TYPE_NPS = "nps"
    TYPES = [
        (TYPE_TEXT, _("Short text")),
        (TYPE_TEXTAREA, _("Long text")),
        (TYPE_CHOICE, _("Single choice")),
        (TYPE_MULTIPLE, _("Multiple choice")),
        (TYPE_RATING, _("Rating 1–5")),
        (TYPE_NPS, _("Scale 0–10 (NPS)")),
        (TYPE_LIKERT, _("Agreement scale")),
        (TYPE_YES_NO, _("Yes / No")),
        (TYPE_NUMBER, _("Number")),
        (TYPE_DATE, _("Date")),
    ]
    CHOICE_TYPES = (TYPE_CHOICE, TYPE_MULTIPLE)
    LIKERT = [
        ("1", _("Strongly disagree")),
        ("2", _("Disagree")),
        ("3", _("Neutral")),
        ("4", _("Agree")),
        ("5", _("Strongly agree")),
    ]
    RATING_MAX = 5
    NPS_MAX = 10
    # Net Promoter Score: 9-10 promote, 0-6 detract
    NPS_PROMOTER_FROM, NPS_DETRACTOR_TILL = 9, 6

    survey = models.ForeignKey(
        Survey, on_delete=models.CASCADE, related_name="questions"
    )
    sequence = models.PositiveIntegerField(default=0, verbose_name=_("Order"))
    type = models.CharField(
        max_length=10, choices=TYPES, default=TYPE_CHOICE, verbose_name=_("Type")
    )
    question = models.TextField(verbose_name=_("Question"))
    options = models.JSONField(default=list, blank=True, verbose_name=_("Options"))
    is_required = models.BooleanField(default=False, verbose_name=_("Required"))

    objects = HorillaCompanyManager("survey__company_id")

    class Meta:
        verbose_name = _("Survey question")
        verbose_name_plural = _("Survey questions")
        ordering = ["sequence", "id"]

    def __str__(self):
        return self.question[:80]

    def save(self, *args, **kwargs):
        with transaction.atomic():
            self.survey.check_questions_may_change()
            super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.type in self.CHOICE_TYPES:
            options = [str(o).strip() for o in (self.options or []) if str(o).strip()]
            if len(options) < 2:
                raise ValidationError(
                    {
                        "options": _(
                            "A choice question needs at least two options, "
                            "one per line."
                        )
                    }
                )
            if len(set(options)) != len(options):
                raise ValidationError({"options": _("Options must differ.")})
            self.options = options
        else:
            self.options = []

    def choices(self):
        if self.type in self.CHOICE_TYPES:
            return [(o, o) for o in self.options]
        if self.type == self.TYPE_LIKERT:
            return list(self.LIKERT)
        if self.type == self.TYPE_YES_NO:
            return [("yes", _("Yes")), ("no", _("No"))]
        if self.type == self.TYPE_RATING:
            return [(str(i), str(i)) for i in range(1, self.RATING_MAX + 1)]
        if self.type == self.TYPE_NPS:
            return [(str(i), str(i)) for i in range(0, self.NPS_MAX + 1)]
        return []

    def charted(self):
        """Whether the answers are counted into a chart (vs. listed)."""
        return self.type not in (self.TYPE_TEXT, self.TYPE_TEXTAREA, self.TYPE_DATE)


class Questionnaire(HorillaModel):
    """A questionnaire of the library; a survey made from it copies the questions."""

    title = models.CharField(max_length=150, verbose_name=_("Title"))
    description = models.TextField(blank=True, verbose_name=_("Description"))
    is_anonymous = models.BooleanField(
        default=True,
        verbose_name=_("Anonymous"),
        help_text=_("What a survey made from this questionnaire starts with."),
    )
    # [{"type", "question", "options", "is_required"}], in the order asked
    questions = models.JSONField(default=list, blank=True, verbose_name=_("Questions"))
    # Set on the standard questionnaires, so loading them again adds no copies
    code = models.CharField(max_length=50, blank=True, editable=False)
    company_id = models.ForeignKey(
        Company,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("Company"),
    )

    objects = HorillaCompanyManager("company_id")

    class Meta:
        verbose_name = _("Questionnaire")
        verbose_name_plural = _("Questionnaires")
        ordering = ["title"]

    def __str__(self):
        return self.title

    @staticmethod
    def questions_of(survey):
        """The questions of a survey as a questionnaire keeps them."""
        return [
            {
                "type": q.type,
                "question": q.question,
                "options": list(q.options or []),
                "is_required": q.is_required,
            }
            for q in survey.questions.all()
        ]

    def build_questions(self):
        """Unsaved SurveyQuestions of this questionnaire, checked, in order."""
        built = []
        for sequence, item in enumerate(self.questions or [], start=1):
            question = SurveyQuestion(
                sequence=sequence,
                type=item.get("type"),
                question=item.get("question", ""),
                options=list(item.get("options") or []),
                is_required=bool(item.get("is_required")),
            )
            question.clean_fields(exclude=["survey"])
            question.clean()
            built.append(question)
        return built

    def clean(self):
        super().clean()
        try:
            self.build_questions()
        except ValidationError as error:
            raise ValidationError({"questions": error.messages}) from None

    def copy_questions_to(self, survey):
        """Give `survey` this questionnaire's questions, after any it has."""
        with transaction.atomic():
            survey.check_questions_may_change()
            return self._copy_questions_to(survey)

    def _copy_questions_to(self, survey):
        last = (
            survey.questions.order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
        ) or 0
        questions = self.build_questions()
        for question in questions:
            question.survey = survey
            question.sequence += last
        return SurveyQuestion.objects.bulk_create(questions)

    def question_rows(self):
        """For the library page: each question with its type as a person reads it."""
        return [
            {
                "question": q.question,
                "type": q.get_type_display(),
                "options": q.options,
                "is_required": q.is_required,
            }
            for q in self.build_questions()
        ]

    def question_count(self):
        return len(self.questions or [])

    # --- for the library's cards, list and detail ------------------------------

    def question_count_label(self):
        count = self.question_count()
        return ngettext("%(count)s question", "%(count)s questions", count) % {
            "count": count
        }

    def anonymity_label(self):
        return _("Anonymous") if self.is_anonymous else _("Not anonymous")

    def get_detail_url(self):
        return reverse("questionnaire-detail", args=[self.pk])

    def get_update_url(self):
        return reverse("questionnaire-edit", args=[self.pk])

    def get_use_url(self):
        """The create form of a survey, filled in from this questionnaire."""
        return f"{reverse('survey-create')}?questionnaire={self.pk}"

    def get_delete_url(self):
        return f"{reverse('generic-delete')}?model=surveys.Questionnaire&pk={self.pk}"

    def questions_html(self):
        return render_template(
            "surveys/library/questions.html", {"questionnaire": self}
        )

    def row_actions(self):
        return render_template(
            "surveys/library/row_actions.html", {"questionnaire": self}
        )

    def detail_actions(self):
        return render_template(
            "surveys/library/detail_actions.html", {"questionnaire": self}
        )


class SurveyInvitation(HorillaModel):
    """One employee's personal link, and whether they have answered."""

    STATUS_INVITED, STATUS_STARTED, STATUS_SUBMITTED = "invited", "started", "submitted"
    STATUSES = [
        (STATUS_INVITED, _("Invited")),
        (STATUS_STARTED, _("Started")),
        (STATUS_SUBMITTED, _("Submitted")),
    ]

    survey = models.ForeignKey(
        Survey, on_delete=models.CASCADE, related_name="invitations"
    )
    employee = models.ForeignKey(
        Employee, on_delete=models.CASCADE, related_name="survey_invitations"
    )
    token = models.CharField(max_length=64, unique=True, editable=False)
    status = models.CharField(
        max_length=10,
        choices=STATUSES,
        default=STATUS_INVITED,
        verbose_name=_("Status"),
    )
    sent_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Sent at"))
    reminded_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Reminded at")
    )
    submitted_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Submitted at")
    )

    objects = HorillaCompanyManager("survey__company_id")

    class Meta:
        verbose_name = _("Survey invitation")
        verbose_name_plural = _("Survey invitations")
        unique_together = [("survey", "employee")]

    def __str__(self):
        return f"{self.survey} → {self.employee}"

    @staticmethod
    def new_token():
        return secrets.token_urlsafe(TOKEN_BYTES)

    def submitted(self):
        return self.status == self.STATUS_SUBMITTED

    # --- for the audience list -------------------------------------------------

    def status_badge(self):
        colour = {
            self.STATUS_INVITED: "#808080",
            self.STATUS_STARTED: "#f59e0b",
            self.STATUS_SUBMITTED: "#22c55e",
        }[self.status]
        return _pill(self.get_status_display(), colour)

    def department_label(self):
        return str(self.employee.get_department() or "—")

    def sent_label(self):
        return _moment(self.sent_at)

    def reminded_label(self):
        return _moment(self.reminded_at)

    def submitted_label(self):
        return _moment(self.submitted_at)


class SurveyResponse(HorillaModel):
    """A set of answers.

    A draft knows its invitation; a submitted anonymous one does not.
    """

    survey = models.ForeignKey(
        Survey, on_delete=models.CASCADE, related_name="responses"
    )
    invitation = models.OneToOneField(
        SurveyInvitation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="response",
    )
    is_draft = models.BooleanField(default=True, verbose_name=_("Draft"))
    # Used for anonymous surveys only, see Survey.release_waiting_answers
    is_released = models.BooleanField(
        default=False, editable=False, verbose_name=_("Shown in the results")
    )
    started_at = models.DateTimeField(auto_now_add=True)
    submitted_at = models.DateTimeField(
        null=True, blank=True, verbose_name=_("Submitted at")
    )

    objects = HorillaCompanyManager("survey__company_id")

    class Meta:
        verbose_name = _("Survey response")
        verbose_name_plural = _("Survey responses")

    def __str__(self):
        return f"{self.survey} #{self.pk}"

    def answers_by_question(self):
        return {a.question_id: a.value for a in self.answers.all()}


class SurveyAnswer(models.Model):
    """The value given to one question: a string, a list of strings, or a number."""

    response = models.ForeignKey(
        SurveyResponse, on_delete=models.CASCADE, related_name="answers"
    )
    question = models.ForeignKey(
        SurveyQuestion, on_delete=models.CASCADE, related_name="answers"
    )
    value = models.JSONField(null=True, blank=True)
    objects = CompanyRowsManager("response__survey__company_id")

    class Meta:
        verbose_name = _("Survey answer")
        verbose_name_plural = _("Survey answers")
        unique_together = [("response", "question")]

    def __str__(self):
        # Without the value: lists such as the delete dialog print this.
        return f"{self._meta.verbose_name} #{self.pk}"
