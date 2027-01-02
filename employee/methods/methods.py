"""
employee/methods.py
"""

import logging
import re
import threading
from datetime import date, datetime
from itertools import chain, groupby

import pandas as pd
from django.apps import apps
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.db import connection, models, transaction
from django.utils.translation import gettext as _

from base.backends import ConfiguredEmailBackend
from base.context_processors import get_initial_prefix
from base.forms import PassWordResetForm
from base.models import (
    Company,
    Department,
    EmployeeShift,
    EmployeeType,
    JobPosition,
    JobRole,
    WorkType,
)
from employee.models import Employee, EmployeeWorkInformation
from horilla.import_permissions import require_import
from horilla_auth.methods import generate_random_password
from horilla_auth.models import HorillaUser

logger = logging.getLogger(__name__)

is_postgres = connection.vendor == "postgresql"

error_data_template = {
    field: []
    for field in [
        "Badge ID",
        "First Name",
        "Last Name",
        "Phone",
        "Email",
        "Gender",
        "Department",
        "Job Position",
        "Job Role",
        "Work Type",
        "Shift",
        "Employee Type",
        "Reporting Manager",
        "Company",
        "Location",
        "Date Joining",
        "Contract End Date",
        "Basic Salary",
        "Salary Hour",
        "CTC",
        "Email Error",
        "First Name Error",
        "Name and Email Error",
        "Phone Error",
        "Gender Error",
        "Joining Date Error",
        "Contract Date Error",
        "Badge ID Error",
        "Basic Salary Error",
        "Salary Hour Error",
        "CTC Error",
        "User ID Error",
        "Company Error",
    ]
}


def chunked(iterable, size):
    for i in range(0, len(iterable), size):
        yield iterable[i : i + size]


def normalize_phone(phone):
    phone = str(phone).strip()
    if phone.startswith("+"):
        return "+" + re.sub(r"\D", "", phone[1:])
    return re.sub(r"\D", "", phone)


def import_valid_date(date_value, field_label, errors_dict, error_key):
    if date_value is None or pd.isna(date_value) or str(date_value).strip() == "":
        return None

    if isinstance(date_value, (pd.Timestamp, datetime)):
        return date_value.date()

    date_str = str(date_value).strip()
    date_formats = ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y"]

    for fmt in date_formats:
        try:
            return datetime.strptime(date_str, fmt).date()
        except ValueError:
            continue

    errors_dict[error_key] = (
        f"{field_label} is not a valid date. Expected formats: YYYY-MM-DD, DD/MM/YYYY"
    )
    return None


def clean_badge_id(value):
    """
    Cleans and converts a badge ID value from Excel import.

    - If the value is a whole number (e.g., 5480.0), returns it as an integer string ("5480").
    - If the value is a decimal (e.g., 567.67), returns it as a float string ("567.67").
    - If the value is a non-numeric string (e.g., "A101"), returns the stripped string.
    - If the value is NaN or None, returns an empty string.
    """
    if pd.isna(value):
        return ""

    try:
        float_val = float(value)
        if float_val.is_integer():
            return str(int(float_val))
        else:
            return str(float_val)
    except (ValueError, TypeError):
        return str(value).strip()


def convert_nan(field, data):
    import math

    """
    Returns None if value is NaN or empty, otherwise returns the value.
    """
    value = data.get(field)

    if value is None:
        return None

    if isinstance(value, float) and math.isnan(value):
        return None

    return value


