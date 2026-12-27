import contextlib
import json
import logging
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

from django.apps import apps
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.utils import IntegrityError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_POST, require_http_methods

from base.context_processors import intial_notice_period
from base.methods import closest_numbers, eval_validate, paginator_qry, sortby
from base.models import Department, JobPosition
from base.views import general_settings
from employee.models import Employee
from horilla.http.values import request_values
from horilla import horilla_middlewares
from horilla.decorators import (
    hx_request_required,
    login_required,
    manager_can_enter,
    owner_can_enter,
    permission_required,
)
from horilla.group_by import group_by_queryset as group_by
from horilla.http.response import HorillaRedirect
from horilla.methods import get_horilla_model_class, handle_no_permission
from horilla.privilege import can_modify_employee_account
from horilla_auth.models import HorillaUser
from horilla_views.generic.cbv.views import HorillaFormView
from notifications.signals import notify
from offboarding.decorators import (
    any_manager_can_enter,
    check_feature_enabled,
    offboarding_manager_can_enter,
    offboarding_or_stage_manager_can_enter,
)
from offboarding.filters import (
    LetterFilter,
    LetterReGroup,
    PipelineEmployeeFilter,
    PipelineFilter,
    PipelineStageFilter,
)
from offboarding.forms import (
    NoteForm,
    OffboardingEmployeeForm,
    OffboardingForm,
    OffboardingStageForm,
    ResignationCancelForm,
    ResignationLetterForm,
    StageSelectForm,
    TaskForm,
)
from offboarding.methods import (
    cancel_resignation,
    decide_resignation_cancellation,
    request_resignation_cancellation,
)
from offboarding.models import (
    EmployeeTask,
    Offboarding,
    OffboardingEmployee,
    OffboardingGeneralSetting,
    OffboardingNote,
    OffboardingStage,
    OffboardingStageMultipleFile,
    OffboardingTask,
    ResignationComment,
    ResignationFile,
    ResignationLetter,
)
from offboarding.scope import (
    CHANGE_PERM,
    can_manage_offboarding_employee,
    can_update_employee_task,
    managed_offboarding_ids,
    manages_offboarding,
    manages_offboarding_task,
    scope_stage_move,
    visible_offboarding_employees,
    visible_offboardings,
)
from horilla.write_rules import own_write_rule

logger = logging.getLogger(__name__)


def pipeline_grouper(filters={}, offboardings=[]):
    groups = []
    request = getattr(horilla_middlewares._thread_locals, "request", None)
    for offboarding in offboardings:
        employees = []
        stages = PipelineStageFilter(
            filters, queryset=offboarding.offboardingstage_set.all()
        ).qs.order_by("id")
        all_stages_grouper = []
        data = {"offboarding": offboarding, "stages": [], "employees": []}
        for stage in stages:
            all_stages_grouper.append({"grouper": stage, "list": []})
            stage_employees = PipelineEmployeeFilter(
                filters,
                OffboardingEmployee.objects.filter(stage_id=stage),
            ).qs.order_by("stage_id__id")

            if request:
                stage_employees = visible_offboarding_employees(
                    request.user, stage_employees
                )

            page_name = "page" + stage.title + str(offboarding.id)
            employee_grouper = group_by(
                stage_employees,
                "stage_id",
                filters.get(page_name),
                page_name,
            ).object_list
            employees = employees + list(stage_employees.values_list("id", flat=True))
            data["stages"] = data["stages"] + employee_grouper

        ordered_data = []

        # combining un used groups in to the grouper
        groupers = data["stages"]
        for stage in stages:
            found = False
            for grouper in groupers:
                if grouper["grouper"] == stage:
                    ordered_data.append(grouper)
                    found = True
                    break
            if not found:
                ordered_data.append({"grouper": stage})
        data = {
            "offboarding": offboarding,
            "stages": ordered_data,
            "employee_ids": employees,
        }
        groups.append(data)

    return groups


def paginator_qry_offboarding_limited(qryset, page_number):
    """
    This method is used to generate common paginator limit.
    """
    paginator = Paginator(qryset, 3)
    qryset = paginator.get_page(page_number)
    return qryset


@login_required
@any_manager_can_enter(
    "offboarding.view_offboarding", offboarding_employee_can_enter=True
)
def pipeline(request):
    """
    Offboarding pipeline view
    """
    # Apply filters and pagination
    offboardings = PipelineFilter().qs
    paginated_offboardings = paginator_qry_offboarding_limited(
        offboardings, request.GET.get("page")
    )

    # Group data after pagination
    groups = pipeline_grouper({}, paginated_offboardings)

    for item in groups:
        setattr(item["offboarding"], "stages", item["stages"])

    stage_forms = {}
    for offboarding in paginated_offboardings:
        stage_forms[str(offboarding.id)] = StageSelectForm(offboarding=offboarding)

    filter_dict = parse_qs(request.GET.urlencode())

    return render(
        request,
        "offboarding/pipeline/pipeline.html",
        {
            "offboardings": groups,  # Grouped data
            "paginated_offboardings": paginated_offboardings,  # Original paginated object
            "employee_filter": PipelineEmployeeFilter(),
            "pipeline_filter": PipelineFilter(),
            "stage_filter": PipelineStageFilter(),
            "stage_forms": stage_forms,
            "filter_dict": filter_dict,
            "today": datetime.today().date(),
        },
    )


@login_required
@hx_request_required
@any_manager_can_enter(
    "offboarding.view_offboarding", offboarding_employee_can_enter=True
)
def filter_pipeline(request):
    """
    This method is used filter offboarding process
    """
    offboardings = visible_offboardings(request.user, PipelineFilter(request.GET).qs)
    paginated_offboardings = paginator_qry_offboarding_limited(
        offboardings, request.GET.get("page")
    )

    groups = pipeline_grouper(request.GET, paginated_offboardings)
    for item in groups:
        setattr(item["offboarding"], "stages", item["stages"])
    stage_forms = {}
    for offboarding in paginated_offboardings:
        stage_forms[str(offboarding.id)] = StageSelectForm(offboarding=offboarding)
    return render(
        request,
        "offboarding/pipeline/offboardings.html",
        {
            "offboardings": groups,
            "paginated_offboardings": paginated_offboardings,
            "stage_forms": stage_forms,
            "filter_dict": parse_qs(request.GET.urlencode()),
        },
    )


@login_required
@hx_request_required
@permission_required("offboarding.add_offboarding")
def create_offboarding(request):
    """
    Create offboarding view
    """
    instance_id = eval_validate(str(request.GET.get("instance_id")))
    instance = None
    if instance_id and isinstance(instance_id, int):
        instance = Offboarding.objects.filter(id=instance_id).first()
    form = OffboardingForm(instance=instance)
    if request.method == "POST":
        form = OffboardingForm(request.POST, instance=instance)
        if form.is_valid():
            off_boarding = form.save()
            messages.success(request, _("Offboarding saved"))
            users = [
                employee.employee_user_id for employee in off_boarding.managers.all()
            ]
            notify.send(
                request.user.employee_get,
                recipient=users,
                verb=gettext_noop("You are chosen as an offboarding manager"),
                icon="people-circle",
                redirect=reverse("offboarding-pipeline"),
            )

            return HorillaRedirect(request)

    return render(
        request,
        "offboarding/pipeline/form.html",
        {
            "form": form,
        },
    )


