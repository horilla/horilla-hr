import logging
import os
from functools import partial, wraps
from urllib.parse import urlencode

from django.apps import apps
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.datastructures import MultiValueDictKeyError
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from horilla import settings
from horilla.company_scope import (
    holds_permission_on,
    may_write_company,
    work_in_company_of,
)
from horilla.error_text import error_text
from horilla.http import HorillaRedirect
from horilla.methods import handle_no_permission
from horilla.settings import BASE_DIR, TEMPLATES
from horilla.write_rules import rule_passed

logger = logging.getLogger(__name__)

TEMPLATES[0]["DIRS"] = [os.path.join(BASE_DIR, "templates")]

# A rule decorator notes on the request that it let the caller through, so a
# form that is sent knows which rule the view declared (horilla/write_rules.py).
decorator_with_arguments = (
    lambda decorator: lambda *args, **kwargs: lambda func: decorator(
        rule_passed(func, decorator, args, kwargs), *args, **kwargs
    )
)


def check_manager(employee, instance):
    from employee.models import Employee

    try:
        if isinstance(instance, Employee):
            return instance.employee_work_info.reporting_manager_id == employee
        return employee == instance.employee_id.employee_work_info.reporting_manager_id
    except:
        return False


@decorator_with_arguments
def permission_required(function, perm):
    def _function(request, *args, **kwargs):
        if request.user.has_perm(perm):
            return function(request, *args, **kwargs)

        return handle_no_permission(request)

    # Accumulate perms so login_required's @wraps propagates them automatically.
    _function._required_perms = getattr(function, "_required_perms", []) + [perm]
    return _function


def superuser_required(function):
    """Allow only Django superusers (superadmin) to enter the view."""

    function = rule_passed(function, "superuser_required")

    def _function(request, *args, **kwargs):
        if request.user.is_authenticated and request.user.is_superuser:
            return function(request, *args, **kwargs)
        return handle_no_permission(request)

    return _function


@decorator_with_arguments
def any_permission_required(function, perms):
    def _function(request, *args, **kwargs):
        if any(request.user.has_perm(perm) for perm in perms):
            return function(request, *args, **kwargs)

        return handle_no_permission(request)

    return _function


decorator_with_arguments = (
    lambda decorator: lambda *args, **kwargs: lambda func: decorator(
        rule_passed(func, decorator, args, kwargs), *args, **kwargs
    )
)


def record_owner(model, obj):
    """The employee a record of ``model`` belongs to, or None.

    Only a model whose ``employee_id`` is a single foreign key to Employee (or
    Employee itself) has an owner. Settings and company records (shifts,
    schedules, departments, tags, templates...) and records shared by many
    employees (many-to-many ``employee_id``) have none.
    """
    from django.core.exceptions import FieldDoesNotExist

    from employee.models import Employee

    if obj is None:
        return None
    if isinstance(obj, Employee):
        return obj
    try:
        field = model._meta.get_field("employee_id")
    except FieldDoesNotExist:
        return None
    if not (field.many_to_one and field.related_model is Employee):
        return None
    return resolve_target_employee(obj)


def _shared_view_object(model, args, kwargs):
    obj_id = kwargs.get("obj_id", args[0] if args else None)
    try:
        return model.objects.filter(pk=obj_id).first()
    except (ValueError, TypeError):
        return None


@decorator_with_arguments
def delete_permission(function):
    """Gate for the shared ``object_delete`` view.

    Allowed with the model's delete permission. Without it, only the reporting
    manager of the employee who owns the record may delete it; a model with no
    owning employee (company settings) always needs the permission.
    """

    def _function(request, *args, **kwargs):
        model = kwargs["model"]
        perm = f"{model._meta.app_label}.delete_{model._meta.model_name}"
        record = _shared_view_object(model, args, kwargs)
        work_in_company_of(request.user, record)
        if holds_permission_on(request.user, perm, record):
            return function(request, *args, **kwargs)
        target = record_owner(model, record)
        if target is not None and can_act_on_employee(request.user, target, perm):
            return function(request, *args, **kwargs)

        return handle_no_permission(
            request, message=_("You don't have permission for delete.")
        )

    return _function