def get_ordered_badge_ids(employees=None):
    """
    The first and last badge id of each prefix, of ``employees`` or of everybody: a
    badge id is given once in the installation.
    """
    initial_prefix = get_initial_prefix(None)["get_initial_prefix"]
    prefix_length = max(len(initial_prefix), 3)

    def dynamic_prefix(item):
        return item[:prefix_length]

    if employees is None:
        employees = Employee.objects.entire()
    data = (
        employees.exclude(badge_id=None)
        .order_by("badge_id")
        .values_list("badge_id", flat=True)
    )
    if not data.first():
        data = [
            f"{initial_prefix}0001",
        ]
    # Separate pure number strings and convert them to integers
    pure_numbers = [int(item) for item in data if item.isdigit()]

    # Remove pure number strings from the original data
    data = [item for item in data if not item.isdigit()]

    # Sort the remaining data by dynamic prefixes
    sorted_data = sorted(data, key=dynamic_prefix)

    # Group the sorted data by dynamic prefixes
    grouped_data = [
        list(group) for _, group in groupby(sorted_data, key=dynamic_prefix)
    ]

    # Sort each subgroup numerically by the digits in the badge id, so e.g.
    # "PEP100" correctly sorts after "PEP99" instead of before it as a string
    for index, group in enumerate(grouped_data):
        numeric_items = [item for item in group if any(char.isdigit() for char in item)]
        non_numeric_items = [item for item in group if item not in numeric_items]
        numeric_items.sort(key=lambda x: int("".join(filter(str.isdigit, x))))
        grouped_data[index] = non_numeric_items + numeric_items

    # Create a list containing the first and last items from each group
    result = [[group[0], group[-1]] for group in grouped_data]

    # Add the list of pure numbers at the beginning
    if pure_numbers:
        result.insert(0, [pure_numbers[0], pure_numbers[-1]])
    return result


def check_relationship_with_employee_model(model):
    """
    Checks the relationship of a given model with the Employee model.

    This function iterates through all the fields of the specified model
    and identifies fields that are either `ForeignKey` or `ManyToManyField`
    and are related to the `Employee` model. For each such field, it adds
    the field name and the type of relationship to a list.
    """
    related_fields = []
    for field in model._meta.get_fields():
        # Check if the field is a ForeignKey or ManyToManyField and related to Employee
        if isinstance(field, models.ForeignKey) and field.related_model == Employee:
            related_fields.append((field.name, "ForeignKey"))
        elif (
            isinstance(field, models.ManyToManyField)
            and field.related_model == Employee
        ):
            related_fields.append((field.name, "ManyToManyField"))
    return related_fields


def valid_import_file_headers(data_frame):
    if data_frame.empty:
        message = _("The uploaded file is empty, Not contain records.")
        return False, message

    required_keys = [
        "Badge ID",
        "First Name",
        "Last Name",
        "Phone",
        "Email",
        "Gender",
        "Department",
        "Job Position",
        "Job Role",
        "Work Type",
        "Shift",
        "Employee Type",
        "Reporting Manager",
        "Company",
        "Location",
        "Date Joining",
        "Contract End Date",
        "Basic Salary",
        "Salary Hour",
    ]

    missing_keys = [key for key in required_keys if key not in data_frame.columns]
    if missing_keys:
        message = _(
            "These required headers are missing in the uploaded file: "
        ) + ", ".join(missing_keys)
        return False, message
    return True, ""