@require_POST
@login_required
@permission_required("offboarding.delete_offboarding")
def delete_offboarding(request, id):
    """
    This method is used to delete offboardings
    """
    try:
        offboarding = Offboarding.objects.get(id=id)
        offboarding.delete()
        messages.success(request, _("Offboarding deleted"))
    except (Offboarding.DoesNotExist, OverflowError):
        messages.error(request, _("Offboarding not found"))
    return redirect(filter_pipeline)


@login_required
@offboarding_manager_can_enter("offboarding.add_offboardingstage")
def create_stage(request):
    """
    This method is used to create stages for offboardings
    """
    offboarding_id = request.GET["offboarding_id"]
    instance_id = eval_validate(str(request.GET.get("instance_id")))
    instance = None
    if instance_id and isinstance(instance_id, int):
        instance = OffboardingStage.objects.get(id=instance_id)
    offboarding = Offboarding.objects.get(id=offboarding_id)
    form = OffboardingStageForm(instance=instance)
    form.instance.offboarding_id = offboarding
    if request.method == "POST":
        form = OffboardingStageForm(request.POST, instance=instance)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.offboarding_id = offboarding
            instance.save()
            instance.managers.set(form.data.getlist("managers"))
            messages.success(request, _("Stage saved"))
            users = [employee.employee_user_id for employee in instance.managers.all()]
            notify.send(
                request.user.employee_get,
                recipient=users,
                verb=gettext_noop("You are chosen as offboarding stage manager"),
                icon="people-circle",
                redirect=reverse("offboarding-pipeline"),
            )
            return HorillaRedirect(request)

    return render(request, "offboarding/stage/form.html", {"form": form})


@login_required
@offboarding_manager_can_enter("offboarding.change_offboardingstage")
def update_stage_order(request, pk):
    """
    This method is used to update the stage sequence of the offboarding
    """
    offboarding = Offboarding.find(pk)
    if not offboarding:
        return HorillaRedirect(request, message=_("Offboarding not found"))
    if not manages_offboarding(
        request.user, offboarding, "offboarding.change_offboardingstage"
    ):
        return handle_no_permission(request)

    if request.method == "POST":
        try:
            order = json.loads(request.POST.get("order", "[]"))
            for index, stage_id in enumerate(order):
                stage = offboarding.offboardingstage_set.get(id=stage_id)
                stage.sequence = index + 1
                stage.save()
            messages.success(request, _("Sequence Updated Successfully"))
            return JsonResponse({"status": "success"})
        except Exception as e:
            messages.error(request, _("Error Updating Sequence.."))
            return JsonResponse({"status": "error", "message": str(e)}, status=400)

    stages = offboarding.offboardingstage_set.order_by("sequence")

    return render(
        request,
        "cbv/exit_process/stage_order.html",
        {
            "stages": stages,
            "offboarding": offboarding,
        },
    )


@login_required
@any_manager_can_enter("offboarding.add_offboardingemployee")
def add_employee(request):
    """
    This method is used to add employee to the stage
    """
    default_notice_period = (
        intial_notice_period(request)["get_initial_notice_period"]
        if intial_notice_period(request)["get_initial_notice_period"]
        else 0
    )
    end_date = datetime.today() + timedelta(days=default_notice_period)
    stage_id = request.GET["stage_id"]
    instance_id = eval_validate(str(request.GET.get("instance_id")))
    instance = None
    if instance_id and isinstance(instance_id, int):
        instance = OffboardingEmployee.objects.get(id=instance_id)
    stage = OffboardingStage.objects.get(id=stage_id)
    form = OffboardingEmployeeForm(
        initial={"stage_id": stage, "notice_period_ends": end_date}, instance=instance
    )
    form.instance.stage_id = stage
    if request.method == "POST":
        form = OffboardingEmployeeForm(request.POST, instance=instance)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.stage_id = stage
            instance.save()
            messages.success(request, _("Employee saved"))
            if not instance_id:
                notify.send(
                    request.user.employee_get,
                    recipient=instance.employee_id.employee_user_id,
                    verb=gettext_noop(
                        "You have been added to the %(stage)s of %(offboarding_id)s"
                    ),
                    verb_params={
                        "stage": str(stage),
                        "offboarding_id": str(stage.offboarding_id),
                    },
                    redirect=reverse("offboarding-pipeline"),
                    icon="information",
                )
            return HorillaRedirect(request)

    return render(request, "offboarding/employee/form.html", {"form": form})


@require_POST
@login_required
@permission_required("offboarding.delete_offboardingemployee")
def delete_employee(request):
    """
    This method is used to delete the offboarding employee
    """
    employee_ids = request_values(request).getlist("employee_ids")
    instances = OffboardingEmployee.objects.filter(id__in=employee_ids)
    if instances:
        instances.delete()
        messages.success(request, _("Offboarding employee deleted"))
        notify.send(
            request.user.employee_get,
            recipient=HorillaUser.objects.filter(
                id__in=instances.values_list("employee_id__employee_user_id", flat=True)
            ),
            verb=gettext_noop("You have been removed from the offboarding"),
            redirect=reverse("offboarding-pipeline"),
            icon="information",
        )
    else:
        messages.error(request, _("Employees not found"))
    return redirect(filter_pipeline)


@require_POST
@login_required
@permission_required("offboarding.delete_offboardingstage")
def delete_stage(request):
    """
    This method  is used to delete the offboarding stage
    """
    ids = request_values(request).getlist("ids")
    try:
        instances = OffboardingStage.objects.filter(id__in=ids)
        if instances:
            instances.delete()
            messages.success(request, _("Stage deleted"))
        else:
            messages.error(request, _("Stage not found"))
    except OverflowError:
        messages.error(request, _("Stage not found"))
    return HorillaRedirect(request)


def _blocked_required_tasks_message(employees, stage):
    """
    Returns an error message if moving any of ``employees`` forward to
    ``stage`` is blocked by required tasks that are not yet completed in
    their current stage. Returns None if the move is allowed.
    """
    if stage.sequence is None:
        return None
    blocked_lines = []
    for employee in employees:
        current_stage = employee.stage_id
        if not current_stage or current_stage.sequence is None:
            continue
        pending_tasks = employee.pending_required_tasks(current_stage)
        if pending_tasks.exists():
            task_titles = ", ".join(pending_tasks.values_list("title", flat=True))
            blocked_lines.append(f"{employee}: {task_titles}")
    if not blocked_lines:
        return None
    return str(
        _(
            "Complete the following required task(s) before moving to "
            "the next stage: %(details)s"
        )
        % {"details": "; ".join(blocked_lines)}
    )


def _swal_error_script(message):
    """
    A SweetAlert2 error script snippet for the given message.
    """
    return (
        "<script>Swal.fire({"
        f"icon: 'error', title: {json.dumps(str(_('Cannot Change Stage')))}, "
        f"text: {json.dumps(message)}"
        "});</script>"
    )


def _movable_to_stage(request, employees, stage):
    """Moving someone into an archived stage archives their employee record and
    ends their login, so it is held to the same rule as archiving them directly:
    a leaver whose account has more privileges than the person moving them stays
    where they are. Any other stage gives an archived leaver the login back, so the
    same goes for them."""
    archiving = stage.type == "archived"
    allowed = [
        leaver.pk
        for leaver in employees.select_related(
            "employee_id__employee_user_id", "stage_id"
        )
        if not (
            archiving
            or not leaver.employee_id.is_active
            or (leaver.stage_id and leaver.stage_id.type == "archived")
        )
        or can_modify_employee_account(request.user, leaver.employee_id, CHANGE_PERM)
    ]
    if len(allowed) != employees.count():
        messages.warning(
            request,
            (
                _("Accounts with more privileges than yours were not archived.")
                if archiving
                else _("Some employees were not moved: you do not manage that change.")
            ),
        )
    return employees.filter(pk__in=allowed)


