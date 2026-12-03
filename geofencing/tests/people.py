"""Employees with the five groups a punch rule can reach them by: department, job position, job role, shift, work type."""

from base.models import Department, EmployeeShift, JobPosition, JobRole, WorkType
from employee.models import Employee, EmployeeWorkInformation
from horilla.testkit import make_employee


class Org:
    """One set of groups to build employees from; two of each so a rule can tell them apart."""

    def __init__(self, tag=""):
        self.sales = Department.objects.create(department=f"Sales{tag}")
        self.ops = Department.objects.create(department=f"Operations{tag}")
        self.rep = JobPosition.objects.create(
            job_position=f"Rep{tag}", department_id=self.sales
        )
        self.lead = JobPosition.objects.create(
            job_position=f"Lead{tag}", department_id=self.ops
        )
        self.field = JobRole.objects.create(
            job_role=f"Field{tag}", job_position_id=self.rep
        )
        self.desk = JobRole.objects.create(
            job_role=f"Desk{tag}", job_position_id=self.lead
        )
        self.day = EmployeeShift.objects.create(employee_shift=f"Day{tag}")
        self.night = EmployeeShift.objects.create(employee_shift=f"Night{tag}")
        self.office = WorkType.objects.create(work_type=f"Office{tag}")
        self.remote = WorkType.objects.create(work_type=f"Remote{tag}")


def staff(
    company,
    email,
    first="Test",
    *,
    department=None,
    position=None,
    role=None,
    shift=None,
    work_type=None,
):
    """An employee of ``company`` placed in the given groups (any left out stay empty)."""
    employee = make_employee(
        company=company,
        email=email,
        first_name=first,
        department=department,
        shift=shift,
        work_type=work_type,
    )
    updates = {}
    if position is not None:
        updates["job_position_id"] = position
    if role is not None:
        updates["job_role_id"] = role
    if updates:
        EmployeeWorkInformation.objects.filter(employee_id=employee).update(**updates)
    return Employee.objects.select_related("employee_work_info").get(pk=employee.pk)