def process_employee_records(
    data_frame, selected_company=None, auto_create_companies=False, progress=None
):
    """
    Validate import rows.

    - `selected_company` (a Company instance): only rows for that company are
      accepted; a blank Company is rejected with a Company Error.
    - None ("All Company"/no selection): rows may name any existing company,
      or leave it blank (company_id=None).
    - `auto_create_companies`: a company that does not exist yet is not an
      error; the caller creates it.
    - `progress(done, total)`: called every few rows, for a progress bar.
    """

    email_regex = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$")
    phone_regex = re.compile(r"^\+?\d{10,15}$")
    allowed_genders = frozenset(choice[0] for choice in Employee.choice_gender)
    # Preload entire badge IDs for duplicate validation during import
    existing_badge_ids = frozenset(
        Employee.objects.entire().values_list("badge_id", flat=True)
    )
    existing_usernames = frozenset(
        HorillaUser.objects.values_list("username", flat=True)
    )
    login_addresses = frozenset(
        address.lower()
        for address in HorillaUser.objects.values_list("email", flat=True)
        if address
    )
    existing_name_emails = frozenset(
        (fname, lname, email)
        for fname, lname, email in Employee.objects.values_list(
            "employee_first_name", "employee_last_name", "email"
        )
    )
    existing_companies = frozenset(Company.objects.values_list("company", flat=True))
    success_list, error_list = [], []
    employee_dicts = data_frame.to_dict("records")

    created_count = 0
    seen_badge_ids = set(existing_badge_ids)
    seen_usernames = set(existing_usernames)
    seen_name_emails = set(existing_name_emails)

    today = date.today()

    for position, emp in enumerate(employee_dicts, start=1):
        if progress and (position % 10 == 0 or position == len(employee_dicts)):
            progress(position, len(employee_dicts))
        errors = {}
        save = True
        gender = emp.get("Gender")

        raw_email = emp.get("Email")
        email = "" if pd.isnull(raw_email) else str(raw_email).strip().lower()
        raw_phone = emp.get("Phone", "")
        phone = normalize_phone(raw_phone)
        badge_id = clean_badge_id(emp.get("Badge ID"))
        first_name = emp.get("First Name")
        last_name = emp.get("Last Name")
        address = emp.get("Address")
        gender = str(gender).strip().lower() if gender else None
        company = emp.get("Company")
        if isinstance(company, str):
            company = company.strip() or None
        basic_salary = emp.get("Basic Salary")
        salary_hour = emp.get("Salary Hour")
        monthly_ctc = emp.get("CTC")

        # Date validation
        joining_date = import_valid_date(
            emp.get("Date Joining"), "Joining Date", errors, "Joining Date Error"
        )
        if joining_date:
            if joining_date > today:
                errors["Joining Date Error"] = "Joining date cannot be in the future."
                save = False

        contract_end_date = import_valid_date(
            emp.get("Contract End Date"),
            "Contract End Date",
            errors,
            "Contract Date Error",
        )
        if contract_end_date and joining_date and contract_end_date < joining_date:
            errors["Contract Date Error"] = (
                "Contract end date cannot be before joining date."
            )
            save = False

        # Email validation (optional; checked only when given)
        if email and not email_regex.match(email):
            errors["Email Error"] = "Invalid email address."
            save = False

        # Name validation
        if not first_name:
            errors["First Name Error"] = "First name cannot be empty."
            save = False

        # Phone validation (optional; checked only when given)
        if phone and not phone_regex.match(phone):
            errors["Phone Error"] = "Invalid phone number format."
            save = False

        # Badge ID validation
        if not badge_id:
            errors["Badge ID Error"] = "Badge ID cannot be empty."
            save = False

        elif badge_id in seen_badge_ids:
            errors["Badge ID Error"] = "An employee with this Badge ID already exists."
            save = False

        else:
            # Ensure consistent type (convert to string if needed)
            badge_id = str(badge_id).strip()
            emp["Badge ID"] = badge_id
            seen_badge_ids.add(badge_id)

        # Username/email uniqueness; without an email the given username, else
        # the badge ID, signs in
        given = str(emp.get("Username") or "").strip()
        if "Username" in emp:
            # A sheet may hold it as a number
            emp["Username"] = given or None
        username = email or given or badge_id
        if given and given != email and given.lower() in login_addresses:
            # Its owner would no longer be found when resetting by address
            errors["User ID Error"] = (
                "This username is the login address of another account."
            )
            save = False
        elif email and given and given != email and given in seen_usernames:
            errors["User ID Error"] = "User with this username already exists."
            save = False
        elif username in seen_usernames:
            errors["User ID Error"] = (
                "User with this email already exists."
                if email
                else "User with this username already exists."
            )
            save = False
        else:
            seen_usernames.update({username, given} - {""})

        # Name+email uniqueness
        name_email_tuple = (first_name, last_name, email)
        if email and name_email_tuple in seen_name_emails:
            errors["Name and Email Error"] = (
                "This employee already exists in the system."
            )
            save = False
        else:
            seen_name_emails.add(name_email_tuple)

        # Gender validation
        if gender and gender not in allowed_genders:
            errors["Gender Error"] = (
                f"Invalid gender. Allowed values: {', '.join(allowed_genders)}."
            )
            save = False

        # Company validation
        if selected_company and not company:
            errors["Company Error"] = (
                f"Company is required and must match the selected company "
                f"'{selected_company.company}'."
            )
            save = False
        elif selected_company and company != selected_company.company:
            errors["Company Error"] = (
                f"Company '{company}' does not match the selected company."
            )
            save = False
        if company and company not in existing_companies and not auto_create_companies:
            errors["Company Error"] = f"Company '{company}' does not exist."
            save = False

        # Salary validation
        if basic_salary not in [None, ""]:
            try:
                basic_salary_val = float(basic_salary)
                if basic_salary_val <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                errors["Basic Salary Error"] = "Basic salary must be a positive number."
                save = False

        if salary_hour not in [None, ""]:
            try:
                salary_hour_val = float(salary_hour)
                if salary_hour_val < 0:
                    raise ValueError
            except (ValueError, TypeError):
                errors["Salary Hour Error"] = (
                    "Salary hour must be a non-negative number."
                )
                save = False

        if monthly_ctc not in [None, ""] and not pd.isnull(monthly_ctc):
            try:
                if float(monthly_ctc) <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                errors["CTC Error"] = "CTC must be a positive number."
                save = False

        # Final processing
        if save:
            if not email:
                emp["Email"] = None
                emp["Username"] = username
            emp["Phone"] = phone
            emp["Date Joining"] = joining_date
            emp["Contract End Date"] = contract_end_date
            success_list.append(emp)
            created_count += 1
        else:
            emp.update(errors)
            error_list.append(emp)

    return success_list, error_list, created_count