@require_POST
@login_required
@hx_request_required
@any_manager_can_enter("offboarding.change_offboarding")
def change_stage(request):
    """
    This method is used to update the stages of the employee
    """
    employee_ids = request_values(request).getlist("employee_ids")
    stage_id = request_values(request).get("stage_id")
    if not stage_id:
        return HttpResponse()
    employees = OffboardingEmployee.objects.filter(id__in=employee_ids)
    stage = OffboardingStage.objects.filter(id=stage_id).first()
    if not stage:
        return HttpResponse()
    employees, refused = scope_stage_move(request.user, employees, stage)
    if refused:
        messages.warning(
            request,
            _("Some employees were not moved: you do not manage that change."),
        )
    employees = _movable_to_stage(request, employees, stage)

    blocked_message = _blocked_required_tasks_message(employees, stage)
    if blocked_message:
        stage_forms = {}
        stage_forms[str(stage.offboarding_id.id)] = StageSelectForm(
            offboarding=stage.offboarding_id
        )
        groups = pipeline_grouper({}, [stage.offboarding_id])
        for item in groups:
            setattr(item["offboarding"], "stages", item["stages"])
        response = render(
            request,
            "offboarding/stage/offboarding_body.html",
            {
                "offboarding": groups[0],
                "stage_forms": stage_forms,
                "today": datetime.today().date(),
            },
        )
        response.content += _swal_error_script(blocked_message).encode()
        return response

    # This wont trigger the save method inside the offboarding employee
    # employees.update(stage_id=stage)
    for employee in employees:
        employee.stage_id = stage
        employee.save()

    target_state = False if stage.type == "archived" else True
    employee_ids = employees.values_list("employee_id__id", flat=True)
    # Saved one at a time rather than through a queryset update(), because
    # update() skips save() and therefore sync_login_access(). Authentication
    # reads HorillaUser.is_active, not Employee.is_active, so updating in bulk
    # archived the employee record while leaving the person's login working --
    # and the API issues 30-day refresh tokens, so a leaver kept API access for
    # up to a month. Syncing both directions also means moving someone back out
    # of the archived stage restores their access.
    # Atomic because this is now several statements where it used to be one:
    # Employee.save() runs full_clean(), so one legacy row that no longer
    # validates would otherwise abort the batch half-applied, leaving some
    # people archived and others not.
    with transaction.atomic():
        for employee_record in Employee.objects.filter(
            id__in=employee_ids,
            is_active=not target_state,  # Only touch rows whose state differs
        ):
            employee_record.is_active = target_state
            employee_record.save()
            employee_record.sync_login_access()

    stage_forms = {}
    stage_forms[str(stage.offboarding_id.id)] = StageSelectForm(
        offboarding=stage.offboarding_id
    )
    notify.send(
        request.user.employee_get,
        recipient=HorillaUser.objects.filter(
            id__in=employees.values_list("employee_id__employee_user_id", flat=True)
        ),
        verb=gettext_noop("Offboarding stage has been changed"),
        redirect=reverse("offboarding-pipeline"),
        icon="information",
    )
    groups = pipeline_grouper({}, [stage.offboarding_id])
    for item in groups:
        setattr(item["offboarding"], "stages", item["stages"])
    return render(
        request,
        "offboarding/stage/offboarding_body.html",
        {
            "offboarding": groups[0],
            "stage_forms": stage_forms,
            "response_message": _("stage changed successfully."),
            "today": datetime.today().date(),
        },
    )


@require_POST
@login_required
@hx_request_required
@any_manager_can_enter("offboarding.change_offboarding")
def change_offboarding_stage(request):
    """
    This method is used to update the stages of the employee
    """
    employee_ids = request_values(request).getlist("employee_ids")
    stage_id = request_values(request).get("stage_id")
    if not stage_id:
        return HttpResponse()
    employees = OffboardingEmployee.objects.filter(id__in=employee_ids)
    stage = OffboardingStage.objects.filter(id=stage_id).first()
    if not stage:
        return HttpResponse()
    employees, refused = scope_stage_move(request.user, employees, stage)
    if refused:
        messages.warning(
            request,
            _("Some employees were not moved: you do not manage that change."),
        )
    employees = _movable_to_stage(request, employees, stage)

    blocked_message = _blocked_required_tasks_message(employees, stage)
    if blocked_message:
        return HorillaFormView.HttpResponse(
            script=(
                "Swal.fire({"
                f"icon: 'error', title: {json.dumps(str(_('Cannot Change Stage')))}, "
                f"text: {json.dumps(blocked_message)}"
                "});"
            )
        )

    # This wont trigger the save method inside the offboarding employee
    # employees.update(stage_id=stage)
    for employee in employees:
        employee.stage_id = stage
        employee.save()
    if stage.type == "archived":
        # Same reason as in change_stage: update() would skip save(), and with
        # it sync_login_access(), leaving the leaver's login enabled.
        with transaction.atomic():
            for leaver in Employee.objects.filter(
                id__in=employees.values_list("employee_id__id", flat=True),
                is_active=True,
            ):
                leaver.is_active = False
                leaver.save()
                leaver.sync_login_access()
    stage_forms = {}
    stage_forms[str(stage.offboarding_id.id)] = StageSelectForm(
        offboarding=stage.offboarding_id
    )
    notify.send(
        request.user.employee_get,
        recipient=HorillaUser.objects.filter(
            id__in=employees.values_list("employee_id__employee_user_id", flat=True)
        ),
        verb=gettext_noop("Offboarding stage has been changed"),
        redirect=reverse("offboarding-pipeline"),
        icon="information",
    )
    groups = pipeline_grouper({}, [stage.offboarding_id])
    for item in groups:
        setattr(item["offboarding"], "stages", item["stages"])

    return HorillaFormView.HttpResponse()


@login_required
@hx_request_required
def view_notes(request, employee_id=None):
    """
    This method is used to render all the notes of the employee
    """
    offboarding_employee = OffboardingEmployee.objects.filter(id=employee_id).first()
    if offboarding_employee is not None and not can_manage_offboarding_employee(
        request.user, offboarding_employee, "offboarding.view_offboardingnote"
    ):
        return handle_no_permission(request)
    if request.FILES:
        files = request.FILES.getlist("files")
        note = OffboardingNote.objects.filter(
            id=request.GET.get("note_id") or 0, employee_id=offboarding_employee
        ).first()
        if note is None:
            return handle_no_permission(request)
        attachments = []
        for file in files:
            attachment = OffboardingStageMultipleFile()
            attachment.attachment = file
            attachment.save()
            attachments.append(attachment)
        note.attachments.add(*attachments)
    offboarding_employee_id = employee_id
    employee = OffboardingEmployee.objects.filter(id=offboarding_employee_id).first()
    if not employee:
        return HttpResponse()

    return render(
        request,
        "offboarding/note/view_notes.html",
        {
            "employee": employee,
        },
    )


