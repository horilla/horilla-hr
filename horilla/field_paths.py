"""Check field paths that come from a request before they reach the ORM.

Group-by, sorting and similar features accept a field path such as
``employee_id__department`` from the query string. Left unchecked, a path can
walk through relations to a field the signed-in user was never meant to see
(``...__employee_user_id__password``): the value then appears as a group heading
or leaks through the order of the rows. ``validate_field_path`` is the one place
that decides whether such a path is acceptable.

A path is accepted only when every part names a real field of the model reached
so far (never a method, property or private name), it is at most ``MAX_DEPTH``
parts long, and it breaks none of these rules:

* no part looks like a secret (password, token, key, ...) or names the author of an
  anonymous note;
* a known salary or bank-account field is accepted only for a ``user`` who holds
  the permission of ``PAY_PERMISSIONS``;
* the user model is never read into: a path may end on a relation *to* a user
  (it shows the user's name) but may not go on to a user's own fields;
* bank-detail and e-mail-configuration models are never entered;
* payroll models are not entered from another app;
* a to-many relation (a department's employees, a ticket's assignees) may only
  end a path: going on through it reaches other people's rows. The few models in
  ``TO_MANY_CONTINUE_ALLOWED`` may be followed by one last part. A to-one hop,
  including the reverse side of a one-to-one such as ``employee_work_info``, is
  fine anywhere;
* a model the path has already visited may be the last stop (a manager is an
  employee) but the path may not continue into it, because that reaches other
  people's records.

This is a safety net that sits at the bottom of every engine. It does not replace
choosing, per view, which columns a user may group or sort by.
"""

import re

from django.contrib.auth import get_user_model
from django.core.exceptions import FieldDoesNotExist, SuspiciousOperation

MAX_DEPTH = 5
MAX_LENGTH = 200

SECRET_PART = re.compile(
    r"(pass(word|wd)?|secret|token|api_?key|private_?key|credential|otp|salt|"
    r"hash|session|signature)",
    re.IGNORECASE,
)

# Fields that name the author of an anonymous note: nobody reads, groups, sorts or
# exports by them, whatever permission they hold.
ANONYMOUS_PARTS = frozenset({"anonymous_feedback_id"})

# Pay and bank fields, with the permission that opens each of them.
PAY_PERMISSIONS = {
    "basic_salary": "employee.view_employeeworkinformation",
    "salary_hour": "employee.view_employeeworkinformation",
    "wage": "payroll.view_contract",
    "contract_wage": "payroll.view_payslip",
    "account_number": "employee.view_employeebankdetails",
    "bank_name": "employee.view_employeebankdetails",
    "bank_code_1": "employee.view_employeebankdetails",
    "bank_code_2": "employee.view_employeebankdetails",
    "ifsc": "employee.view_employeebankdetails",
    "iban": "employee.view_employeebankdetails",
    "tax_id": "employee.view_employeebankdetails",
}
SENSITIVE_PARTS = frozenset(PAY_PERMISSIONS)

# Models whose rows are never entered from a request-supplied path.
DENIED_MODELS = frozenset(
    {
        "employee.employeebankdetails",
        "facedetection.facechallenge",
        "facedetection.faceregistrationrequest",
        "base.dynamicemailconfiguration",
        "base.horillamailtemplate",
        "base.horillatelemetrysettings",
        # the ownership token and the contact details of whoever registered this installation
        "base.installregistration",
        # the token a Bulk Resolve run is opened with
        "attendance.punchbulkrun",
        "biometric.biometricdevices",
        "horilla_backup.googledrivebackup",
        "horilla_ldap.ldapsettings",
        "horilla_meet.googlecredential",
        "horilla_meet.googlecloudcredential",
        "horilla_sso.googlessosettings",
        "horilla_sso.microsoftssosettings",
        "horilla_sso.ssologinsettings",
        "onboarding.onboardingportal",
        # optional apps: only checked when installed
        "outlook_auth.azureapi",
        "horilla_firma.firmasettings",
        "horilla_firma.firmasignaturerequest",
        "recruitment.linkedinaccount",
        "surveys.surveyanswer",
        "surveys.surveyinvitation",
        "surveys.surveyresponse",
        "whatsapp.whatsappcredientials",
    }
)

