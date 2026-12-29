from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own

"""
methods.py

This page is used to write reusable methods.

"""


def is_stagemanager(request):
    """
    This method is used to check stage manager, if the employee is also
    recruitment manager it returns true
    """
    try:
        employee = request.user.employee_get
        return employee.recruitment_set.exists() or employee.stage_set.exists()
    except Exception:
        return False


def is_recruitmentmanager(request):
    """
    This method is used to check the employee is recruitment manager or not
    """
    try:
        employee = request.user.employee_get
        return employee.recruitment_set.exists()
    except Exception:
        return False


def stage_manages(request, stage):
    """
    This method is used to check the employee manager to this stage."""
    try:
        employee = request.user.employee_get

        return (
            stage.stage_manager.filter(id=employee.id).exists()
            or stage.recruitment_id.recruitment_managers.filter(id=employee.id).exists()
        )
    except Exception:
        return False


def recruitment_manages(request, recruitment):
    """
    This method is used to check the employee is manager to the current recruitment
    """
    try:
        employee = request.user.employee_get
        return recruitment.recruitment_managers.filter(id=employee.id).exists()
    except Exception:
        return False


def in_all_managers(request):
    """
    Check the user in any recruitment/onboarding related managers
    """
    return (
        request.user.employee_get.stage_set.exists()
        or request.user.employee_get.recruitment_set.exists()
        or request.user.employee_get.onboardingstage_set.exists()
        or request.user.employee_get.onboarding_task.exists()
    )


def works_on_recruitment(user, recruitment):
    """
    Is the user a manager of this recruitment, or of a stage in it?
    """
    employee = getattr(user, "employee_get", None)
    if employee is None or recruitment is None:
        return False
    return (
        recruitment.recruitment_managers.filter(pk=employee.pk).exists()
        or recruitment.stage_set.filter(stage_managers=employee).exists()
    )


def visible_recruitments(user, queryset=None):
    """The recruitments ``user`` may read: all of them with the view permission,
    otherwise the ones they manage or have a stage in."""
    from django.db.models import Q

    from recruitment.models import Recruitment

    queryset = Recruitment.objects.all() if queryset is None else queryset
    if holds_everywhere(user, "recruitment.view_recruitment"):
        return queryset
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return queryset.none()
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            Q(recruitment_managers=employee) | Q(stage_set__stage_managers=employee)
        ).distinct(),
        "recruitment.view_recruitment",
    )


def can_view_recruitment(user, recruitment):
    """The single-record form of ``visible_recruitments``."""
    if recruitment is None:
        return False
    return holds_permission_on(
        user, "recruitment.view_recruitment", recruitment
    ) or works_on_recruitment(user, recruitment)


def counted_candidates(user, queryset=None):
    """
    The candidates the figures of the dashboards count: those of the
    recruitments ``user`` may read. For names use ``visible_candidates``.
    """
    from recruitment.models import Candidate

    queryset = Candidate.objects.all() if queryset is None else queryset
    if holds_everywhere(user, "recruitment.view_recruitment"):
        return queryset
    return rows_or_own(
        user,
        queryset,
        queryset.filter(recruitment_id__in=visible_recruitments(user).values("pk")),
        "recruitment.view_recruitment",
    )


def visible_candidates(user, queryset=None):
    """The candidates ``user`` may read: all of them with the view permission,
    otherwise those of the recruitments they manage (as recruitment manager or as
    a stage manager of that recruitment)."""
    from django.db.models import Q

    from recruitment.models import Candidate

    queryset = Candidate.objects.all() if queryset is None else queryset
    if holds_everywhere(user, "recruitment.view_candidate"):
        return queryset
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return queryset.none()
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            Q(recruitment_id__recruitment_managers=employee)
            | Q(recruitment_id__stage_set__stage_managers=employee)
        ).distinct(),
        "recruitment.view_candidate",
    )