@login_required
@own_write_rule("the permission or a manager of the offboarding")
def add_note(request):
    """
    This method is used to create note for the offboarding employee
    """
    employee_id = request.GET.get("employee_id")
    if not employee_id:
        return HorillaRedirect(request, message=_("Missing required parameter."))
    employee = OffboardingEmployee.find(employee_id)
    if not employee:
        return HorillaRedirect(request, message=_("Employee not found."))
    if not can_manage_offboarding_employee(
        request.user, employee, "offboarding.add_offboardingnote"
    ):
        return handle_no_permission(request)
    form = NoteForm()
    if request.method == "POST":
        form = NoteForm(request.POST, request.FILES)
        form.instance.employee_id = employee
        if form.is_valid():
            form.save()
            messages.success(request, _("Note added successfully"))
            return redirect("view-offboarding-note", employee_id=employee.id)
    return render(
        request,
        "offboarding/note/view_notes.html",
        {
            "form": form,
            "employee": employee,
        },
    )


@require_POST
@login_required
def offboarding_note_delete(request, note_id):
    """
    This method is used to delete the offboarding note
    """
    script = ""
    try:
        note = OffboardingNote.objects.get(id=note_id)
        if not can_manage_offboarding_employee(
            request.user, note.employee_id, "offboarding.delete_offboardingnote"
        ):
            return handle_no_permission(request)
        note.delete()
        messages.success(request, _("The note has been successfully deleted."))
    except OffboardingNote.DoesNotExist:
        return HorillaRedirect(request, message=_("Note not found."))
    return HttpResponse(script)


@require_POST
@login_required
@hx_request_required
@permission_required("offboarding.delete_offboardingnote")
def delete_attachment(request):
    """
    Used to delete attachment
    """
    script = ""
    ids = request_values(request).getlist("ids")
    OffboardingStageMultipleFile.objects.filter(id__in=ids).delete()
    messages.success(request, _("File deleted successfully"))
    return HttpResponse(script)


@login_required
@offboarding_or_stage_manager_can_enter("offboarding.add_offboardingtask")
def add_task(request):
    """
    This method is used to add offboarding tasks
    """
    stage_id = request.GET.get("stage_id")
    instance_id = eval_validate(str(request.GET.get("instance_id")))
    employees = OffboardingEmployee.objects.filter(stage_id=stage_id)
    instance = None
    if instance_id:
        instance = OffboardingTask.objects.filter(id=instance_id).first()
    form = TaskForm(
        initial={
            "stage_id": stage_id,
            "tasks_to": employees,
        },
        instance=instance,
    )
    if request.method == "POST":
        form = TaskForm(
            request.POST,
            instance=instance,
            initial={
                "stage_id": stage_id,
            },
        )
        if form.is_valid():
            form.save()
            messages.success(request, _("Task Added"))
    return render(
        request,
        "offboarding/task/form.html",
        {
            "form": form,
        },
    )


@require_POST
@login_required
@any_manager_can_enter(
    "offboarding.change_employeetask", offboarding_employee_can_enter=True
)
def update_task_status(request, *args, **kwargs):
    """
    This method is used to update the assigned tasks status
    """
    stage_id = request_values(request).get("stage_id")
    employee_ids = request_values(request).getlist("employee_ids")
    task_id = request_values(request).get("task_id")
    status = request_values(request).get("task_status")
    if not task_id or not status or not stage_id or not employee_ids:
        return HorillaRedirect(request, message=_("Missing required parameters."))
    if status not in dict(EmployeeTask.statuses):
        return HorillaRedirect(request, message=_("Invalid task status."))
    # Each assigned task is checked: the caller must hold the permission, be
    # the leaver it is assigned to, or manage its task, stage or offboarding.
    employee_task = EmployeeTask.objects.filter(
        employee_id__id__in=employee_ids, task_id__id=task_id
    )
    allowed = [
        task.pk
        for task in employee_task.select_related(
            "employee_id", "task_id__stage_id__offboarding_id"
        )
        if can_update_employee_task(request.user, task)
    ]
    if len(allowed) != employee_task.count():
        return handle_no_permission(request)
    employee_task.update(status=status)
    messages.success(request, _("Task status updated successfully..."))
    notify.send(
        request.user.employee_get,
        recipient=HorillaUser.objects.filter(
            id__in=employee_task.values_list(
                "task_id__managers__employee_user_id", flat=True
            )
        ),
        verb=gettext_noop("Offboarding Task status has been updated"),
        redirect=reverse("offboarding-pipeline"),
        icon="information",
    )
    stage = OffboardingStage.find(stage_id)
    if not stage:
        return HorillaRedirect(request, message=_("Stage not found"))
    stage_forms = {}
    stage_forms[str(stage.offboarding_id.id)] = StageSelectForm(
        offboarding=stage.offboarding_id
    )
    groups = pipeline_grouper({}, [stage.offboarding_id])
    for item in groups:
        setattr(item["offboarding"], "stages", item["stages"])
    return render(
        request,
        "offboarding/stage/offboarding_body.html",
        {
            "offboarding": groups[0],
            "stage_forms": stage_forms,
            "response_message": _("Task status changed successfully."),
        },
    )


@require_POST
@login_required
@any_manager_can_enter("offboarding.add_employeetask")
def task_assign(request):
    """
    This method is used to assign task to employees
    """
    employee_ids = request_values(request).getlist("employee_ids")
    task_id = request_values(request).get("task_id")
    task = OffboardingTask.find(task_id)
    if not task or not task.stage_id:
        return HorillaRedirect(request, message=_("Task not found"))
    if not (
        request.user.has_perm("offboarding.add_employeetask")
        or manages_offboarding_task(request.user, task)
    ):
        return handle_no_permission(request)
    # A task is given to the leavers of its own offboarding.
    employees = OffboardingEmployee.objects.filter(
        id__in=employee_ids,
        stage_id__offboarding_id=task.stage_id.offboarding_id,
    )
    failed = []
    for employee in employees:
        try:
            assigned_task = EmployeeTask()
            assigned_task.employee_id = employee
            assigned_task.task_id = task
            assigned_task.save()
        except (IntegrityError, ValidationError) as error:
            # The employee already has this task, or the row fails model
            # validation. Skipping that employee is right, but this was a
            # bare except inside the loop, so every other failure was also
            # silent and the caller still saw a success page.
            failed.append(employee)
            logger.warning(
                "task %s not assigned to %s: %s", task.pk, employee.pk, error
            )
    if failed:
        messages.warning(
            request,
            _("Task could not be assigned to %(count)s employee(s).")
            % {"count": len(failed)},
        )
    offboarding = task.stage_id.offboarding_id
    stage_forms = {}
    stage_forms[str(offboarding.id)] = StageSelectForm(offboarding=offboarding)
    groups = pipeline_grouper({}, [task.stage_id.offboarding_id])
    for item in groups:
        setattr(item["offboarding"], "stages", item["stages"])
    return render(
        request,
        "offboarding/stage/offboarding_body.html",
        {
            "offboarding": groups[0],
            "stage_forms": stage_forms,
            "response_message": _("Task Assigned"),
            "today": datetime.today().date(),
        },
    )


@require_POST
@login_required
@offboarding_or_stage_manager_can_enter("offboarding.delete_offboardingtask")
def delete_task(request):
    """
    This method is used to delete the task
    """
    task_ids = request_values(request).getlist("task_ids")
    tasks = OffboardingTask.objects.filter(id__in=task_ids)
    if not request.user.has_perm("offboarding.delete_offboardingtask"):
        tasks = tasks.filter(
            stage_id__offboarding_id__in=managed_offboarding_ids(request.user)
        )
    if tasks:
        tasks.delete()
        messages.success(request, _("Task deleted"))
    else:
        messages.error(request, _("Task not found"))
    return redirect(filter_pipeline)