decorator_with_arguments = (
    lambda decorator: lambda *args, **kwargs: lambda func: decorator(
        rule_passed(func, decorator, args, kwargs), *args, **kwargs
    )
)


@decorator_with_arguments
def duplicate_permission(function):
    """Gate for the shared ``object_duplicate`` view.

    Allowed with the model's add permission. Without it, only for a record
    that belongs to an employee: the caller is that employee or their
    reporting manager, and every employee named in a submitted form is too.
    A model with no owning employee always needs the permission.
    """

    def _function(request, *args, **kwargs):
        from employee.models import Employee

        model = kwargs["model"]
        perm = f"{model._meta.app_label}.add_{model._meta.model_name}"
        user = request.user
        record = _shared_view_object(model, args, kwargs)
        work_in_company_of(user, record)
        if holds_permission_on(user, perm, record):
            return function(request, *args, **kwargs)
        target = record_owner(model, record)
        if target is not None and can_act_on_employee(
            user, target, perm, allow_self=True
        ):
            submitted = []
            if request.method == "POST":
                ids = [v for v in request.POST.getlist("employee_id") if v]
                try:
                    submitted = list(Employee.objects.filter(pk__in=ids))
                except (ValueError, TypeError):
                    submitted = None
                if submitted is not None and len(submitted) != len(set(ids)):
                    submitted = None
            if submitted is not None and all(
                can_act_on_employee(user, emp, perm, allow_self=True)
                for emp in submitted
            ):
                return function(request, *args, **kwargs)

        return handle_no_permission(
            request, message=_("You don't have permission for duplicate action.")
        )

    return _function


decorator_with_arguments = (
    lambda decorator: lambda *args, **kwargs: lambda func: decorator(
        rule_passed(func, decorator, args, kwargs), *args, **kwargs
    )
)


@decorator_with_arguments
def manager_can_enter(function, perm):
    from base.models import MultipleApprovalManagers
    from employee.models import EmployeeWorkInformation

    """
    This method is used to check permission to employee for enter to the function if the employee
    do not have permission also checks, has reporting manager.
    """

    @wraps(function)
    def _function(request, *args, **kwargs):
        leave_perm = [
            "leave.view_leaverequest",
            "leave.change_leaverequest",
            "leave.delete_leaverequest",
        ]
        user = request.user
        employee = user.employee_get
        if perm in leave_perm:
            is_approval_manager = MultipleApprovalManagers.objects.filter(
                employee_id=employee.id
            ).exists()
            if is_approval_manager:
                return function(request, *args, **kwargs)
        is_manager = EmployeeWorkInformation.objects.filter(
            reporting_manager_id=employee
        ).exists()
        if user.has_perm(perm) or is_manager:
            return function(request, *args, **kwargs)

        return handle_no_permission(request)

    return _function


def resolve_target_employee(obj, employee_path="employee_id"):
    """Follow ``employee_path`` (dunder style) from ``obj`` to an Employee.

    Returns None when the path cannot be followed, so callers fail closed.
    """
    from employee.models import Employee

    if isinstance(obj, Employee):
        return obj
    current = obj
    for part in employee_path.split("__"):
        current = getattr(current, part, None)
        if current is None:
            return None
    return current if isinstance(current, Employee) else None


def can_act_on_employee(user, target, perm, allow_self=False, extra=None):
    """May ``user`` perform ``perm`` on a record that belongs to ``target``?

    Allowed when the user holds ``perm`` in the company the target works in,
    or is the target's own reporting manager. A manager
    never acts on their own record through the manager route unless
    ``allow_self`` is set. ``extra(user, target)`` can grant more (for example
    leave approvers).
    """
    if target is None:
        return False
    employee = getattr(user, "employee_get", None)
    if holds_permission_on(user, perm, target):
        return True
    if employee is None:
        return False
    if employee == target:
        return bool(allow_self)
    if check_manager(employee, target):
        return True
    return bool(extra and extra(user, target))


