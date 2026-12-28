"""Who may put people into an offboarding and move them between its stages.

``any_manager_can_enter`` admits anybody who manages *any* offboarding, stage
or task, so on its own it let the manager of one task in one offboarding add
anybody to another offboarding and archive them, which ends their login. The
functions here narrow each action to the offboarding it touches:

* adding someone needs ``offboarding.add_offboardingemployee`` or being a
  manager of that offboarding;
* moving someone between stages needs ``offboarding.change_offboarding`` or
  managing that offboarding (or one of its stages), and stays inside it;
* moving someone into or out of an archived stage archives or restores the
  account, so it needs ``offboarding.change_offboarding``;
* nobody may add or archive an account with more privileges than their own
  (``horilla.privilege.can_modify_account``).
"""

from contextlib import contextmanager

from django.db import transaction
from django.db.models import Q

from employee.models import Employee
from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own
from horilla.privilege import can_modify_employee_account
from offboarding.models import (
    Offboarding,
    OffboardingEmployee,
    OffboardingStage,
    OffboardingTask,
)

ADD_PERM = "offboarding.add_offboardingemployee"
CHANGE_PERM = "offboarding.change_offboarding"


def _employee(user):
    return getattr(user, "employee_get", None)


def can_add_to_offboarding(user, offboarding):
    """May ``user`` add employees to ``offboarding``?"""
    if offboarding is None:
        return False
    if holds_permission_on(user, ADD_PERM, offboarding):
        return True
    employee = _employee(user)
    return employee is not None and offboarding.managers.filter(pk=employee.pk).exists()


def can_offboard_employee(user, employee):
    """May ``user`` put ``employee`` through offboarding at all? Never an account
    with more privileges than the caller's (a superuser, for a non-superuser)."""
    return employee is not None and can_modify_employee_account(user, employee)


def managed_offboarding_ids(user):
    """Ids of offboardings ``user`` manages directly or through a stage."""
    employee = _employee(user)
    if employee is None:
        return set()
    ids = set(
        Offboarding.objects.filter(managers=employee).values_list("id", flat=True)
    )
    ids.update(
        OffboardingStage.objects.filter(managers=employee).values_list(
            "offboarding_id", flat=True
        )
    )
    return ids


def manages_offboarding(user, offboarding, perm):
    """May ``user`` change the set-up of ``offboarding`` (its stages and their
    order)? The permission ``perm``, or being one of its managers."""
    if holds_permission_on(user, perm, offboarding):
        return True
    employee = _employee(user)
    return employee is not None and offboarding.managers.filter(pk=employee.pk).exists()


def _readable_offboarding_ids(user):
    """Ids of the offboardings ``user`` manages directly, through a stage or
    through a task."""
    ids = managed_offboarding_ids(user)
    ids.update(
        OffboardingTask.objects.filter(
            managers=_employee(user), stage_id__isnull=False
        ).values_list("stage_id__offboarding_id", flat=True)
    )
    return ids


def visible_offboardings(user, queryset=None):
    """The part of ``queryset`` (Offboarding) ``user`` may open: all of it with
    the view permission, otherwise the ones they manage (directly, through a
    stage or a task) and the one they are leaving through."""
    if queryset is None:
        queryset = Offboarding.objects.all()
    if holds_everywhere(user, "offboarding.view_offboarding"):
        return queryset
    employee = _employee(user)
    if employee is None:
        return queryset.none()
    ids = _readable_offboarding_ids(user)
    ids.update(
        OffboardingEmployee.objects.filter(employee_id=employee).values_list(
            "stage_id__offboarding_id", flat=True
        )
    )
    return rows_or_own(
        user, queryset, queryset.filter(pk__in=ids), "offboarding.view_offboarding"
    )


def can_view_offboarding(user, offboarding):
    """May ``user`` open the board of ``offboarding``?"""
    return visible_offboardings(
        user, Offboarding.objects.filter(pk=offboarding.pk)
    ).exists()


def scope_stage_move(user, employees, stage):
    """The part of ``employees`` (OffboardingEmployee queryset) that ``user``
    may move into ``stage``. Returns (queryset, refused_any)."""
    total = employees.count()
    # A stage move never crosses offboardings: the pipeline only offers the
    # stages of the employee's own offboarding.
    employees = employees.filter(stage_id__offboarding_id=stage.offboarding_id_id)
    if not holds_permission_on(user, CHANGE_PERM, stage):
        if stage.offboarding_id_id not in managed_offboarding_ids(user):
            employees = employees.none()
        elif stage.type == "archived":
            employees = employees.none()
        else:
            # Moving someone out of the archived stage restores their login.
            employees = employees.exclude(stage_id__type="archived")
    return employees, employees.count() != total


def is_archived_stage(stage):
    """Is this the kind of stage that ends the login of a leaver?"""
    return stage is not None and stage.type == "archived"