def bulk_create_user_import(success_lists):
    """
    Creates new HorillaUser instances in bulk from a list of dictionaries containing user data.

    Returns:
        list: A list of created HorillaUser instances. If no new users are created, returns an empty list.

    Raises ValidationError when a username is in use: a new employee never gets the
    account of somebody else.
    """
    # A row may carry its own "Username" and "Password"; without them the email
    # is the username and the password is set afterwards.
    emails = [row.get("Username") or row["Email"] for row in success_lists]
    existing_usernames = (
        set(
            HorillaUser.objects.filter(username__in=emails).values_list(
                "username", flat=True
            )
        )
        if is_postgres
        else set(
            chain.from_iterable(
                HorillaUser.objects.filter(username__in=chunk).values_list(
                    "username", flat=True
                )
                for chunk in chunked(emails, 999)
            )
        )
    )

    if existing_usernames:
        raise ValidationError(
            _("These usernames are already in use: %(names)s")
            % {"names": ", ".join(sorted(existing_usernames))}
        )

    users_to_create = [
        HorillaUser(
            username=row.get("Username") or row["Email"],
            email=row.get("Email") or "",
            password=(
                (row.get("__hash") or make_password(row["Password"]))
                if row.get("Password")
                else str(row["Phone"]).strip()
            ),
            is_superuser=False,
            is_new_employee=True,
        )
        for row in success_lists
    ]

    created_users = []
    if users_to_create:
        with transaction.atomic():
            created_users = HorillaUser.objects.bulk_create(
                users_to_create, batch_size=None if is_postgres else 999
            )
    return created_users