@decorator_with_arguments
def scoped_manager_can_enter(
    function,
    perm,
    model,
    lookup="pk",
    employee_path="employee_id",
    allow_self=False,
    extra=None,
):
    """Record-level replacement for ``manager_can_enter``.

    ``manager_can_enter`` only asks "does this caller manage anybody?", so a
    manager of one person could act on every record. This loads the object
    named by ``kwargs[lookup]``, finds the employee it belongs to and allows
    the request only if the caller may act on that employee.
    ``model`` may be a model class or an ``"app.Model"`` string.
    """

    @wraps(function)
    def _function(request, *args, **kwargs):
        model_cls = apps.get_model(model) if isinstance(model, str) else model
        try:
            obj = model_cls.objects.get(pk=kwargs.get(lookup))
        except (model_cls.DoesNotExist, ValueError, TypeError):
            return handle_no_permission(request)
        work_in_company_of(request.user, obj)
        target = resolve_target_employee(obj, employee_path)
        if not can_act_on_employee(request.user, target, perm, allow_self, extra):
            return handle_no_permission(request)
        return function(request, *args, **kwargs)

    return _function


def scoped_ids(user, model, ids, perm, employee_path="employee_id", allow_self=False):
    """Keep only the ids in ``ids`` the user may act on (bulk actions)."""
    model_cls = apps.get_model(model) if isinstance(model, str) else model
    allowed = []
    for obj in model_cls.objects.filter(pk__in=ids):
        target = resolve_target_employee(obj, employee_path)
        if can_act_on_employee(user, target, perm, allow_self):
            allowed.append(obj.pk)
    return allowed


@decorator_with_arguments
def is_recruitment_manager(function, perm):
    from recruitment.models import Recruitment

    """
    This method is used to check permission to employee for enter to the function if the employee
    do not have permission also checks, has manager of any recruitment.
    """

    def _function(request, *args, **kwargs):

        user = request.user
        perm = "recruitment.view_recruitmentsurvey"
        is_manager = False
        recs = Recruitment.objects.all()
        for i in recs:
            for manager in i.recruitment_managers.all():
                if request.user.employee_get == manager:
                    is_manager = True

        if user.has_perm(perm) or is_manager:
            return function(request, *args, **kwargs)

        return handle_no_permission(request)

    return _function