@login_required
@hx_request_required
@owner_can_enter("view_employeetask", EmployeeTask)
def offboarding_individual_view(request, emp_id):
    """
    This method is used to get the individual view of the offboarding employees
    parameters:
        emp_id(int): the id of the offboarding employee
    """
    employee = OffboardingEmployee.objects.get(id=emp_id)
    tasks = EmployeeTask.objects.filter(employee_id=emp_id)
    stage_forms = {}
    offboarding_stages = OffboardingStage.objects.filter(
        offboarding_id=employee.stage_id.offboarding_id
    )
    stage_forms[str(employee.stage_id.offboarding_id.id)] = StageSelectForm(
        offboarding=employee.stage_id.offboarding_id
    )
    context = {
        "employee": employee,
        "tasks": tasks,
        "choices": EmployeeTask.statuses,
        "offboarding_stages": offboarding_stages,
        "stage_forms": stage_forms,
    }

    requests_ids_json = request.GET.get("requests_ids")
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, emp_id)
        context["requests_ids"] = requests_ids_json
        context["previous"] = previous_id
        context["next"] = next_id
    return render(request, "offboarding/pipeline/individual_view.html", context)


@login_required
@permission_required("offboarding.view_resignationletter")
@check_feature_enabled("resignation_request")
def request_view(request):
    """
    This method is used to view the resignation request
    """
    default_filter = {"status": "requested"}
    filter_instance = LetterFilter(default_filter)
    letters = ResignationLetter.objects.all()
    offboardings = Offboarding.objects.all()

    return render(
        request,
        "offboarding/resignation/requests_view.html",
        {
            "letters": paginator_qry(letters, request.GET.get("page")),
            "f": filter_instance,
            "filter_dict": {"status": ["Requested"]},
            "offboardings": offboardings,
            "gp_fields": LetterReGroup.fields,
        },
    )


@login_required
@owner_can_enter("view_resignationletter", ResignationLetter)
@permission_required("offboarding.view_resignationletter")
def request_single_view(request, id):
    letter = ResignationLetter.find(id)
    if not letter:
        return HorillaRedirect(request, message=_("Resignation letter not found"))
    context = {
        "letter": letter,
    }
    requests_ids_json = request.GET.get("requests_ids")
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, id)
        context["requests_ids"] = requests_ids_json
        context["previous"] = previous_id
        context["next"] = next_id
    return render(
        request,
        "offboarding/resignation/request_single_view.html",
        context,
    )


@login_required
@check_feature_enabled("resignation_request")
def search_resignation_request(request):
    """
    This method is used to search/filter the letter
    """
    # This endpoint returns only the list/filter fragment; a genuine
    # top-level browser navigation/reload should land on the real
    # Resignation Requests page instead of showing the raw fragment.
    if request.headers.get("Sec-Fetch-Mode") == "navigate":
        redirect_url = reverse("resignation-request-view")
        query_string = request.GET.urlencode()
        if query_string:
            redirect_url = f"{redirect_url}?{query_string}"
        return redirect(redirect_url)
    if request.user.has_perm("offboarding.view_resignationletter"):
        letters = LetterFilter(request.GET).qs
    else:
        letters = ResignationLetter.objects.filter(
            employee_id__employee_user_id=request.user
        )
    field = request.GET.get("field")
    data_dict = parse_qs(request.GET.urlencode())
    template = "offboarding/resignation/request_cards.html"
    if request.GET.get("view") == "list":
        template = "offboarding/resignation/request_list.html"

    if request.GET.get("sortby"):
        letters = sortby(request, letters, "sortby")
        data_dict.pop("sortby")

    if field != "" and field is not None:
        letters = group_by(letters, field, request.GET.get("page"), "page")
        list_values = [entry["list"] for entry in letters]
        id_list = []
        for value in list_values:
            for instance in value.object_list:
                id_list.append(instance.id)

        requests_ids = json.dumps(list(id_list))
        template = "offboarding/resignation/group_by.html"

    else:
        letters = paginator_qry(letters, request.GET.get("page"))
        requests_ids = json.dumps([instance.id for instance in letters.object_list])

    if request.GET.get("view"):
        data_dict.pop("view")
    pagination = (
        False
        if request.META.get("HTTP_REFERER")
        and request.META.get("HTTP_REFERER").endswith("employee-profile/")
        else True
    )
    return render(
        request,
        template,
        {
            "letters": letters,
            "filter_dict": data_dict,
            "pd": request.GET.urlencode(),
            "pagination": pagination,
            "requests_ids": requests_ids,
            "field": field,
        },
    )


@login_required
@hx_request_required
@check_feature_enabled("resignation_request")
def resignation_tab(request, pk):

    letters = ResignationLetter.objects.filter(employee_id=pk)
    employee = Employee.objects.get(id=pk)
    return render(
        request,
        "cbv/resignation/resignation_tab.html",
        {"letters": letters, "employee": employee},
    )


def resignation_list_swap_response(original_request):
    """
    Render the resignation list CBV fragment for hx-target=\"#listContainer\" swaps.
    Subrequest keeps session (Horilla CACHE filters) without relying on client-side JS reload.
    """
    from django.test import RequestFactory

    from offboarding.cbv.resignation import ResignationListView

    list_path = reverse("list-resignation-request")
    qs = ""
    hx_cur = original_request.headers.get("HX-Current-URL", "")
    if hx_cur:
        p = urlparse(hx_cur)
        if "list-resignation-requests" in (p.path or ""):
            qs = p.query or ""

    try:
        rf = RequestFactory()
        path = f"{list_path}?{qs}" if qs else list_path
        sub = rf.get(
            path,
            HTTP_HX_REQUEST="true",
            HTTP_COOKIE=original_request.META.get("HTTP_COOKIE", ""),
            HTTP_HOST=original_request.META.get("HTTP_HOST", ""),
        )
        sub.user = getattr(original_request, "user", None)
        sub.session = original_request.session
        resp = ResignationListView.as_view()(sub)
        if hasattr(resp, "render") and callable(resp.render):
            resp = resp.render()
        return resp
    except Exception:
        return HttpResponse(" ", content_type="text/html")


def resignation_reload_script_response():
    """
    Re-triggers the resignation list's own hidden reload button instead of
    rebuilding the list server-side: that button already carries the exact
    filter the list is currently showing, so this is the only reliable way
    to keep the applied filter after an action that doesn't target
    #listContainer itself.
    """
    # Deferred: this script runs mid-swap (it's arriving via its own htmx
    # swap into #resignationActionTarget); clicking .reload-record
    # synchronously here races that outer swap's settle step and can hand
    # htmx a detached node to swap into. A tick later, it's settled.
    script = (
        "<script>"
        "setTimeout(function () {"
        "$('.reload-record').click();"
        "$('#reloadMessagesButton').click();"
        "}, 0);"
        "</script>"
    )
    return HttpResponse(script)


@require_POST
@login_required
@check_feature_enabled("resignation_request")
def delete_resignation_request(request):
    """
    This method is used to delete resignation letter instance
    """
    ids = request_values(request).getlist("letter_ids")
    if request.user.has_perm("offboarding.delete_resignationletter"):
        ResignationLetter.objects.filter(id__in=ids).delete()
    else:
        ResignationLetter.objects.filter(
            id__in=ids, employee_id__employee_user_id=request.user
        ).delete()
    messages.success(request, _("Resignation letter deleted"))
    if request.META.get("HTTP_REFERER") and request.META.get("HTTP_REFERER").endswith(
        "employee-profile/"
    ):
        return redirect("/employee/employee-profile/")
    if request.headers.get("HX-Request"):
        return resignation_list_swap_response(request)
    return redirect("resignation-request-view")