# Models that hold a secret-named field yet are ordinary data models: a path may
# enter them, because the field-name rule already blocks the secret itself.
# Every other model with a secret-named field must be in DENIED_MODELS; a test
# enforces that, so a new credential store cannot slip in unclassified.
SECRET_FIELD_ALLOWED = frozenset(
    {
        "horilla_auth.horillauser",
        "horilla_auth.legacyuser",
        "onboarding.onboardingcandidate",
        "recruitment.candidate",
        "axes.accesslog",
        # a setting, and a bypass window: neither is a credential
        "facedetection.facedetection",
        "facedetection.employeefacepolicy",
        "sessions.session",
        "token_blacklist.blacklistedtoken",
        "token_blacklist.outstandingtoken",
    }
)

# After a to-many hop a path may only end (tickets by assignee shows names). It
# may go on through the hop only into a model listed here: going on reaches other
# people's rows, and there are too many personal tables (employees, candidates,
# onboarding candidates, legacy users, ...) to list them all as forbidden.
TO_MANY_CONTINUE_ALLOWED = frozenset(
    {"recruitment.rejectedcandidate", "recruitment.skillzonecandidate"}
)

PROTECTED_APPS = frozenset({"payroll"})


class FieldPathError(SuspiciousOperation, ValueError):
    """A request-supplied field path is not allowed.

    A SuspiciousOperation, so a view that does not catch it answers 400 Bad
    Request (Django's response to tampered input) instead of crashing with 500.
    """


def _label(model):
    return model._meta.label_lower


def _may_read_pay(user, part):
    return user is not None and user.has_perm(PAY_PERMISSIONS[part])


def validate_field_path(model, path, *, max_depth=MAX_DEPTH, user=None):
    """Return ``path`` if it is acceptable for ``model``; raise FieldPathError.

    ``user`` is the person the values are shown to; without one, pay and bank
    fields are refused.

    Never raises anything else for bad input, so callers can catch one type.
    """
    if not isinstance(path, str) or not path or len(path) > MAX_LENGTH:
        raise FieldPathError("A field path must be a short, non-empty string.")
    parts = path.split("__")
    if len(parts) > max_depth:
        raise FieldPathError("A field path is too deep.")

    user_model = get_user_model()
    origin_app = model._meta.app_label
    visited = [model]
    current = model
    for index, part in enumerate(parts):
        if not part or part.startswith("_"):
            raise FieldPathError("A field path part is not allowed.")
        if SECRET_PART.search(part) or part in ANONYMOUS_PARTS:
            raise FieldPathError("A field path names a protected field.")
        if part in SENSITIVE_PARTS and not _may_read_pay(user, part):
            raise FieldPathError("A field path names a protected field.")
        if index > 0 and current is user_model:
            raise FieldPathError("A path may not read into the user model.")
        if index > 0 and current in visited[:-1]:
            raise FieldPathError("A path may not continue through a repeated model.")
        if part in ("pk", "id") and index == len(parts) - 1:
            return path
        try:
            field = current._meta.get_field(part)
        except FieldDoesNotExist as error:
            raise FieldPathError("A field path names no field.") from error
        if not field.is_relation:
            if index != len(parts) - 1:
                raise FieldPathError("A field path continues past a plain field.")
            return path
        related = field.related_model
        if related is None or isinstance(related, str):
            raise FieldPathError("A field path crosses an unresolved relation.")
        if (field.one_to_many or field.many_to_many) and index < len(parts) - 1:
            if (
                _label(related) not in TO_MANY_CONTINUE_ALLOWED
                or index < len(parts) - 2
            ):
                raise FieldPathError(
                    "A field path may not go on through a to-many relation."
                )
        if _label(related) in DENIED_MODELS:
            raise FieldPathError("A field path enters a protected model.")
        if (
            related._meta.app_label in PROTECTED_APPS
            and origin_app not in PROTECTED_APPS
        ):
            raise FieldPathError("A field path enters a protected app.")
        visited.append(related)
        current = related
    return path


def is_valid_field_path(model, path, **kwargs):
    try:
        validate_field_path(model, path, **kwargs)
    except FieldPathError:
        return False
    return True