def bulk_create_employee_import(success_lists):
    """
    Creates Employee instances in bulk based on imported data.
    Uses adaptive chunking for compatibility with SQLite, avoids chunking in PostgreSQL.
    """
    emails = [row.get("Username") or row["Email"] for row in success_lists]
    is_postgres = connection.vendor == "postgresql"

    existing_users = {
        user.username: user
        for user in (
            HorillaUser.objects.filter(username__in=emails).only("id", "username")
            if is_postgres
            else chain.from_iterable(
                HorillaUser.objects.filter(username__in=chunk).only("id", "username")
                for chunk in chunked(emails, 999)
            )
        )
    }

    employees_to_create = [
        Employee(
            employee_user_id=existing_users[row.get("Username") or row["Email"]],
            badge_id=row.get("Badge ID"),
            employee_first_name=row.get("First Name"),
            employee_last_name=row.get("Last Name"),
            address=row.get("Address"),
            email=row.get("Email"),
            phone=row.get("Phone"),
            gender=row.get("Gender").lower() if row.get("Gender") else None,
        )
        for row in success_lists
        if (row.get("Username") or row["Email"]) in existing_users
    ]

    created_employees = []
    if employees_to_create:
        with transaction.atomic():
            created_employees = Employee.objects.bulk_create(
                employees_to_create, batch_size=None if is_postgres else 999
            )

    return created_employees


def set_initial_password(employees):
    """
    Give each of the employees a random password. Run it in a thread of its own:
    it closes the database connection when it is done, because nothing else does
    that for a thread.
    """

    logger.info("started to set initial password")
    try:
        for employee in employees:
            try:
                employee.employee_user_id.set_password(generate_random_password())
                employee.employee_user_id.save()
            except Exception as e:
                logger.error(f"falied to set initial password for {employee}")
        logger.info("initial password configured")
    finally:
        connection.close()


def send_employee_invitation(employee, host, is_secure):
    """
    Sends one employee a "set your password" invitation email (the same
    token/reset-confirm flow used by "forgot password", with invitation-
    framed copy). Shared by the individual/bulk "Send Invitation" actions
    and by the auto-invite-on-create hooks in views.py.

    Returns True if the email was sent, False if it was skipped (no linked
    account, no login address, invalid form data, or no mail server
    configured) -- never
    raises, so a failed/skipped invitation never breaks the caller's own
    success path (e.g. employee creation).
    """
    user = employee.employee_user_id
    if not user or not user.email:
        return False
    email_backend = ConfiguredEmailBackend()
    if not email_backend.configuration:
        return False
    form = PassWordResetForm(data={"email": user.username})
    if not form.is_valid():
        return False
    try:
        user.is_new_employee = True
        user.save(update_fields=["is_new_employee"])
        form.save(
            domain_override=host,
            use_https=is_secure,
            from_email=email_backend.dynamic_from_email_with_display_name,
            email_template_name="employee/mail_templates/invitation_email.txt",
            subject_template_name="employee/mail_templates/invitation_subject.txt",
            html_email_template_name="employee/mail_templates/invitation_email.html",
        )
        return bool(form.sent_to_email)
    except Exception:
        logger.error("Failed to send invitation email to %s", employee, exc_info=True)
        return False


def optimize_reporting_manager_lookup():
    """
    Optimizes the lookup of reporting managers from a list of work information.

    This function identifies unique reporting manager names from the provided
    list of work information, queries all matching `Employee` objects in a
    single database query, and creates a dictionary for quick lookups based
    on the full name of the reporting managers.
    """
    employees = Employee.objects.entire()

    employee_dict = {
        f"{employee.employee_first_name} {employee.employee_last_name}": employee
        for employee in employees
    }
    return employee_dict