@login_required
@hx_request_required
@own_write_rule("own resignation letter")
def create_resignation_request(request):
    """
    This method is used to render form to create resignation requests
    """
    Selected_company = request.session.get("selected_company")
    company_id = None
    if Selected_company and Selected_company != "all":
        company_id = Selected_company
        general_setting = OffboardingGeneralSetting.objects.filter(
            company_id=company_id
        ).first()
    else:
        general_setting = OffboardingGeneralSetting.objects.filter(
            company_id__isnull=True
        ).first()
    feature_enabled = getattr(general_setting, "resignation_request", False)
    if not feature_enabled and not request.user.is_superuser:
        can_create = False
    else:
        can_create = (
            feature_enabled
            or request.user.is_superuser
            or request.user.has_perm("offboarding.add_resignationletter")
        )
    if not can_create:
        messages.info(request, _("Feature is not enabled on the settings"))
        return render(request, "decorator_404.html")
    instance_id = eval_validate(str(request.GET.get("instance_id")))
    instance = None
    if instance_id:
        instance = ResignationLetter.objects.get(id=instance_id)
        if instance.status == "rejected":
            messages.error(
                request,
                _(
                    "A rejected resignation letter cannot be modified. Only deletion is allowed."
                ),
            )
            return HorillaRedirect(request)
        if not (
            request.user.has_perm("offboarding.change_resignationletter")
            or instance.employee_id == request.user.employee_get
        ):
            return render(request, "no_perm.html")
    form = ResignationLetterForm(instance=instance)
    if request.method == "POST":
        form = ResignationLetterForm(request.POST, instance=instance)
        if form.is_valid():
            if form.save() is not None:
                messages.success(request, _("Resignation letter saved"))
            return HorillaRedirect(request)

    return render(request, "offboarding/resignation/form.html", {"form": form})


@require_POST
@login_required
@check_feature_enabled("resignation_request")
@permission_required("offboarding.change_resignationletter")
def update_status(request):
    """
    This method is used to update the status of resignation letter
    """
    ids = request_values(request).getlist("letter_ids")
    status = request_values(request).get("status")
    employee_id = request_values(request).get("employee_id")
    offboarding_id = request_values(request).get("offboarding_id")
    contract_notice_end_date = (
        get_horilla_model_class(app_label="payroll", model="contract")
        .objects.filter(employee_id=employee_id, contract_status="active")
        .first()
        if apps.is_installed("payroll")
        else None
    )

    if offboarding_id:
        offboarding = Offboarding.objects.get(id=offboarding_id)
        notice_period_starts = request_values(request).get("notice_period_starts")
        notice_period_ends = request_values(request).get("notice_period_ends", None)
        if notice_period_starts:
            notice_period_starts = datetime.strptime(
                notice_period_starts, "%Y-%m-%d"
            ).date()
        today = datetime.today()
        if notice_period_ends:
            notice_period_ends = datetime.strptime(
                notice_period_ends, "%Y-%m-%d"
            ).date()
        else:
            if contract_notice_end_date:
                notice_period_ends = notice_period_starts + timedelta(
                    days=contract_notice_end_date.notice_period_in_days
                )
            else:
                notice_period_ends = None

        if not notice_period_starts:
            notice_period_starts = today

    reject_reason = (request_values(request).get("reject_reason") or "").strip()
    if status == "rejected" and not reject_reason:
        messages.error(request, _("Please provide a reason for rejecting the request"))
        if request.headers.get("HX-Request"):
            return resignation_reload_script_response()
        return redirect(reverse("resignation-request-view"))

    letters = ResignationLetter.objects.filter(id__in=ids)
    # if use update method instead of save then save method will not trigger
    if status in ["approved", "rejected"]:
        for letter in letters:
            if letter.status == "rejected":
                messages.error(
                    request,
                    _(
                        "%(name)s's resignation letter is already rejected and cannot be modified."
                    )
                    % {"name": letter.employee_id.get_full_name()},
                )
                continue
            if letter.status in ("cancelled", "cancellation_requested"):
                messages.error(
                    request,
                    _(
                        "%(name)s's resignation letter is %(status)s and cannot be approved or rejected here."
                    )
                    % {
                        "name": letter.employee_id.get_full_name(),
                        "status": letter.get_status_display(),
                    },
                )
                continue
            letter.status = status
            if status == "rejected":
                letter.reject_reason = reject_reason
            letter.save()
            if status == "approved":
                letter.to_offboarding_employee(
                    offboarding, notice_period_starts, notice_period_ends
                )
            messages.success(
                request,
                _("Resignation request has been %(status)s")
                % {"status": letter.get_status_display()},
            )
            notify.send(
                request.user.employee_get,
                recipient=letter.employee_id.employee_user_id,
                verb=gettext_noop(
                    "Resignation request has been %(get_status_display)s"
                ),
                verb_params={"get_status_display": str(letter.get_status_display())},
                redirect="#",
                icon="information",
            )
    if request.headers.get("HX-Request"):
        return resignation_reload_script_response()
    return redirect(reverse("resignation-request-view"))


def _resignation_manager_recipient(letter):
    """User to notify about a cancellation request: the reporting manager."""
    manager = letter.employee_id.get_reporting_manager()
    return manager.employee_user_id if manager else None


def _resignation_cancel_denied(request, letter):
    """Message refusing this user a cancel/request-cancel action, or None."""
    if letter is None:
        return _("Resignation request not found.")
    if letter.employee_id.employee_user_id_id != request.user.id:
        return _("You can only cancel your own resignation request.")
    if letter.status == "cancellation_requested":
        return _("A cancellation request is already pending for this resignation.")
    if letter.status not in ("requested", "approved"):
        return _("You can't cancel a %(status)s resignation request.") % {
            "status": letter.get_status_display()
        }
    return None


@login_required
@hx_request_required
@check_feature_enabled("resignation_request")
@require_http_methods(["GET", "POST"])
@own_write_rule("own resignation letter")
def cancel_resignation_request(request, id):
    """
    Employee-initiated cancellation of their own resignation.

    "Requested": cancelled right away. "Approved": moves to "Cancellation
    Requested" and waits for a manager. GET renders the reason modal,
    POST (with a required reason) performs the action.
    """
    letter = ResignationLetter.objects.filter(id=id).first()
    denied = _resignation_cancel_denied(request, letter)
    if denied:
        messages.error(request, denied)
        return HorillaRedirect(request)
    direct = letter.status == "requested"
    form = ResignationCancelForm(request.POST or None)
    if request.method == "GET" or not form.is_valid():
        return render(
            request,
            "offboarding/resignation/cancel_form.html",
            {
                "form": form,
                "letter": letter,
                "title": _("Cancel Request") if direct else _("Request Cancellation"),
            },
        )
    reason = form.cleaned_data["cancel_reason"].strip()
    if direct:
        letter, error = cancel_resignation(id, reason)
    else:
        letter, error = request_resignation_cancellation(id, reason)
    if error:
        messages.error(request, error)
        return HorillaRedirect(request)
    if direct:
        messages.success(request, _("Resignation request cancelled"))
    else:
        messages.success(request, _("Resignation cancellation requested"))
        recipient = _resignation_manager_recipient(letter)
        if recipient:
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=recipient,
                    verb=gettext_noop(
                        "%(employee)s has requested to cancel an approved resignation."
                    ),
                    verb_params={"employee": str(letter.employee_id)},
                    icon="information",
                    redirect=reverse("resignation-request-view")
                    + "?status=cancellation_requested",
                )
    return HorillaRedirect(request)