def can_view_candidate(user, candidate):
    """The single-record form of ``visible_candidates``."""
    if candidate is None:
        return False
    return visible_candidates(
        user, type(candidate).objects.filter(pk=candidate.pk)
    ).exists()


def with_readable_mail_log(user, candidates):
    """
    Those of ``candidates`` whose mail log ``user`` may read. The log knows only
    the address a mail went to. Without the view permission a candidate is left
    out when an employee, or another candidate the user may not view, has the
    same address: the mails could be theirs.
    """
    from django.db.models import Q

    from employee.models import Employee
    from recruitment.models import Candidate

    candidates = [candidate for candidate in candidates if candidate.email]
    allowed = {
        candidate.pk
        for candidate in candidates
        if holds_permission_on(user, "recruitment.view_candidate", candidate)
    }
    if len(allowed) == len(candidates):
        return candidates

    own, personal, work = Q(), Q(), Q()
    for address in {candidate.email for candidate in candidates}:
        own |= Q(email__iexact=address)
        personal |= Q(email__iexact=address)
        work |= Q(employee_work_info__email__iexact=address)
    # Every company counts, and archived records too.
    employees = Employee.objects.entire()
    taken = {
        address.lower()
        for address in [
            *employees.filter(personal).values_list("email", flat=True),
            *employees.filter(work).values_list("employee_work_info__email", flat=True),
        ]
    }
    everyone = Candidate.objects.entire()
    hidden = {}
    for pk, address in (
        everyone.filter(own)
        .exclude(pk__in=visible_candidates(user, everyone).values("pk"))
        .values_list("pk", "email")
    ):
        hidden.setdefault(address.lower(), set()).add(pk)
    return [
        candidate
        for candidate in candidates
        if candidate.pk in allowed
        or candidate.email.lower() not in taken
        and not hidden.get(candidate.email.lower(), set()) - {candidate.pk}
    ]


def mail_belongs_to(user, candidate, log):
    """May this mail, sent to the address of ``candidate``, be one of theirs? A
    mail from before the record existed went to somebody else."""
    return holds_permission_on(user, "recruitment.view_candidate", candidate) or bool(
        candidate.created_at and log.created_at >= candidate.created_at
    )


def candidate_mail_log(user, candidate):
    """The mails sent to ``candidate`` that ``user`` may read, newest first."""
    from base.models import EmailLog

    if not with_readable_mail_log(user, [candidate]):
        return EmailLog.objects.none()
    logs = EmailLog.objects.filter(to__iexact=candidate.email).order_by("-created_at")
    if holds_permission_on(user, "recruitment.view_candidate", candidate):
        return logs
    if not candidate.created_at:
        return logs.none()
    return logs.filter(created_at__gte=candidate.created_at)


def can_manage_candidate_notes(request, candidate, perm="recruitment.change_stagenote"):
    """
    May the user change the notes (and their files) of this candidate? The
    permission holder, a manager of the candidate's recruitment, or a stage
    manager in that recruitment.
    """
    if candidate is None:
        return False
    if holds_permission_on(request.user, perm, candidate):
        return True
    return works_on_recruitment(request.user, candidate.recruitment_id)


def can_change_note(request, note, perm="recruitment.change_stagenote"):
    """
    May the user change or delete this note? Its author, or whoever may manage
    the notes of its candidate.
    """
    if note is None:
        return False
    employee = getattr(request.user, "employee_get", None)
    if employee is not None and note.updated_by_id == employee.pk:
        return True
    return can_manage_candidate_notes(request, note.candidate_id, perm)


def is_interviewer_of(user, candidate):
    """
    Whether somebody else scheduled the user as an interviewer of this
    candidate. An interview the user scheduled themselves does not count.
    """
    employee = getattr(user, "employee_get", None)
    if employee is None or candidate is None:
        return False
    return (
        candidate.candidate_interview.filter(employee_id=employee)
        .exclude(created_by=user.pk)
        .exists()
    )


