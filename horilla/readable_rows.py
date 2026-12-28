"""
Which rows of a model a person may see by name, wherever a page shows the name of a
record: in a searchable select, in the tag of an active filter, in a breadcrumb.

These places take the id, or the text to search for, from the address, so the rule
belongs to the model and not to the page. A holder of the view permission of the model
(or of the change permission: the edit form shows the record) gets every row. Anybody
else gets every row of the ``SHARED_MODELS``, the rows that ``ROW_RULES`` returns, or,
for a model named in neither, no rows. Companies: the ones the caller works in.
"""

from django.db.models import Q

from horilla.company_scope import (
    holds_everywhere,
    joined_rows,
    own_companies,
    rows_with_permission,
)
from horilla.horilla_middlewares import _thread_locals

# How the company is organised and what its requests are about: names that are on the
# forms and pages of every employee.
SHARED_MODELS = frozenset(
    {
        "asset.assetcategory",
        "base.department",
        "base.employeeshift",
        "base.employeetype",
        "base.jobposition",
        "base.jobrole",
        "base.rotatingshift",
        "base.rotatingworktype",
        "base.tags",
        "base.worktype",
        "employee.employeetag",
        "helpdesk.faqcategory",
        "helpdesk.tickettype",
        "leave.leavetype",
        "pms.period",
    }
)


def _people(request, employee):
    """The caller and everybody who reports to the caller."""
    from base.methods import own_people_ids

    return own_people_ids(request)


def _own(request, employee, queryset):
    return queryset.filter(employee_id=employee)


def _own_and_reports(request, employee, queryset):
    return queryset.filter(employee_id__in=_people(request, employee))


def _employees(request, employee, queryset):
    """The people the caller may list in the directory, by name: colleagues while the
    "Default Employee View" setting leaves it open, else the caller's own people. A
    person who has left is named to their own manager only."""
    from employee.cbv.accessibility import directory_employees

    return directory_employees(request, queryset)


def _groups(request, employee, queryset):
    """The groups of the accounts are a filter of the employee list."""
    if request.user.has_perm("employee.view_employee"):
        return queryset
    return queryset.none()


def _assets(request, employee, queryset):
    return queryset.filter(
        assetassignment__assigned_to_employee_id__in=_people(request, employee)
    )


def _candidates(request, employee, queryset):
    """Candidates of the caller's recruitments, onboarding work and interviews."""
    from onboarding.access import visible_onboarding_candidates
    from recruitment.methods import visible_candidates

    user = request.user
    return queryset.filter(
        Q(pk__in=visible_candidates(user).values("pk"))
        | Q(pk__in=visible_onboarding_candidates(user).values("pk"))
        | Q(candidate_interview__employee_id=employee)
    )


def _recruitments(request, employee, queryset):
    return queryset.filter(
        Q(recruitment_managers=employee)
        | Q(stage_set__stage_managers=employee)
        | Q(onboarding_stage__employee_id=employee)
        | Q(onboarding_stage__onboarding_task__employee_id=employee)
    )


def _recruitment_stages(request, employee, queryset):
    return queryset.filter(
        Q(recruitment_id__recruitment_managers=employee)
        | Q(recruitment_id__stage_set__stage_managers=employee)
    )


def _for_recruiters(request, employee, queryset):
    """The lists a recruitment works with: for whoever manages one, or a stage."""
    if employee.recruitment_set.exists() or employee.stage_set.exists():
        return queryset
    return queryset.none()


def _onboarding_stages(request, employee, queryset):
    return queryset.filter(
        Q(employee_id=employee)
        | Q(onboarding_task__employee_id=employee)
        | Q(recruitment_id__recruitment_managers=employee)
    )


def _onboarding_tasks(request, employee, queryset):
    return queryset.filter(
        Q(employee_id=employee)
        | Q(stage_id__employee_id=employee)
        | Q(stage_id__recruitment_id__recruitment_managers=employee)
    )


def _offboardings(request, employee, queryset):
    return queryset.filter(
        Q(managers=employee)
        | Q(offboardingstage__managers=employee)
        | Q(offboardingstage__offboardingtask__managers=employee)
    )


def _offboarding_stages(request, employee, queryset):
    from offboarding.models import Offboarding

    readable = _offboardings(request, employee, Offboarding.objects.all())
    return queryset.filter(offboarding_id__in=readable.values("pk"))


def _document_requests(request, employee, queryset):
    from horilla_documents.access import visible_document_requests

    return visible_document_requests(request, queryset)


def _tickets(request, employee, queryset):
    """The same people as ``helpdesk.methods.can_view_ticket``."""
    from helpdesk.models import DepartmentManager

    managed = DepartmentManager.objects.filter(manager=employee, is_active=True)
    departments = [str(pk) for pk in managed.values_list("department_id", flat=True)]
    positions = [
        str(pk)
        for pk in managed.values_list("department__job_position", flat=True)
        if pk
    ]
    return queryset.filter(
        Q(employee_id__in=_people(request, employee))
        | Q(assigned_to=employee)
        | Q(assigning_type="department", raised_on__in=departments)
        | Q(assigning_type="job_position", raised_on__in=positions)
    )