@login_required
@hx_request_required
@check_feature_enabled("resignation_request")
@permission_required("offboarding.change_resignationletter")
@require_http_methods(["POST"])
def decide_resignation_cancellation_request(request, id, action):
    """
    Manager approves or rejects a pending cancellation request (POST only,
    after the SweetAlert confirmation).
    """
    if action not in ("approve", "reject"):
        return HttpResponse(status=404)
    approve = action == "approve"
    letter = ResignationLetter.objects.filter(id=id).first()
    if letter is None:
        messages.error(request, _("Resignation request not found."))
        return HorillaRedirect(request)
    if (
        not request.user.is_superuser
        and letter.employee_id.employee_user_id_id == request.user.id
    ):
        messages.error(
            request,
            _("You cannot decide on the cancellation of your own resignation."),
        )
        return HorillaRedirect(request)
    if letter.status != "cancellation_requested":
        messages.error(
            request, _("This resignation request has no pending cancellation request.")
        )
        return HorillaRedirect(request)
    letter, error = decide_resignation_cancellation(id, approve)
    if error:
        messages.error(request, error)
        return HorillaRedirect(request)
    if approve:
        messages.success(
            request,
            _(
                "Resignation cancellation approved. %(name)s was removed from offboarding."
            )
            % {"name": letter.employee_id.get_full_name()},
        )
    else:
        messages.success(request, _("Resignation cancellation rejected"))
    with contextlib.suppress(Exception):
        notify.send(
            request.user.employee_get,
            recipient=letter.employee_id.employee_user_id,
            verb=(
                gettext_noop("Your resignation cancellation request has been approved.")
                if approve
                else gettext_noop(
                    "Your resignation cancellation request has been rejected."
                )
            ),
            icon="information",
            redirect="#",
        )
    return HorillaRedirect(request)


@require_POST
@login_required
@hx_request_required
@permission_required("offboarding.add_offboardinggeneralsetting")
def enable_resignation_request(request):
    """
    Enable disable resignation letter feature
    """
    selected_company = request.session.get("selected_company")

    if selected_company and selected_company != "all":
        resignation_request_feature = OffboardingGeneralSetting.objects.filter(
            company_id=selected_company
        ).first()
        if not resignation_request_feature:
            resignation_request_feature = OffboardingGeneralSetting(
                company_id_id=selected_company
            )
    else:
        resignation_request_feature = OffboardingGeneralSetting.objects.first()
        if not resignation_request_feature:
            resignation_request_feature = OffboardingGeneralSetting()

    resignation_request_feature.resignation_request = (
        "resignation_request" in request_values(request).keys()
    )
    resignation_request_feature.save()
    message_text = (
        "enabled" if resignation_request_feature.resignation_request else "disabled"
    )
    messages.success(
        request,
        _("Resignation Request setting has been {} successfully.").format(message_text),
    )
    if request.META.get("HTTP_HX_REQUEST"):
        return HttpResponse(
            """
                            <span hx-trigger="load"
                            hx-get="/"
                            hx-swap="outerHTML"
                            hx-select="#offboardingGenericNav"
                            hx-target="#offboardingGenericNav">
                            </span>
                            <script>
                                // "Resignation Letters" in the sidebar depends on this setting
                                if (window.refreshSidebarMenus) window.refreshSidebarMenus();
                            </script>
                            """
        )
    return redirect(general_settings)


@login_required
def offboarding_rules_settings_view(request):
    """
    Merged "Offboarding Rules" settings page that groups the Resignation
    Request toggle and the Notice Period setting under a single header. Each
    section reuses its existing toggle/save endpoint; the current state is
    provided by the global context processors (enabled_resignation_request and
    get_initial_notice_period).
    """
    return render(request, "offboarding/settings/offboarding_rules.html")


@login_required
@hx_request_required
@permission_required("offboarding.add_offboardingemployee")
def get_notice_period(request):
    """
    This method is used to get initial details for notice period
    """
    employee_id = request.GET.get("employee_id")
    if apps.is_installed("payroll"):
        Contract = get_horilla_model_class(app_label="payroll", model="contract")
        employee_contract = (
            (
                Contract.objects.order_by("-id")
                .filter(employee_id__id=employee_id)
                .first()
            )
            if Contract.objects.filter(
                employee_id__id=employee_id, contract_status="active"
            ).first()
            else Contract.objects.filter(
                employee_id__id=employee_id, contract_status="active"
            ).first()
        )
    else:
        employee_contract = None

    response = {
        "notice_period": intial_notice_period(request)["get_initial_notice_period"],
        "unit": "month",
        "notice_period_starts": str(datetime.today().date()),
    }
    if employee_contract:
        response["notice_period"] = employee_contract.notice_period_in_days
    return JsonResponse(response)