class ImportedNames:
    """The departments, positions, roles and so on that an employee import names.

    The check before an import, the creation of what is missing and the link on the
    person all ask this class, so a name the check calls known is never created. It
    finds what the person importing can see: a name that only another company has is
    a new one here. ``shared`` are records the import is about to share with the
    selected company.
    """

    # kind -> (column in the sheet, model, the model's name column)
    NAMES = {
        "departments": ("Department", Department, "department"),
        "work_types": ("Work Type", WorkType, "work_type"),
        "shifts": ("Shift", EmployeeShift, "employee_shift"),
        "employee_types": ("Employee Type", EmployeeType, "employee_type"),
    }
    # The same for what belongs to a department or position, with its parent field.
    BELOW = {
        "job_positions": ("Job Position", JobPosition, "job_position", "department_id"),
        "job_roles": ("Job Role", JobRole, "job_role", "job_position_id"),
    }

    def __init__(self, shared=()):
        # {kind: {name: {pk: names of its companies}}}
        self.names = {}
        for kind, (_label, model, column) in self.NAMES.items():
            table = self.names[kind] = {}
            for pk, name, company in model.objects.values_list(
                "pk", column, "company_id__company"
            ):
                table.setdefault(name, {}).setdefault(pk, set()).add(company)
            for record in shared:
                if isinstance(record, model):
                    table.setdefault(getattr(record, column), {})[record.pk] = set()
        # {kind: {(parent pk, name): pk}}
        self.below = {}
        for kind, (_label, model, column, parent) in self.BELOW.items():
            table = self.below[kind] = {
                (above, name): pk
                for pk, above, name in model.objects.values_list("pk", parent, column)
            }
            for record in shared:
                if isinstance(record, model):
                    key = (getattr(record, f"{parent}_id"), getattr(record, column))
                    table.setdefault(key, record.pk)

    def find(self, row):
        """{kind: pk} for each name in ``row``; the pk is None for a new record.

        A name that several companies have is the one of the row's own company, then
        the one that belongs to every company.
        """
        found = {}
        for kind, (label, _model, _column) in self.NAMES.items():
            if row.get(label):
                records = self.names[kind].get(row[label], {})
                company = row.get("Company")
                own = [pk for pk, owners in records.items() if company in owners]
                everyones = [pk for pk, owners in records.items() if None in owners]
                found[kind] = next(
                    (pks[-1] for pks in (own, everyones, list(records)) if pks), None
                )
        above = found.get("departments")
        named = bool(row.get("Department"))
        for kind, (label, *_rest) in self.BELOW.items():
            named = named and bool(row.get(label))
            if not named:
                break
            above = found[kind] = (
                self.below[kind].get((above, row[label])) if above else None
            )
        return found

    def new(self, row):
        """{kind: name} of the records that importing ``row`` would create."""
        labels = {k: v[0] for k, v in (*self.NAMES.items(), *self.BELOW.items())}
        return {k: row[labels[k]] for k, pk in self.find(row).items() if pk is None}


def _create_imported(model, records, user):
    """Create the records an import found missing, for a user who may add them."""
    if not records:
        return
    require_import(user, model)
    with transaction.atomic():
        model.objects.bulk_create(records, batch_size=None if is_postgres else 999)


def _create_imported_names(success_lists, user, model, kind, column):
    names = ImportedNames()
    missing = {names.new(row).get(kind) for row in success_lists} - {None}
    _create_imported(model, [model(**{column: name}) for name in missing], user)


def bulk_create_department_import(success_lists, user):
    """
    Bulk creation of department instances based on the excel import of employees
    """
    _create_imported_names(success_lists, user, Department, "departments", "department")


def bulk_create_job_position_import(success_lists, user):
    """
    Bulk creation of job position instances, each under the department its row names.
    """
    names = ImportedNames()
    missing = {
        (found["departments"], row["Job Position"])
        for row in success_lists
        if (found := names.find(row)).get("departments")
        and found.get("job_positions", 0) is None
    }
    _create_imported(
        JobPosition,
        [
            JobPosition(job_position=name, department_id_id=department)
            for department, name in missing
        ],
        user,
    )


def bulk_create_job_role_import(success_lists, user):
    """
    Bulk creation of job role instances, each under the position its row names.
    """
    names = ImportedNames()
    missing = {
        (found["job_positions"], row["Job Role"])
        for row in success_lists
        if (found := names.find(row)).get("job_positions")
        and found.get("job_roles", 0) is None
    }
    _create_imported(
        JobRole,
        [
            JobRole(job_role=name, job_position_id_id=position)
            for position, name in missing
        ],
        user,
    )