@contextmanager
def moving_to_stage(leavers, stage):
    """
    Save a move of ``leavers`` (OffboardingEmployee queryset) into ``stage``
    inside this block, whichever way it is saved.

    The archived stage ends the login of a leaver, and moving somebody out of it
    gives the login back. Employee.save() alone does not do that:
    authentication reads the user account, so sync_login_access() is called for
    each person. A move between two archived stages changes no login. The login
    is that of the person the record had before, and only of the moves that were
    really saved; if one person cannot be saved, nobody is moved.
    """
    archiving = is_archived_stage(stage)
    if archiving:
        # A leaver may have no stage at all.
        leavers = leavers.filter(
            Q(stage_id__isnull=True) | ~Q(stage_id__type="archived")
        )
    else:
        leavers = leavers.filter(stage_id__type="archived")
    with transaction.atomic():
        before = dict(leavers.values_list("pk", "employee_id"))
        yield
        moved = OffboardingEmployee.objects.filter(pk__in=before, stage_id=stage)
        employees = Employee.objects.entire().filter(
            pk__in=[before[pk] for pk in moved.values_list("pk", flat=True)]
        )
        if not archiving:
            employees = employees.filter(is_active=False)
        for employee in employees:
            if employee.is_active == archiving:
                employee.is_active = not archiving
                employee.save()
            employee.sync_login_access()


def may_cross_archived_stage(user, leaver, stage):
    """A single move of ``leaver`` to ``stage``: into, out of or between archived
    stages it needs the change permission and an account not above the caller's.
    Any other move, or no move, is not decided here."""
    current = leaver.stage_id
    if current == stage or not (is_archived_stage(current) or is_archived_stage(stage)):
        return True
    return holds_permission_on(
        user, CHANGE_PERM, leaver
    ) and can_modify_employee_account(user, leaver.employee_id, CHANGE_PERM)


def visible_offboarding_employees(user, queryset):
    """The part of ``queryset`` (OffboardingEmployee) ``user`` may see: all of it
    with the view permission, otherwise the caller's own record and the records
    of the offboardings they manage (directly, through a stage or a task)."""
    if holds_everywhere(user, "offboarding.view_offboarding"):
        return queryset
    employee = _employee(user)
    if employee is None:
        return queryset.none()
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            Q(stage_id__offboarding_id__in=_readable_offboarding_ids(user))
            | Q(employee_id=employee)
        ),
        "offboarding.view_offboarding",
    )


def can_view_offboarding_employee(user, offboarding_employee):
    """May ``user`` open the offboarding record of an employee? The view
    permission, the employee themselves, or a manager of that offboarding, of
    one of its stages or of one of its tasks."""
    if holds_permission_on(user, "offboarding.view_offboarding", offboarding_employee):
        return True
    employee = _employee(user)
    if employee is None:
        return False
    if offboarding_employee.employee_id_id == employee.pk:
        return True
    stage = offboarding_employee.stage_id
    if stage is None:
        return False
    offboarding_id = stage.offboarding_id_id
    return (
        Offboarding.objects.filter(pk=offboarding_id, managers=employee).exists()
        or OffboardingStage.objects.filter(
            offboarding_id=offboarding_id, managers=employee
        ).exists()
        or OffboardingTask.objects.filter(
            stage_id__offboarding_id=offboarding_id, managers=employee
        ).exists()
    )


def can_manage_offboarding_employee(user, offboarding_employee, perm):
    """May ``user`` work on the staff-side records (notes) of a leaver? The
    permission ``perm``, or being a manager of that leaver's offboarding, of one
    of its stages or of one of its tasks. The leaver is not included."""
    if offboarding_employee is None:
        return False
    if holds_permission_on(user, perm, offboarding_employee):
        return True
    employee = _employee(user)
    stage = offboarding_employee.stage_id
    if employee is None or stage is None:
        return False
    offboarding_id = stage.offboarding_id_id
    return (
        Offboarding.objects.filter(pk=offboarding_id, managers=employee).exists()
        or OffboardingStage.objects.filter(
            offboarding_id=offboarding_id, managers=employee
        ).exists()
        or OffboardingTask.objects.filter(
            stage_id__offboarding_id=offboarding_id, managers=employee
        ).exists()
    )


def manages_offboarding_task(user, task):
    """Is ``user`` a manager of the task, of its stage or of its offboarding?"""
    employee = _employee(user)
    if employee is None:
        return False
    stage = task.stage_id
    return task.managers.filter(pk=employee.pk).exists() or (
        stage is not None
        and (
            stage.managers.filter(pk=employee.pk).exists()
            or stage.offboarding_id.managers.filter(pk=employee.pk).exists()
        )
    )


def can_update_employee_task(user, employee_task):
    """May ``user`` change the status of one assigned task? The permission, the
    leaver the task is assigned to, or a manager of the task, its stage or its
    offboarding."""
    if holds_permission_on(user, "offboarding.change_employeetask", employee_task):
        return True
    employee = _employee(user)
    if employee is None:
        return False
    leaver = employee_task.employee_id
    if leaver is not None and leaver.employee_id_id == employee.pk:
        return True
    return manages_offboarding_task(user, employee_task.task_id)