def _projects(request, employee, queryset):
    from project.methods import visible_projects

    return visible_projects(request.user, queryset)


def _project_stages(request, employee, queryset):
    from project.methods import visible_projects

    return queryset.filter(project__in=visible_projects(request.user).values("pk"))


def _tasks(request, employee, queryset):
    from project.methods import visible_tasks

    return visible_tasks(request.user, queryset)


def _performance(request, employee, queryset):
    from pms.access import visible_queryset

    return visible_queryset(request.user, queryset.model, queryset)


def _key_results(request, employee, queryset):
    """Every key result for a manager, who sets objectives; else those in objectives
    the caller may read."""
    from pms.access import visible_queryset
    from pms.models import EmployeeObjective

    if _manages_people(employee):
        return queryset
    objectives = visible_queryset(request.user, EmployeeObjective).values("pk")
    return queryset.filter(employee_key_result__employee_objective_id__in=objectives)


def _question_templates(request, employee, queryset):
    from pms.access import visible_queryset
    from pms.models import Meetings

    if _manages_people(employee):
        return queryset
    meetings = visible_queryset(request.user, Meetings).values("question_template")
    return queryset.filter(pk__in=meetings)


def _for_managers(request, employee, queryset):
    return queryset if _manages_people(employee) else queryset.none()


def _manages_people(employee):
    return employee.reporting_manager.exists()


# model label -> rule(request, employee, queryset), asked when the permissions of the
# model are missing
ROW_RULES = {
    "asset.asset": _assets,
    "attendance.attendance": _own_and_reports,
    "attendance.attendanceactivity": _own_and_reports,
    "attendance.attendancelatecomeearlyout": _own_and_reports,
    "attendance.attendanceovertime": _own_and_reports,
    "attendance.batchattendance": _for_managers,
    "auth.group": _groups,
    "base.shiftrequest": _own_and_reports,
    "base.worktyperequest": _own_and_reports,
    "employee.actiontype": _for_managers,
    "employee.employee": _employees,
    "helpdesk.ticket": _tickets,
    "leave.availableleave": _own_and_reports,
    "leave.compensatoryleaverequest": _own_and_reports,
    "leave.leaveallocationrequest": _own_and_reports,
    "leave.leaverequest": _own_and_reports,
    "horilla_documents.documentrequest": _document_requests,
    "offboarding.offboarding": _offboardings,
    "offboarding.offboardingstage": _offboarding_stages,
    "onboarding.onboardingstage": _onboarding_stages,
    "onboarding.onboardingtask": _onboarding_tasks,
    "payroll.contract": _own,
    "payroll.payslip": _own,
    "pms.employeekeyresult": _performance,
    "pms.employeeobjective": _performance,
    "pms.feedback": _performance,
    "pms.keyresult": _key_results,
    "pms.meetings": _performance,
    "pms.objective": _performance,
    "pms.questiontemplate": _question_templates,
    "project.project": _projects,
    "project.projectstage": _project_stages,
    "project.task": _tasks,
    "recruitment.candidate": _candidates,
    "recruitment.recruitment": _recruitments,
    "recruitment.recruitmentsurvey": _for_recruiters,
    "recruitment.rejectreason": _for_recruiters,
    "recruitment.skill": _for_recruiters,
    "recruitment.skillzone": _for_recruiters,
    "recruitment.stage": _recruitment_stages,
    "recruitment.surveytemplate": _for_recruiters,
}


def has_row_rule(model):
    """Is there a rule for the rows of ``model``, for whoever has no permission?"""
    return model._meta.label_lower in ROW_RULES


def readable_rows(request, queryset, permission=None):
    """
    The part of ``queryset`` whose names the caller may see (see the module).

    With ``permission`` that permission decides instead of the rule of the model.
    """
    meta = queryset.model._meta
    user = request.user
    if permission:
        return rows_with_permission(user, queryset, permission)
    if meta.label_lower == "base.company":
        return own_companies(user, queryset)
    own_perms = [
        f"{meta.app_label}.{action}_{meta.model_name}" for action in ("view", "change")
    ]
    if meta.label_lower in SHARED_MODELS or holds_everywhere(user, *own_perms):
        return queryset
    held = rows_with_permission(user, queryset, *own_perms)
    rule = ROW_RULES.get(meta.label_lower)
    employee = getattr(user, "employee_get", None)
    if rule is None or employee is None:
        return held
    rows = rule(request, employee, queryset.model._default_manager.all())
    if not any(user.has_perm(perm) for perm in own_perms):
        return queryset.filter(pk__in=rows.values("pk"))
    return joined_rows(queryset, rows, held)


def readable_in_this_request(queryset):
    """``readable_rows`` for the request being answered; code that runs outside a
    request (a scheduled job) or before sign-in keeps the whole ``queryset``."""
    request = getattr(_thread_locals, "request", None)
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return queryset
    return readable_rows(request, queryset)
