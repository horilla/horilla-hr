"""
Per-file authorization for protected_media.

Every file field of the installed apps has an entry in ``MEDIA_RULES`` that says
who may read its files. A requested path is resolved to the record that holds
the file, and the rule of that field decides, using the same helper the screens
of that record use wherever there is one.

A path is refused when no record holds it, or when its field has no rule.
Superusers may read such files, so that nothing is lost out of sight after an
upgrade. Credential files are served to nobody.

Two principles keep the rules narrow:

* the decision is made on the record that owns the file. Rows that merely point
  at that record (a rating, a request, a note) give no right to its files;
* a permission counts only for records of the company the user is working in, as
  on the list screens. Taking part in a record (its employee, their reporting
  manager, an assignee) counts everywhere.

An add-on app registers its own fields with ``register_media_rule``.
"""

import copy
import json
import re
from types import SimpleNamespace

from django.apps import apps
from django.db import models

from horilla.company_scope import all_my_companies, holds_permission_on

# Files rendered to every signed-in employee across the UI (avatars, icons,
# announcement and policy attachments). They carry no per-record access rule.
OPEN_MEDIA_PREFIXES = (
    "employee/employee/employee_profile/",
    "leave/leavetype/icon/",
    "base/company/icon/",
    "base/attachment/",
    "employee/policymultiplefile/",
    "employee/policies/",
    "onboarding/onboardingcandidate/profile/",
    "onboarding/onboardingportal/profile/",
    "employee/profile/",
)

# Folders that hold keys for other services, now or in earlier versions. Kept as
# folders too, because a replaced file stays on disk without a record.
CREDENTIAL_MEDIA_PREFIXES = (
    "gdrive_oauth_credentials_file/",
    "gdrive_service_account_file/",
)

# Survey uploads are stored without a file field of their own: the answers
# carry the path, and only one of several files is also kept in a field.
SURVEY_MEDIA_PREFIX = "recruitment_attachment/"

_registry_cache = None


# -- building blocks -------------------------------------------------------


def _employee_of(user):
    return getattr(user, "employee_get", None)


def _in_company(record):
    """Whether the company filter of the current request includes the record."""
    return type(record).objects.filter(pk=record.pk).exists()


def _scoped(user, record):
    """
    The user as far as ``record`` is concerned: unchanged inside the company
    they work in, otherwise a copy that holds no permission and can only have
    access by taking part in the record.
    """
    inside = _in_company(record)
    if inside and not all_my_companies(user):
        return user
    participant = copy.copy(user)
    if inside:
        participant.has_perm = lambda perm, obj=None: holds_permission_on(
            user, perm, record
        )
        return participant
    participant.is_superuser = False
    participant.has_perm = lambda perm, obj=None: False
    return participant


def _has_any_perm(user, perms):
    return any(user.has_perm(perm) for perm in perms)


def _of(attribute, rule):
    """``rule`` applied to the record that ``attribute`` points at."""

    def _rule(user, record):
        owner = getattr(record, attribute, None)
        return owner is not None and rule(user, owner)

    return _rule


def _attached_to(*links):
    """
    For files kept in a table of their own: the uploader, or whoever may read a
    record the file is attached to. Each link is (model, many-to-many field,
    rule for that model). Only the application attaches files; no form takes
    the id of an existing one.
    """

    def _rule(user, record):
        if _is_uploader(user, record):
            return True
        for label, field_name, rule in links:
            if not _is_model_installed(label):
                continue
            parents = apps.get_model(label)._base_manager.filter(
                **{field_name: record.pk}
            )
            if any(rule(user, parent) for parent in parents):
                return True
        return False

    return _rule


def _is_model_installed(label):
    try:
        apps.get_model(label)
    except LookupError:
        return False
    return True


def _is_uploader(user, record):
    """Only for rows that are created together with their file."""
    created_by = getattr(record, "created_by_id", None)
    return created_by is not None and created_by == user.pk


def _uploader_or(rule):
    return lambda user, record: _is_uploader(user, record) or rule(user, record)


# -- rules -----------------------------------------------------------------


def _nobody(user, record):
    return False


def _signed_in(user, record):
    return True


def _employee_file(*perms, allow_self=True):
    """
    A file about one employee: a permission holder, the employee's reporting
    manager and, unless the screens keep it from them, the employee.
    """

    def _rule(user, employee):
        from horilla.decorators import can_act_on_employee

        viewer = _scoped(user, employee)
        return any(
            can_act_on_employee(viewer, employee, perm, allow_self) for perm in perms
        )

    return _rule


def _disciplinary_action(user, action):
    from employee.models import Employee

    rule = _employee_file("employee.view_disciplinaryaction")
    people = Employee._base_manager.filter(disciplinaryaction=action)
    return any(rule(user, employee) for employee in people)