def can_rate_candidate(request, candidate, perm="recruitment.add_candidaterating"):
    """
    May the user rate this candidate? The permission holder, a manager or stage
    manager of the candidate's recruitment, or one of the interviewers.
    """
    return can_manage_candidate_notes(request, candidate, perm) or is_interviewer_of(
        request.user, candidate
    )


def can_save_interview(request, candidate, interview=None):
    """
    May the user schedule an interview with ``candidate``, or save ``interview``
    for them? They must manage the candidate, and the interview's current
    candidate too. An interviewer may change an interview, not its candidate.
    """

    def manages(target):
        return any(
            can_manage_candidate(request, target, perm)
            for perm in (
                "recruitment.add_interviewschedule",
                "recruitment.change_interviewschedule",
            )
        )

    if interview is None:
        return manages(candidate)
    if manages(interview.candidate_id) and manages(candidate):
        return True
    employee = getattr(request.user, "employee_get", None)
    return bool(
        employee
        and interview.candidate_id == candidate
        and interview.employee_id.filter(pk=employee.pk).exists()
    )


def can_view_interview(user, interview):
    """
    May the user open this interview? The view permission, its interviewers, or
    somebody who works on the candidate's recruitment.
    """
    if interview is None:
        return False
    if holds_permission_on(user, "recruitment.view_interviewschedule", interview):
        return True
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return False
    return interview.employee_id.filter(
        pk=employee.pk
    ).exists() or works_on_recruitment(user, interview.candidate_id.recruitment_id)


def can_manage_note_file(request, stage_file, perm="recruitment.change_stagenote"):
    """The same rule for a note file, through the notes it is attached to."""
    from recruitment.models import StageNote

    notes = StageNote.objects.filter(stage_files=stage_file).select_related(
        "candidate_id"
    )
    if not notes:
        # A file on no note has no candidate: permission holders only.
        return holds_permission_on(request.user, perm, stage_file)
    return any(
        can_manage_candidate_notes(request, note.candidate_id, perm) for note in notes
    )


def can_manage_recruitment(request, recruitment, perm="recruitment.change_recruitment"):
    """
    May the user change this recruitment? The permission holder or one of its
    recruitment managers.
    """
    if recruitment is None:
        return False
    if holds_permission_on(request.user, perm, recruitment):
        return True
    return recruitment_manages(request, recruitment)


def can_manage_candidate(request, candidate, perm="recruitment.change_candidate"):
    """
    May the user act on this candidate (reject, mail, convert)? The permission
    holder, a manager of the candidate's recruitment, or a stage manager in it.
    """
    return can_manage_candidate_notes(request, candidate, perm)


def can_move_candidate(request, candidate, stage=None):
    """
    May the user move this candidate to ``stage`` (or reorder it when no stage
    is given)? The target stage must belong to the candidate's recruitment.
    The mover holds ``recruitment.change_candidate``, manages the
    recruitment, or manages the stage the candidate is in now.
    """
    if candidate is None:
        return False
    if stage is not None and stage.recruitment_id_id != candidate.recruitment_id_id:
        return False
    if holds_permission_on(request.user, "recruitment.change_candidate", candidate):
        return True
    employee = getattr(request.user, "employee_get", None)
    if employee is None or candidate.recruitment_id is None:
        return False
    if recruitment_manages(request, candidate.recruitment_id):
        return True
    current = candidate.stage_id
    return bool(current and current.stage_managers.filter(pk=employee.pk).exists())


def manageable_candidates(request, perm="recruitment.change_candidate", queryset=None):
    """
    The candidates the user may act on: all of them for the permission holder,
    otherwise those of the recruitments the user manages or has a stage in.
    ``queryset`` defaults to the active candidates.
    """
    from django.db.models import Q

    from recruitment.models import Candidate

    candidates = Candidate.objects.all() if queryset is None else queryset
    if holds_everywhere(request.user, perm):
        return candidates
    employee = getattr(request.user, "employee_get", None)
    if employee is None:
        return candidates.none()
    return rows_or_own(
        request.user,
        candidates,
        candidates.filter(
            Q(recruitment_id__recruitment_managers=employee)
            | Q(recruitment_id__stage_set__stage_managers=employee)
        ).distinct(),
        perm,
    )