def bulk_create_work_types(success_lists, user):
    """
    Bulk creation of work type instances based on the excel import of employees
    """
    _create_imported_names(success_lists, user, WorkType, "work_types", "work_type")


def bulk_create_shifts(success_lists, user):
    """
    Bulk creation of shift instances based on the excel import of employees
    """
    _create_imported_names(
        success_lists, user, EmployeeShift, "shifts", "employee_shift"
    )


def bulk_create_employee_types(success_lists, user):
    """
    Bulk creation of EmployeeType instances based on imported employee data.
    """
    _create_imported_names(
        success_lists, user, EmployeeType, "employee_types", "employee_type"
    )


def _import_number(value):
    """A pay figure from the sheet, or None when the cell is empty."""
    if value in (None, "") or pd.isnull(value):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def import_contract_salaries(success_lists, employees_by_badge, work_infos):
    """
    Put the imported pay on each employee's contract.

    Pay lives on the contract, not on the employee: the sheet's CTC, Basic
    Salary and Salary Hour columns go to the employee's active contract, or the
    latest one when none is active, and only the cells that were filled in are
    written, so an empty cell never wipes a figure already there. An employee
    with no contract at all gets one, so there is somewhere to keep the pay.
    """
    from payroll.models.models import Contract

    work_info_by_employee = {
        w.employee_id_id: w for w in work_infos if w.employee_id_id
    }
    to_update, to_create = [], []

    for row in success_lists:
        employee = employees_by_badge.get(row.get("Badge ID"))
        if employee is None:
            continue
        basic = _import_number(row.get("Basic Salary"))
        hourly = _import_number(row.get("Salary Hour"))
        ctc = _import_number(row.get("CTC"))

        contracts = Contract.objects.entire().filter(employee_id=employee)
        contract = (
            contracts.filter(contract_status="active")
            .order_by("-contract_start_date", "-id")
            .first()
            or contracts.order_by("-contract_start_date", "-id").first()
        )
        if contract is not None:
            changed = False
            if basic:
                contract.wage, changed = basic, True
            if hourly:
                contract.hourly_wage, changed = hourly, True
            if ctc:
                contract.monthly_ctc, changed = ctc, True
            if changed:
                to_update.append(contract)
            continue

        work_info = work_info_by_employee.get(employee.pk)
        if work_info is None:
            continue
        to_create.append(
            Contract(
                contract_name=f"{employee}'s Contract",
                employee_id=employee,
                contract_start_date=(
                    work_info.date_joining
                    if work_info.date_joining
                    else datetime.today()
                ),
                department=work_info.department_id,
                job_position=work_info.job_position_id,
                job_role=work_info.job_role_id,
                shift=work_info.shift_id,
                work_type=work_info.work_type_id,
                wage_type="hourly" if hourly and not basic else "monthly",
                wage=basic or 0,
                hourly_wage=hourly,
                monthly_ctc=ctc,
            )
        )

    if to_update:
        Contract.objects.bulk_update(
            to_update,
            ["wage", "hourly_wage", "monthly_ctc"],
            batch_size=None if is_postgres else 999,
        )
    if to_create:
        Contract.objects.bulk_create(to_create, batch_size=None if is_postgres else 999)