def _face_photo(user, record):
    """The employee, their own reporting manager, or a face detection administrator."""
    target, employee = record.employee_id, _employee_of(user)
    if target == employee:
        return True
    work_info = getattr(target, "employee_work_info", None)
    if work_info and work_info.reporting_manager_id_id == employee.pk:
        return True
    return _scoped(user, target).has_perm("facedetection.change_facedetection")


def _leave(perm, comment_perm=None):
    """Any kind of leave request: includes the managers of its approval chain."""

    def _rule(user, leave_request):
        from leave.views import _may_act_on_leave_request

        request = SimpleNamespace(user=_scoped(user, leave_request))
        return any(
            _may_act_on_leave_request(request, leave_request, name, owner_allowed=True)
            for name in (perm, comment_perm)
            if name
        )

    return _rule


def _shift_request(user, shift_request):
    from base.methods import can_view_shift_request

    return can_view_shift_request(_scoped(user, shift_request), shift_request)


def _reimbursement(user, reimbursement):
    from payroll.methods.access import can_view_reimbursement

    return can_view_reimbursement(_scoped(user, reimbursement), reimbursement)


def _asset_assignment(user, assignment):
    if assignment.assigned_by_employee_id == _employee_of(user):
        return True
    rule = _employee_file("asset.view_assetassignment")
    return rule(user, assignment.assigned_to_employee_id)


def _asset(user, asset):
    return asset.owner == _employee_of(user) or _has_any_perm(
        _scoped(user, asset), ("asset.view_asset", "asset.view_assetreport")
    )


def _ticket(user, ticket):
    from helpdesk.methods import can_view_ticket

    return can_view_ticket(SimpleNamespace(user=_scoped(user, ticket)), ticket)


def _ticket_attachment(user, attachment):
    comment = attachment.comment
    ticket = attachment.ticket or (comment and comment.ticket)
    return ticket is not None and _ticket(user, ticket)


def _offboarding_employee(user, offboarding_employee):
    from offboarding.scope import can_manage_offboarding_employee

    return can_manage_offboarding_employee(
        _scoped(user, offboarding_employee),
        offboarding_employee,
        "offboarding.view_offboardingnote",
    )


def _project(user, project):
    from project.methods import can_view_project

    return can_view_project(_scoped(user, project), project)


def _task(user, task):
    from project.methods import can_view_task

    return can_view_task(_scoped(user, task), task)


def _import_job(user, job):
    """The person who ran the import, while they may still import that data."""
    from master_import.datasets import get_dataset

    dataset = get_dataset(job.dataset)
    return (
        job.created_by_id == user.pk
        and dataset is not None
        and user.has_perm(dataset.permission)
    )


def _candidate(*perms):
    """
    A file of a candidate: whoever may open the candidate in recruitment or,
    once they are there, in onboarding, and holders of ``perms``.
    """

    def _rule(user, candidate):
        from recruitment.methods import can_view_candidate

        if can_view_candidate(user, candidate):
            return True
        if _has_any_perm(_scoped(user, candidate), perms):
            return True
        if getattr(candidate, "onboarding_stage", None) is None:
            return False
        from onboarding.access import can_view_onboarding_candidate

        return can_view_onboarding_candidate(user, candidate)

    return _rule


def _candidate_resume(user, candidate):
    """
    Also the interviewers of the candidate, and the talent pool viewers when the
    candidate is in a pool. Rows the user made themselves do not count.
    """
    from recruitment.methods import is_interviewer_of

    # The pipeline, open with this permission, links the resume.
    rule = _candidate("recruitment.view_recruitment")
    if rule(user, candidate) or is_interviewer_of(user, candidate):
        return True
    return (
        _scoped(user, candidate).has_perm("recruitment.view_skillzone")
        and candidate.skillzonecandidate_set.exclude(created_by=user.pk).exists()
    )


def _recruitment(user, recruitment):
    """Resumes uploaded for a recruitment: its managers and stage managers, and
    those who may add candidates."""
    employee = _employee_of(user)
    return (
        _has_any_perm(
            _scoped(user, recruitment),
            (
                "recruitment.view_resume",
                "recruitment.view_candidate",
                "recruitment.add_candidate",
            ),
        )
        or recruitment.recruitment_managers.filter(pk=employee.pk).exists()
        or recruitment.stage_set.filter(stage_managers=employee).exists()
    )


_leave_request = _leave("leave.view_leaverequest", "leave.view_leaverequestcomment")
_leave_allocation = _leave(
    "leave.view_leaveallocationrequest", "leave.view_leaveallocationrequestcomment"
)
_compensatory_leave = _leave(
    "leave.view_compensatoryleaverequest",
    "leave.view_compensatoryleaverequestcomment",
)
_resignation = _employee_file(
    "offboarding.view_resignationletter", "offboarding.change_resignationletter"
)