def visible_pool_candidates(user, queryset=None):
    """
    The talent pool entries the user may read: all of them with their view
    permission, otherwise those of the candidates they may read.
    """
    from recruitment.models import SkillZoneCandidate

    queryset = SkillZoneCandidate.objects.all() if queryset is None else queryset
    if holds_everywhere(user, "recruitment.view_skillzonecandidate"):
        return queryset
    return rows_or_own(
        user,
        queryset,
        queryset.filter(candidate_id__in=visible_candidates(user).values("pk")),
        "recruitment.view_skillzonecandidate",
    )


def can_manage_talent_pool(request, pool, perm):
    """
    May the user change this talent pool? The permission holder, or a manager
    of a recruitment or stage when every candidate in the pool is theirs.
    """
    from recruitment.models import Candidate, SkillZoneCandidate

    if pool is None:
        return False
    if holds_permission_on(request.user, perm, pool):
        return True
    if not is_stagemanager(request):
        return False
    own = manageable_candidates(request, perm, Candidate.objects.entire())
    return (
        not SkillZoneCandidate.objects.entire()
        .filter(skill_zone_id=pool)
        .exclude(candidate_id__in=own.values("pk"))
        .exists()
    )


def visible_survey_questions(user, queryset=None):
    """
    The survey questions the user may read: all of them with the view
    permission, otherwise those of the recruitments they are a manager of.
    """
    from recruitment.models import RecruitmentSurvey

    queryset = RecruitmentSurvey.objects.all() if queryset is None else queryset
    if holds_everywhere(user, "recruitment.view_recruitmentsurvey"):
        return queryset
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            template_id__recruitment__recruitment_managers=getattr(
                user, "employee_get", None
            )
        ).distinct(),
        "recruitment.view_recruitmentsurvey",
    )


def visible_survey_templates(user, queryset=None):
    """The same rule for the survey templates."""
    from recruitment.models import SurveyTemplate

    queryset = SurveyTemplate.objects.all() if queryset is None else queryset
    if holds_everywhere(
        user, "recruitment.view_recruitmentsurvey", "recruitment.view_surveytemplate"
    ):
        return queryset
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            recruitment__recruitment_managers=getattr(user, "employee_get", None)
        ).distinct(),
        "recruitment.view_recruitmentsurvey",
        "recruitment.view_surveytemplate",
    )


def is_own_candidate(user, candidate):
    """
    The candidate works here now and is ``user``, who therefore does not decide on the
    documents (a superuser may).
    """
    from horilla.own_request import may_decide

    person = getattr(candidate, "converted_employee_id", None)
    return person is not None and not may_decide(user, person)


def decide_candidate_document(user, document, status, reason=None):
    """
    Approve or reject the document of a candidate. Returns the text of a refusal, or
    None. The same decision is not taken twice. A candidate who works here now does not
    decide on the own documents (a superuser may, and it is recorded).
    """
    from django.db import transaction
    from django.utils.translation import gettext as _

    from horilla.own_request import OWN_REQUEST, decide
    from recruitment.models import CandidateDocument

    with transaction.atomic():
        document = CandidateDocument._base_manager.select_for_update().get(
            pk=document.pk
        )
        if not document.document:
            return _("No document uploaded")
        if document.status == status:
            return _("The document is already %(status)s.") % {
                "status": document.get_status_display()
            }
        # The person the document is about, as the rule for own requests looks it up.
        document.employee_id = document.candidate_id.converted_employee_id
        if not decide(user, document, status):
            return OWN_REQUEST
        document.status = status
        if status == "rejected":
            document.reject_reason = reason
        document.save()
    return None