def login_required(view_func):
    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        path = request.path
        login_url = reverse("login")
        try:
            query_string = urlencode(request.GET)
        except:
            query_string = None
        redirect_url = f"{login_url}?next={request.path}"
        if query_string:
            redirect_url += f"&{query_string}"

        employee = getattr(request.user, "employee_get", None)

        if (
            not request.user.is_authenticated
            or not request.user.is_active
            or not employee
            or not employee.is_active
        ):
            if request.headers.get("HX-Request"):
                return HttpResponse(status=204, headers={"HX-Refresh": "true"})
            return redirect(redirect_url)
        # Only after the login check: writing the session for a logged-out
        # visitor would create a session row on every redirect to the login.
        res = path.split("/", 2)[1].capitalize().replace("-", " ").upper()
        if res == "PMS":
            res = "Performance"
        request.session["title"] = res
        if path == "" or path == "/":
            request.session["title"] = "Dashboard".upper()
        try:
            func = view_func(request, *args, **kwargs)
        except KeyError:
            raise
        except Exception as e:
            logger.error(e)
            if (
                "notifications_notification" in str(e)
                and request.headers.get("X-Requested-With") != "XMLHttpRequest"
            ):
                messages.warning(request, error_text(e))
                referer = request.META.get("HTTP_REFERER", "/")
                # Prevent open redirect + XSS
                if not url_has_allowed_host_and_scheme(
                    referer,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    referer = "/"

                return redirect(referer)

            if not settings.DEBUG:
                messages.error(request, error_text(e))
                return render(request, "went_wrong.html", status=404)
            raise e
        return func

    return wrapped_view


def hx_request_required(view_func):
    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        # Sec-Fetch-Mode is set by the browser itself for a genuine
        # top-level navigation and can't be spoofed by an htmx fetch()
        # call, unlike the HX-Request header alone -- some browser setups
        # send HX-Request even on a real address-bar visit, which would
        # otherwise slip through this check and render the raw fragment.
        is_real_navigation = request.META.get("HTTP_SEC_FETCH_MODE") == "navigate"
        key = "HTTP_HX_REQUEST"
        if is_real_navigation or key not in request.META.keys():
            return render(request, "405.html", status=405)
        return view_func(request, *args, **kwargs)

    return wrapped_view


def database_init_required(view_func):
    """Allow the wizard's user creation step only before setup, and only after the DB_INIT_PASSWORD was verified."""

    @wraps(view_func)
    def wrapped_view(request, *args, **kwargs):
        from base.views import initialize_database_condition

        if not initialize_database_condition():
            messages.warning(request, _("The database is already initialized."))
            return redirect("login")
        if not request.session.get("db_init_verified"):
            messages.warning(
                request,
                _("Verify the database initialization password to continue."),
            )
            return redirect("login")
        return view_func(request, *args, **kwargs)

    return wrapped_view


@decorator_with_arguments
def owner_can_enter(
    function,
    perm: str,
    model: object,
    manager_access=False,
    employee_field="employee_id",
    require_object=False,
):
    from employee.models import Employee, EmployeeWorkInformation

    """
    Only the users with permission, or the owner, or employees manager can enter,
    If manager_access:True then all the managers can enter
    If require_object:True a request for a record that does not exist is refused
    instead of being passed through to the view.
    """

    def _function(request, *args, **kwargs):
        if kwargs:
            instance_id = kwargs[list(kwargs.keys())[0]]
        else:
            instance_id = request.GET.get("employee_id") or request.POST.get(
                "employee_id"
            )
        if model == Employee:
            employee = Employee.objects.filter(id=instance_id).first()
        else:
            try:
                obj = model.objects.filter(id=instance_id).first()
                employee = getattr(obj, employee_field, None) if obj else None
            except:
                messages.error(request, _("Sorry, something went wrong!"))
                return HorillaRedirect(request)
        work_in_company_of(request.user, employee)
        if employee is None:
            # No such record, or one that belongs to nobody: only a holder of
            # the permission reaches the view, which answers "not found".
            can_enter = request.user.has_perm(perm)
        else:
            can_enter = (
                request.user.employee_get == employee
                or request.user.has_perm(perm)
                or check_manager(request.user.employee_get, employee)
                or (
                    EmployeeWorkInformation.objects.filter(
                        reporting_manager_id__employee_user_id=request.user
                    ).exists()
                    if manager_access
                    else False
                )
            )
        if can_enter:
            return function(request, *args, **kwargs)
        return render(request, "no_perm.html")

    return _function


def _setting_for_everybody(request):
    messages.error(
        request,
        _("This setting applies to all companies. Select a company to change its own."),
    )
    return HorillaRedirect(request)


def company_setting(function=None, *, methods=("POST",)):
    """
    For a view that saves a setting of the selected company, below the permission check.
    With no company selected it saves the setting of all companies, which takes
    somebody who may write for each of them.
    """
    if function is None:
        return partial(company_setting, methods=methods)

    @wraps(function)
    def _function(request, *args, **kwargs):
        from base.methods import get_session_company

        if (
            request.method in methods
            and get_session_company(request) is None
            and not may_write_company(request.user, None)
        ):
            return _setting_for_everybody(request)
        return function(request, *args, **kwargs)

    return _function


def shared_setting(function):
    """
    For a view that saves a setting there is only one of in the installation, below the
    permission check: it takes somebody who may write for every company.
    """

    @wraps(function)
    def _function(request, *args, **kwargs):
        if request.method == "POST" and not may_write_company(request.user, None):
            messages.error(
                request,
                _("Only someone who manages every company can change this setting."),
            )
            return HorillaRedirect(request)
        return function(request, *args, **kwargs)

    return _function


def install_required(function):
    from base.models import BiometricAttendance, Company, TrackLateComeEarlyOut

    def _function(request, *args, **kwargs):
        if request.path_info.endswith("late-come-early-out-view/"):
            selected_company = request.session.get("selected_company")
            if selected_company == "all":
                company = None
            else:
                company = Company.objects.filter(id=selected_company).first()

            object, created = TrackLateComeEarlyOut.objects.get_or_create(
                company_id=company
            )
            if not object or object.is_enable:
                return function(request, *args, **kwargs)
            else:
                messages.info(
                    request,
                    _(
                        "Please enable the Track Late Arrival & Early Departure from settings"
                    ),
                )
                return HorillaRedirect(request)
        selected_company = request.session.get("selected_company")
        if selected_company == "all":
            biometric_company = None
        else:
            biometric_company = Company.objects.filter(id=selected_company).first()
        object = BiometricAttendance.objects.filter(
            company_id=biometric_company
        ).first()
        if not object or object.is_installed:
            return function(request, *args, **kwargs)
        else:
            messages.info(
                request,
                _(
                    "Please activate the biometric attendance feature in the settings menu."
                ),
            )
            return HorillaRedirect(request)

    return _function


@decorator_with_arguments
def meeting_manager_can_enter(function, perm, answerable=False):
    from employee.models import Employee

    def _function(request, *args, **kwargs):

        user = request.user
        employee = user.employee_get
        is_answer_employee = False

        is_manager = (
            Employee.objects.filter(
                meeting_manager__isnull=False,
            )
            .filter(id=employee.id)
            .exists()
        )

        if answerable:
            is_answer_employee = (
                Employee.objects.filter(
                    meeting_answer_employees__isnull=False,
                )
                .filter(id=employee.id)
                .exists()
            )

        if user.has_perm(perm) or is_manager or is_answer_employee:
            return function(request, *args, **kwargs)

        return handle_no_permission(request)

    return _function


DECORATOR_MAP = {
    "login_required": login_required,
    "permission_required": permission_required,
    "superuser_required": superuser_required,
    "delete_permission": delete_permission,
    "duplicate_permission": duplicate_permission,
    "manager_can_enter": manager_can_enter,
    "is_recruitment_manager": is_recruitment_manager,
    "hx_request_required": hx_request_required,
    "owner_can_enter": owner_can_enter,
    "install_required": install_required,
    "meeting_manager_can_enter": meeting_manager_can_enter,
}


def get_decorator(decorator_string, args=None):
    decorator = DECORATOR_MAP.get(decorator_string)
    if decorator:
        if args is not None:
            if isinstance(args, (list, tuple)):
                return decorator(*args)
            else:
                return decorator(args)
        else:
            return decorator
    return None


def apply_decorators(decorators):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            decorated_func = func
            for decorator_item in decorators:
                if isinstance(decorator_item, str):
                    decorator = get_decorator(decorator_item)
                elif (
                    isinstance(decorator_item, (list, tuple))
                    and len(decorator_item) == 2
                ):
                    decorator_string, decorator_args = decorator_item
                    decorator = get_decorator(decorator_string, decorator_args)
                else:
                    print(f"Warning: Invalid decorator format: {decorator_item}")
                    continue

                if decorator:
                    if callable(decorator):
                        decorated_func = decorator(decorated_func)
                    else:
                        # For decorators returned by decorator_with_arguments
                        decorated_func = decorator(decorated_func)
                else:
                    print(f"Warning: Decorator '{decorator_item}' not found or invalid")
            return decorated_func(*args, **kwargs)

        return wrapper

    return decorator


@decorator_with_arguments
def check_integration_enabled(func, app_name):
    """
    Decorator to check if the integration app is installed and enabled.
    """
    from base.models import IntegrationApps

    @wraps(func)
    def wrapper(request=None, *args, **kwargs):
        if not IntegrationApps.objects.filter(
            app_label=app_name, is_enabled=True
        ).exists():
            if request:
                try:
                    app_config = apps.get_app_config(app_name)
                    app_verbose_name = app_config.verbose_name
                except LookupError:
                    app_verbose_name = app_name

                return handle_no_permission(
                    request, message=f"Access to '{app_verbose_name}' is disabled."
                )

            return None

        return func(request, *args, **kwargs)

    return wrapper