# "app.Model.field" -> rule(user, record holding the file)
MEDIA_RULES = {
    "additional_info.AdditionalInfoValue.value_file": _of(
        "employee_id",
        _employee_file(
            "employee.view_employee", "additional_info.view_additionalinfovalue"
        ),
    ),
    "asset.AssetDocuments.file": _uploader_or(
        _of("asset_report", _of("asset_id", _asset))
    ),
    "asset.ReturnImages.image": _attached_to(
        ("asset.AssetAssignment", "assign_images", _asset_assignment),
        ("asset.AssetAssignment", "return_images", _asset_assignment),
    ),
    "attendance.AttendanceRequestFile.file": _attached_to(
        (
            "attendance.AttendanceRequestComment",
            "files",
            _of(
                "request_id",
                _of("employee_id", _employee_file("attendance.view_attendance")),
            ),
        ),
    ),
    "base.Attachment.file": _signed_in,
    "base.BaserequestFile.file": _attached_to(
        ("base.ShiftRequestComment", "files", _of("request_id", _shift_request)),
        (
            "base.WorkTypeRequestComment",
            "files",
            _of(
                "request_id",
                _of("employee_id", _employee_file("base.view_worktyperequest")),
            ),
        ),
    ),
    "base.Company.icon": _signed_in,
    "employee.DisciplinaryAction.attachment": _disciplinary_action,
    "employee.Employee.employee_profile": _signed_in,
    # Notes are written about an employee, who does not see them.
    "employee.NoteFiles.files": _attached_to(
        (
            "employee.EmployeeNote",
            "note_files",
            _of(
                "employee_id",
                _employee_file("employee.view_employeenote", allow_self=False),
            ),
        ),
    ),
    "employee.PolicyMultipleFile.attachment": _signed_in,
    "facedetection.EmployeeFaceDetection.image": _face_photo,
    "facedetection.FaceRegistrationRequest.image": _face_photo,
    "helpdesk.Attachment.file": _uploader_or(_ticket_attachment),
    "horilla_backup.GoogleDriveBackup.oauth_credentials_file": _nobody,
    "horilla_documents.Document.document": _of(
        "employee_id", _employee_file("horilla_documents.view_document")
    ),
    "horilla_firma.FirmaSignatureRequest.signed_document": _of(
        "candidate_id", _candidate()
    ),
    "leave.LeaveAllocationRequest.attachment": _leave_allocation,
    "leave.LeaveRequest.attachment": _leave_request,
    "leave.LeaveType.icon": _signed_in,
    "leave.LeaverequestFile.file": _attached_to(
        ("leave.LeaverequestComment", "files", _of("request_id", _leave_request)),
        (
            "leave.LeaveallocationrequestComment",
            "files",
            _of("request_id", _leave_allocation),
        ),
        (
            "leave.CompensatoryLeaverequestComment",
            "files",
            _of("request_id", _compensatory_leave),
        ),
    ),
    "master_import.ImportJob.error_file": _import_job,
    "master_import.ImportJob.file": _import_job,
    "offboarding.OffboardingStageMultipleFile.attachment": _attached_to(
        (
            "offboarding.OffboardingNote",
            "attachments",
            _of("employee_id", _offboarding_employee),
        ),
        (
            "offboarding.ExitReason",
            "attachments",
            _of("offboarding_employee_id", _offboarding_employee),
        ),
    ),
    "offboarding.ResignationFile.file": _attached_to(
        (
            "offboarding.ResignationComment",
            "files",
            _of("request_id", _of("employee_id", _resignation)),
        ),
    ),
    "onboarding.OnboardingPortal.profile": _signed_in,
    "payroll.Contract.contract_document": _of(
        "employee_id", _employee_file("payroll.view_contract")
    ),
    "payroll.Reimbursement.attachment": _reimbursement,
    "payroll.ReimbursementFile.file": _attached_to(
        (
            "payroll.ReimbursementrequestComment",
            "files",
            _of("request_id", _reimbursement),
        ),
    ),
    "payroll.ReimbursementMultipleAttachment.attachment": _attached_to(
        ("payroll.Reimbursement", "other_attachments", _reimbursement),
    ),
    "project.Project.document": _project,
    "project.Task.document": _task,
    # Shown on the public recruitment pages.
    "recruitment.Candidate.profile": _signed_in,
    "recruitment.Candidate.resume": _candidate_resume,
    "recruitment.CandidateDocument.document": _of(
        "candidate_id", _candidate("recruitment.view_candidatedocument")
    ),
    "recruitment.RecruitmentSurveyAnswer.attachment": _of(
        "candidate_id", _candidate("recruitment.view_recruitmentsurveyanswer")
    ),
    "recruitment.Resume.file": _of("recruitment_id", _recruitment),
    "recruitment.StageFiles.files": _attached_to(
        (
            "recruitment.StageNote",
            "stage_files",
            _of("candidate_id", _candidate("recruitment.view_stagenote")),
        ),
    ),
}