@login_required
@hx_request_required
def get_notice_period_end_date(request):
    """
    Calculates and returns the end date of the notice period based on the provided start date.
    """
    start_date = request.GET.get("start_date")
    try:
        start_date = datetime.strptime(start_date, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        start_date = datetime.today().date()
    notice_period = intial_notice_period(request)["get_initial_notice_period"]
    end_date = start_date + timedelta(days=notice_period)
    response = {
        "end_date": end_date,
    }
    return JsonResponse(response)


@login_required
@any_manager_can_enter(
    perm=[
        "offboarding.view_offboarding",
        "offboarding.view_offboardingtask",
        "offboarding.view_offboardingemployee",
    ]
)
def offboarding_dashboard(request):
    """
    This method is used to render the offboarding dashboard page.
    """

    onboarding_employees = []
    if apps.is_installed("recruitment"):
        Candidate = get_horilla_model_class("recruitment", "candidate")
        onboarding_employees = Candidate.objects.filter(
            onboarding_stage__isnull=False, converted_employee_id__isnull=True
        )

    employees = Employee.objects.entire()
    offboarding_employees = OffboardingEmployee.objects.entire()
    archived_employees = offboarding_employees.filter(stage_id__type="archived")
    resigning_employees = employees.filter(resignationletter__isnull=False).exclude(
        offboardingemployee__stage_id__type="archived"
    )

    exit_ratio = (
        (archived_employees.count() / employees.count()) if employees.count() > 0 else 0
    )

    context = {
        "exit_ratio": round(exit_ratio, 4),
        "employees": employees,
        "archived_employees": archived_employees,
        "resigning_employees": resigning_employees,
        "onboarding_employees": len(onboarding_employees),
    }
    return render(request, "offboarding/dashboard/dashboard.html", context)


@login_required
@hx_request_required
@any_manager_can_enter(
    ["offboarding.view_offboarding", "offboarding.view_offboardingtask"]
)
def dashboard_task_table(request):
    """
    This method is used to render the employee task table page in the dashboard.
    """

    employees = visible_offboarding_employees(
        request.user, OffboardingEmployee.objects.all()
    )
    return render(
        request,
        "offboarding/dashboard/employee_task_table.html",
        {
            "employees": employees,
        },
    )


if apps.is_installed("asset"):

    @login_required
    @hx_request_required
    @any_manager_can_enter(["offboarding.view_offboarding"])
    def dashboard_asset_table(request):
        """
        This method is used to render the employee assets table page in the dashboard.
        """
        AssetAssignment = get_horilla_model_class(
            app_label="asset", model="assetassignment"
        )

        offboarding_employees = visible_offboarding_employees(
            request.user, OffboardingEmployee.objects.all()
        ).values("employee_id")
        assets = AssetAssignment.objects.filter(
            return_status__isnull=True,
            assigned_to_employee_id__in=offboarding_employees,
        )
        return render(
            request,
            "offboarding/dashboard/asset_returned_table.html",
            {"assets": assets},
        )


if apps.is_installed("pms"):

    @login_required
    @hx_request_required
    @any_manager_can_enter("offboarding.view_offboarding")
    def dashboard_feedback_table(request):
        """
        This method is used to render the employee assets table page in the dashboard.
        """

        Feedback = get_horilla_model_class(app_label="pms", model="feedback")

        offboarding_employees = visible_offboarding_employees(
            request.user, OffboardingEmployee.objects.all()
        )
        feedbacks = Feedback.objects.filter(
            employee_id__in=offboarding_employees.values("employee_id")
        ).exclude(status="Closed")
        return render(
            request,
            "offboarding/dashboard/employee_feedback_table.html",
            {"feedbacks": feedbacks},
        )


@login_required
@any_manager_can_enter("offboarding.view_offboarding")
def department_job_postion_chart(request):
    """
    This method is used to render the department - job position chart.
    """

    departments = Department.objects.all()
    offboarding_employees = visible_offboarding_employees(
        request.user, OffboardingEmployee.objects.all()
    )

    selected_departments = [
        dept
        for dept in departments
        if offboarding_employees.filter(
            employee_id__employee_work_info__department_id=dept.id
        ).exists()
    ]

    job_positions = JobPosition.objects.filter(
        id__in=offboarding_employees.values(
            "employee_id__employee_work_info__job_position_id"
        ).distinct()
    )

    labels = [dept.department for dept in selected_departments]

    datasets = []
    for job in job_positions:
        job_dept = job.department_id
        if job_dept not in selected_departments:
            continue

        data = [0] * len(selected_departments)
        dept_index = labels.index(job_dept.department)

        count = offboarding_employees.filter(
            employee_id__employee_work_info__job_position_id=job.id
        ).count()
        data[dept_index] = count

        datasets.append(
            {
                "label": f"{job.job_position} ({job_dept.department})",
                "data": data,
                "backgroundColor": f"hsl({hash(job.job_position) % 360}, 70%, 50%, 0.6)",
            }
        )

    return JsonResponse({"labels": labels, "datasets": datasets})


def _can_access_resignation_comments(request, letter):
    """
    Who may read/write comments on a resignation letter: the employee who
    filed it, their reporting manager, or HR with change permission.
    """
    if request.user.has_perm("offboarding.change_resignationletter"):
        return True
    try:
        employee = request.user.employee_get
    except Exception:
        return False
    if letter.employee_id_id == employee.id:
        return True
    work_info = getattr(letter.employee_id, "employee_work_info", None)
    return bool(work_info and work_info.reporting_manager_id_id == employee.id)


@login_required
@hx_request_required
def view_resignation_comment(request, letter_id):
    """
    Show the comments of a resignation letter in the activity sidebar
    (also receives attachments added to an existing comment).
    """
    letter = ResignationLetter.objects.filter(id=letter_id).first()
    if not letter or not _can_access_resignation_comments(request, letter):
        return HttpResponse()
    if request.FILES:
        comment = ResignationComment.objects.filter(
            id=request.GET.get("comment_id"), request_id=letter
        ).first()
        if comment:
            comment.files.add(
                *[
                    ResignationFile.objects.create(file=file)
                    for file in request.FILES.getlist("files")
                ]
            )
    comments = ResignationComment.objects.filter(request_id=letter).order_by(
        "-created_at"
    )
    return render(
        request,
        "offboarding/resignation_comment.html",
        {"comments": comments, "request_id": letter_id, "req": letter},
    )


@login_required
@hx_request_required
@own_write_rule("comment on a letter the caller may open")
def create_resignation_comment(request, letter_id):
    """
    Add a comment to a resignation letter and notify the other party
    """
    from offboarding.forms import ResignationCommentForm

    letter = ResignationLetter.objects.filter(id=letter_id).first()
    if not letter or not _can_access_resignation_comments(request, letter):
        return HttpResponse()
    emp = request.user.employee_get
    form = ResignationCommentForm()
    if request.method == "POST":
        form = ResignationCommentForm(request.POST)
        if form.is_valid():
            form.instance.employee_id = emp
            form.instance.request_id = letter
            form.save()
            messages.success(request, _("Comment added successfully!"))

            owner = letter.employee_id
            work_info = getattr(owner, "employee_work_info", None)
            manager = work_info.reporting_manager_id if work_info else None
            recipients = []
            if emp.id == owner.id:
                if manager:
                    recipients = [manager.employee_user_id]
            elif manager and emp.id == manager.id:
                recipients = [owner.employee_user_id]
            else:
                recipients = [owner.employee_user_id]
                if manager:
                    recipients.append(manager.employee_user_id)
            for rec in recipients:
                if rec is None:
                    continue
                if rec == owner.employee_user_id and emp.id != owner.id:
                    verb = gettext_noop(
                        "Your resignation letter has received a comment."
                    )
                    verb_params = {}
                else:
                    verb = gettext_noop(
                        "%(employee)s's resignation letter has received a comment."
                    )
                    verb_params = {"employee": str(owner)}
                notify.send(
                    emp,
                    recipient=rec,
                    verb=verb,
                    verb_params=verb_params,
                    redirect=reverse("resignation-request-view"),
                    icon="chatbox-ellipses",
                )
            comments = ResignationComment.objects.filter(request_id=letter).order_by(
                "-created_at"
            )
            return render(
                request,
                "offboarding/resignation_comment.html",
                {"comments": comments, "request_id": letter_id, "req": letter},
            )
    return render(
        request,
        "offboarding/resignation_comment.html",
        {"form": form, "request_id": letter_id, "req": letter},
    )


@require_POST
@login_required
@hx_request_required
def delete_resignation_comment(request, comment_id):
    """
    Delete a resignation letter comment (its author, or HR with change permission).
    Re-renders the comments sidebar in place so it stays open (a redirect would
    reload the page and close it).
    """
    comment = ResignationComment.objects.filter(id=comment_id).first()
    if not comment:
        return HttpResponse()
    letter = comment.request_id
    if not _can_access_resignation_comments(request, letter):
        return HttpResponse()
    if comment.employee_id != request.user.employee_get and not request.user.has_perm(
        "offboarding.change_resignationletter"
    ):
        messages.error(request, _("You don't have permission to delete this comment."))
    else:
        comment.delete()
        messages.success(request, _("Comment deleted successfully!"))
    comments = ResignationComment.objects.filter(request_id=letter).order_by(
        "-created_at"
    )
    return render(
        request,
        "offboarding/resignation_comment.html",
        {"comments": comments, "request_id": letter.id, "req": letter},
    )


@require_POST
@login_required
@hx_request_required
def delete_resignation_comment_file(request):
    """
    Delete an attachment of a resignation letter comment. Returns an empty 200 so
    the caller can drop just that attachment (hx-swap="delete") and the comments
    sidebar stays open.
    """
    ids = request_values(request).getlist("ids")
    files = ResignationFile.objects.filter(id__in=ids)
    if not request.user.has_perm("offboarding.change_resignationletter"):
        files = files.filter(resignationcomment__employee_id=request.user.employee_get)
    files.delete()
    return HttpResponse()