def bulk_create_work_info_import(success_lists):
    """
    Bulk creation of employee work info instances based on the excel import of employees
    """
    new_work_info_list = []
    update_work_info_list = []

    badge_ids = [row["Badge ID"] for row in success_lists]
    companies = set(row.get("Company") for row in success_lists)

    chunk_size = None if is_postgres else 999
    employee_qs = (
        chain.from_iterable(
            Employee.objects.entire().filter(badge_id__in=chunk).only("badge_id")
            for chunk in chunked(badge_ids, chunk_size)
        )
        if chunk_size
        else Employee.objects.entire().filter(badge_id__in=badge_ids).only("badge_id")
    )

    existing_employees = {emp.badge_id: emp for emp in employee_qs}

    existing_employee_work_infos = {
        emp.employee_id: emp
        for emp in (
            EmployeeWorkInformation.objects.filter(
                employee_id__in=existing_employees.values()
            ).only("employee_id")
            if is_postgres
            else chain.from_iterable(
                EmployeeWorkInformation.objects.filter(employee_id__in=chunk).only(
                    "employee_id"
                )
                for chunk in chunked(list(existing_employees.values()), 900)
            )
        )
    }

    names = ImportedNames()
    existing_companies = {
        comp.company: comp
        for comp in Company.objects.filter(company__in=companies).only("company")
    }
    reporting_manager_dict = optimize_reporting_manager_lookup()

    for work_info in success_lists:
        badge_id = work_info["Badge ID"]
        employee_obj = existing_employees.get(badge_id)
        if not employee_obj:
            continue

        email = work_info.get("Email")
        employee_work_info = existing_employee_work_infos.get(employee_obj)
        found = names.find(work_info)
        reporting_manager = work_info.get("Reporting Manager")
        reporting_manager_obj = None
        if isinstance(reporting_manager, str) and " " in reporting_manager:
            if reporting_manager in reporting_manager_dict:
                reporting_manager_obj = reporting_manager_dict[reporting_manager]

        company_obj = existing_companies.get(work_info.get("Company"))
        location = work_info.get("Location")

        # Parsing dates and salary
        date_joining = (
            work_info["Date Joining"]
            if not pd.isnull(work_info["Date Joining"])
            else datetime.today()
        )

        contract_end_date = (
            work_info["Contract End Date"]
            if not pd.isnull(work_info["Contract End Date"])
            else None
        )
        if employee_work_info is None:
            # Create a new instance
            employee_work_info = EmployeeWorkInformation(
                employee_id=employee_obj,
                email=email,
                department_id_id=found.get("departments"),
                job_position_id_id=found.get("job_positions"),
                job_role_id_id=found.get("job_roles"),
                work_type_id_id=found.get("work_types"),
                employee_type_id_id=found.get("employee_types"),
                shift_id_id=found.get("shifts"),
                reporting_manager_id=reporting_manager_obj,
                company_id=company_obj,
                location=location,
                date_joining=(
                    date_joining if not pd.isnull(date_joining) else datetime.today()
                ),
                contract_end_date=(
                    contract_end_date if not pd.isnull(contract_end_date) else None
                ),
            )
            new_work_info_list.append(employee_work_info)
        else:
            # Update the existing instance
            employee_work_info.email = email
            employee_work_info.department_id_id = found.get("departments")
            employee_work_info.job_position_id_id = found.get("job_positions")
            employee_work_info.job_role_id_id = found.get("job_roles")
            employee_work_info.work_type_id_id = found.get("work_types")
            employee_work_info.employee_type_id_id = found.get("employee_types")
            employee_work_info.shift_id_id = found.get("shifts")
            employee_work_info.reporting_manager_id = reporting_manager_obj
            employee_work_info.company_id = company_obj
            employee_work_info.location = location
            employee_work_info.date_joining = (
                date_joining if not pd.isnull(date_joining) else datetime.today()
            )
            employee_work_info.contract_end_date = (
                contract_end_date if not pd.isnull(contract_end_date) else None
            )
            update_work_info_list.append(employee_work_info)
    if new_work_info_list:
        EmployeeWorkInformation.objects.bulk_create(
            new_work_info_list, batch_size=None if is_postgres else 999
        )
    if update_work_info_list:
        EmployeeWorkInformation.objects.bulk_update(
            update_work_info_list,
            [
                "email",
                "department_id",
                "job_position_id",
                "job_role_id",
                "work_type_id",
                "employee_type_id",
                "shift_id",
                "reporting_manager_id",
                "company_id",
                "location",
                "date_joining",
                "contract_end_date",
            ],
            batch_size=None if is_postgres else 999,
        )
    if apps.is_installed("payroll"):
        import_contract_salaries(
            success_lists,
            existing_employees,
            new_work_info_list + update_work_info_list,
        )