def register_media_rule(label, rule):
    """
    Add the rule for a file field of another app, from its ``AppConfig.ready``.

    ``label`` is ``"app.Model.field"``; ``rule(user, record)`` returns whether
    the user may read the file that ``record`` holds in that field.
    """
    MEDIA_RULES[label] = rule


# -- resolving a path ------------------------------------------------------


def _upload_prefix(model, field):
    """Directory a field's files are stored in, or None if it is not derivable."""
    from horilla.models import upload_path

    if field.upload_to is upload_path:
        return f"{model._meta.app_label}/{model._meta.model_name}/{field.name}/"
    if isinstance(field.upload_to, str) and field.upload_to:
        return field.upload_to.rstrip("/") + "/"
    return None


def file_fields():
    """(model, field name, upload prefix or None) for every file field."""
    global _registry_cache
    if _registry_cache is None:
        entries = []
        for model in apps.get_models():
            if model._meta.proxy or model._meta.auto_created:
                continue
            for field in model._meta.get_fields():
                # A child table shows its parent's fields; the parent has the rule.
                if isinstance(field, models.FileField) and field.model is model:
                    entries.append((model, field.name, _upload_prefix(model, field)))
        _registry_cache = entries
    return _registry_cache


def media_rule_label(model, field_name):
    return f"{model._meta.label}.{field_name}"


def is_open_media(path):
    return path.startswith(OPEN_MEDIA_PREFIXES)


def is_credential_media(path):
    """Whether the path is a stored key that must never leave the server."""
    if is_open_media(path):
        return False
    if path.lower().startswith(CREDENTIAL_MEDIA_PREFIXES):
        return True
    return any(
        model._base_manager.filter(**{field_name: path}).exists()
        for model, field_name, _prefix in file_fields()
        if MEDIA_RULES.get(media_rule_label(model, field_name)) is _nobody
    )


def find_holders(path):
    """
    (record, rule) for the records whose file field holds exactly this path.

    The fields that store files in this folder are asked first. The others are
    asked only when none of those holds it: a file keeps its old folder after an
    upgrade changed where new ones go.
    """
    app_label = path.split("/", 1)[0]
    likely, others = [], []
    for model, field_name, prefix in file_fields():
        near = model._meta.app_label == app_label or (
            prefix and path.startswith(prefix)
        )
        (likely if near else others).append((model, field_name))
    for fields in (likely, others):
        holders = [
            (record, MEDIA_RULES.get(media_rule_label(model, field_name)))
            for model, field_name in fields
            for record in model._base_manager.filter(**{field_name: path})
        ]
        if holders:
            return holders
    return []


def _survey_answers(path):
    """The survey answers that carry this upload in their list of answers."""
    if not _is_model_installed("recruitment.RecruitmentSurveyAnswer"):
        return []
    # The name is stored escaped, so look for a plain part of it and compare
    # the decoded values.
    words = re.findall(r"[A-Za-z0-9]+", path.rsplit("/", 1)[-1])
    if not words:
        return []
    found = []
    rows = apps.get_model("recruitment.RecruitmentSurveyAnswer")._base_manager.filter(
        answer_json__icontains=max(words, key=len)
    )
    for row in rows:
        answers = row.answer_json
        try:
            answers = json.loads(answers) if isinstance(answers, str) else answers
        except ValueError:
            continue
        if not isinstance(answers, dict):
            continue
        if any(isinstance(v, list) and path in v for v in answers.values()):
            found.append(row)
    return found


def _may_read_survey_upload(user, path):
    """
    An answer is text a candidate typed, so a path in it proves little: every
    candidate whose answers name the file must be one the user may open.
    """
    rule = MEDIA_RULES["recruitment.RecruitmentSurveyAnswer.attachment"]
    rows = _survey_answers(path)
    return bool(rows) and all(rule(user, row) for row in rows)


def user_can_access_media(user, path):
    """
    Whether `user` may read the media file at `path` (relative to MEDIA_ROOT).
    """
    if user is None or is_credential_media(path):
        return False
    if getattr(user, "is_superuser", False):
        return True
    if is_open_media(path):
        return True
    if _employee_of(user) is None:
        return False
    holders = find_holders(path)
    if any(rule is not None and rule(user, record) for record, rule in holders):
        return True
    return path.startswith(SURVEY_MEDIA_PREFIX) and _may_read_survey_upload(user, path)
