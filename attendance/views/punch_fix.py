"""
Punch fix requests: an employee draws the correction in the timeline editor and sends it as a request; a manager or
admin reviews the list of changes and approves or rejects it. Nothing touches the punches until it is approved.
"""

import json
from datetime import datetime, timedelta

from django.contrib import messages
from django.db import transaction
from django.http import (
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone as django_timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods

from attendance.methods.punch_fix_summary import day_punches, summarize
from attendance.models import Attendance, PunchFixRequest, PunchLog
from base.methods import filtersubordinates
from horilla.company_scope import (
    holds_permission_on,
    joined_rows,
    rows_or_own,
    rows_with_permission,
)
from horilla.decorators import login_required
from horilla.own_request import OWN_REQUEST, decide
from notifications.signals import notify

MAX_CHANGES = 60
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"
CLOSE = "<script>$('#genericModal').removeClass('oh-modal--show'); $('.reload-record').click(); $('#reloadMessagesButton').click();</script>"


def can_review(user, employee):
    """
    Who may settle the punches of ``employee``: whoever may change attendance in the company of the employee, and
    the reporting manager; nobody their own. A superuser may, and a decision on the own request is recorded.
    """
    if user.is_superuser:
        return True
    me = getattr(user, "employee_get", None)
    if me is None or me.pk == employee.pk:
        return False
    if holds_permission_on(user, "attendance.change_attendance", employee):
        return True
    work_info = getattr(employee, "employee_work_info", None)
    return getattr(work_info, "reporting_manager_id_id", None) == me.pk


def target_employee(request):
    """Whom a request is made for: the user, or someone they may answer for (``employee`` in the address or form)."""
    from employee.models import Employee

    me = request.user.employee_get
    raw = request.GET.get("employee") or request.POST.get("employee")
    if not raw or str(raw) == str(me.pk):
        return me
    other = Employee.objects.filter(
        pk=raw if str(raw).isdecimal() and len(str(raw)) < 10 else 0
    ).first()
    return other if other is not None and can_review(request.user, other) else me


def requests_visible_to(request):
    """The requests a user may see: their own, their team's, and everyone's for an admin."""
    queryset = PunchFixRequest.objects.all()
    own = queryset.filter(employee_id__employee_user_id=request.user)
    team = filtersubordinates(request, queryset, "attendance.view_attendance")
    return rows_or_own(
        request.user,
        queryset,
        (own | team).distinct(),
        "attendance.change_attendance",
    )


def still_waiting(fix):
    """
    The request read again under a lock, or None when somebody answered it meanwhile. Call it in the transaction
    that saves the answer, so that a request is answered once.
    """
    return (
        PunchFixRequest._base_manager.select_for_update()
        .filter(pk=fix.pk, status=PunchFixRequest.REQUESTED)
        .order_by("pk")
        .first()
    )


@transaction.atomic
def change_waiting(fix, **values):
    """Save ``values`` on a request while it waits; False when it was answered meanwhile."""
    if still_waiting(fix) is None:
        return False
    for name, value in values.items():
        setattr(fix, name, value)
    fix.save(update_fields=list(values))
    return True


@transaction.atomic
def reject(user, fix, note):
    """Reject a waiting request with a note; False when it was answered meanwhile."""
    if still_waiting(fix) is None or not decide(
        user, fix, "punch fix request rejected"
    ):
        return False
    return change_waiting(
        fix,
        status=PunchFixRequest.REJECTED,
        reviewed_by=user.employee_get,
        reviewed_at=django_timezone.now(),
        review_note=note,
    )


def _moment(text):
    value = datetime.strptime(text, TIME_FORMAT)
    return value


def _stamp(moment):
    return django_timezone.localtime(moment).strftime(TIME_FORMAT)


def _editable(employee, day):
    """The punches a request for ``day`` may change: those of that attendance day, and those made on that date."""
    return set(day_punches(employee, day).values_list("pk", flat=True)) | set(
        PunchLog.objects.filter(employee_id=employee, punch_time__date=day).values_list(
            "pk", flat=True
        )
    )


def _check_shape(ops):
    """Raises ValueError unless the edits are a list of objects."""
    if not isinstance(ops, list) or not all(isinstance(op, dict) for op in ops):
        raise ValueError


def _other_locked_days(employee, ops, day):
    """
    The approved days besides ``day`` whose punches these edits change or add to. A punch handed from one day to
    another is left out: the reviewer sees both days of it, and both are settled again.
    """
    from attendance.views.views import locked_days_of

    edits = [o for o in ops if o.get("op") != "assign"]
    return locked_days_of(employee, edits) - {day}


def build_changes(employee, ops, day):
    """
    The edits staged in the editor, checked and written down with what each punch was at the time, so the
    reviewer sees before and after. Raises ValueError for anything that is not an edit of this employee's punches
    of ``day``: a request says which day it is for, and the reviewer decides on that day.
    """
    _check_shape(ops)
    if not ops or len(ops) > MAX_CHANGES:
        raise ValueError
    ids = [int(o["id"]) for o in ops if o.get("id")]
    existing = {
        p.pk: p for p in PunchLog.objects.filter(pk__in=ids, employee_id=employee)
    }
    editable = _editable(employee, day)
    if _other_locked_days(employee, ops, day):
        raise ValueError  # an approved day is corrected by a request of its own

    def near(moment):
        return abs((moment.date() - day).days) <= 1

    now = django_timezone.localtime().replace(tzinfo=None)
    changes = []
    for op in ops:
        kind = op.get("op")
        if kind not in {"add", "update", "delete", "assign"}:
            raise ValueError
        if kind == "add":
            code, when = int(op["code"]), _moment(op["time"])
            if code not in (PunchLog.IN, PunchLog.OUT) or when > now or not near(when):
                raise ValueError
            changes.append(
                {"op": "add", "code": code, "time": when.strftime(TIME_FORMAT)}
            )
            continue
        punch = existing.get(int(op.get("id") or 0))
        if punch is None:
            raise ValueError
        change = {
            "op": kind,
            "id": punch.pk,
            "old_code": punch.punch_code,
            "old_time": _stamp(punch.punch_time),
        }
        if kind != "assign" and punch.pk not in editable:
            raise ValueError
        if kind == "update":
            code, when = int(op["code"]), _moment(op["time"])
            if code not in (PunchLog.IN, PunchLog.OUT) or when > now or not near(when):
                raise ValueError
            change.update(code=code, time=when.strftime(TIME_FORMAT))
        elif kind == "assign":
            target = (
                datetime.strptime(op["day"], "%Y-%m-%d").date()
                if op.get("day")
                else None
            )
            made = django_timezone.localtime(punch.punch_time).date()
            if target and abs((target - made).days) > 1:
                raise ValueError
            # a punch of this day goes to a day beside it, or one of a day beside it comes to this day
            if punch.pk not in editable and target != day:
                raise ValueError
            change["day"] = target.isoformat() if target else ""
        changes.append(change)
    return changes


def describe(changes):
    """The changes as rows for a person: what it is, what it was, what it becomes."""
    names = {PunchLog.IN: _("Check In"), PunchLog.OUT: _("Check Out")}

    def show(code, text):
        return f"{names.get(code, '')} {datetime.strptime(text, TIME_FORMAT).strftime('%b %d %Y, %I:%M:%S %p')}"

    rows = []
    for change in changes:
        kind = change.get("op")
        before = (
            show(change["old_code"], change["old_time"])
            if change.get("old_time")
            else "-"
        )
        if kind == "add":
            rows.append((_("Add"), "-", show(change["code"], change["time"])))
        elif kind == "update":
            rows.append((_("Change"), before, show(change["code"], change["time"])))
        elif kind == "delete":
            rows.append((_("Remove"), before, "-"))
        else:
            rows.append(
                (_("Move To Day"), before, change.get("day") or _("Its Own Day"))
            )
    return rows


def _notify(request, recipient, verb, params, redirect):
    if recipient is None:
        return
    try:
        notify.send(
            request.user,
            recipient=recipient,
            verb=verb,
            verb_params=params,
            redirect=redirect,
            icon="create-outline",
        )
    except Exception:  # a notification must not undo the request
        pass


def _reviewers(employee):
    work_info = getattr(employee, "employee_work_info", None)
    manager = getattr(work_info, "reporting_manager_id", None)
    return getattr(manager, "employee_user_id", None)


@login_required
@require_http_methods(["GET", "POST"])
def punch_fix_request(request):
    """
    The employee's own timeline editor, in request mode: GET shows the day (``?date=``, today by default) and POST
    sends the edits made on it, with the reason, as a request to the manager.
    """
    from attendance.views.views import _punch_timeline

    employee = target_employee(request)
    if request.method == "GET":
        try:
            day = datetime.strptime(request.GET.get("date", ""), "%Y-%m-%d").date()
        except ValueError:
            day = django_timezone.localdate()
        day = min(day, django_timezone.localdate())
        span = multi_range(request)
        if span and day not in span:
            day = span[0]
        waiting = (
            None
            if span
            else PunchFixRequest.objects.filter(
                employee_id=employee, day=day, status=PunchFixRequest.REQUESTED
            ).first()
        )  # one request is active for a day, so it is opened for editing
        if waiting is not None:
            return _punch_timeline(
                request, employee, day, 0, request_mode=True, fix=waiting
            )
        return _punch_timeline(request, employee, day, 0, request_mode=True)
    if request.POST.get("days"):
        reason = (request.POST.get("reason") or "").strip()[:1000]
        if not reason:
            messages.error(request, _("Give A Reason For The Request."))
            return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
        return _submit_many(
            request, employee, reason, bool(request.POST.get("override"))
        )
    if request.POST.get("action") == "direct":
        return _save_direct(request, employee)
    try:
        ops = json.loads(request.POST.get("ops", "[]"))
        day = datetime.strptime(request.POST.get("day", ""), "%Y-%m-%d").date()
        changes = build_changes(employee, ops, day)
    except (ValueError, KeyError, TypeError):
        messages.error(request, _("The Changes Could Not Be Read, Try Again."))
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
    reason = (request.POST.get("reason") or "").strip()[:1000]
    if not reason:
        messages.error(request, _("Give A Reason For The Request."))
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
    if summarize(employee, day, changes)["conflicts"]:
        messages.error(
            request,
            _("The Punches Still Conflict, Resolve Them Before Sending The Request."),
        )
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
    with transaction.atomic():
        PunchFixRequest.objects.filter(
            employee_id=employee, day=day, status=PunchFixRequest.REQUESTED
        ).update(
            status=PunchFixRequest.CANCELLED,
            review_note=_("Replaced By A Newer Request"),
        )
        fix = PunchFixRequest.objects.create(
            employee_id=employee, day=day, reason=reason, changes=changes
        )
    _notify(
        request,
        _reviewers(employee),
        gettext_noop("%(employee_name)s has asked to fix the punches of %(day)s"),
        {"employee_name": str(employee.get_full_name()), "day": str(day)},
        reverse("attendance-activity-view") + "?tab=fix",
    )
    messages.success(request, _("Your Request Was Sent For Approval."))
    return HttpResponse(CLOSE)


def _refuse_edits(request, text):
    """Show why the edits were not saved; the editor stays open with them."""
    messages.error(request, text)
    response = HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
    response["HX-Reswap"] = "beforeend"
    return response


def _save_direct(request, employee):
    """
    Save the edits of the request editor straight to the punches, for whoever may answer for the employee (the
    same people who approve a request). The day is paired again and, when it was approved, stays locked; any other
    approved day is left to a request of its own. A request that waits for the day is answered first.
    """
    from attendance.methods import decisions
    from attendance.methods.bulk_resolve import _hold
    from attendance.methods.punch_pairing import pair_employee
    from attendance.views.views import LockedDay, _apply_punch_batch

    if not can_review(request.user, employee):
        return HttpResponseForbidden()
    try:
        ops = json.loads(request.POST.get("ops", "[]"))
        day = datetime.strptime(request.POST.get("day", ""), "%Y-%m-%d").date()
        build_changes(employee, ops, day)  # the edits are of this employee and day
    except (ValueError, KeyError, TypeError):
        return _refuse_edits(request, _("The Changes Could Not Be Read, Try Again."))
    if summarize(employee, day, ops)["conflicts"]:
        return _refuse_edits(
            request, _("The Punches Still Conflict, Resolve Them Before Saving.")
        )
    given = [
        datetime.strptime(o["day"], "%Y-%m-%d").date()
        for o in ops
        if o.get("op") == "assign" and o.get("day")
    ]
    try:
        with transaction.atomic():
            _hold(employee)
            if PunchFixRequest._base_manager.filter(
                employee_id=employee, day=day, status=PunchFixRequest.REQUESTED
            ).exists():
                return _refuse_edits(
                    request,
                    _("A Fix Request For This Day Is Still Waiting, Answer It First."),
                )
            records = list(
                Attendance._base_manager.select_for_update()
                .filter(employee_id=employee, attendance_date__in=[day, *given])
                .order_by("pk")
            )
            if any(record.is_validate_request for record in records):
                # its hours are typed in: the punches would change under the request
                return _refuse_edits(
                    request,
                    _(
                        "An Attendance Request For This Day Is Still Waiting, Answer It First."
                    ),
                )
            locked = any(
                record.punch_locked and record.attendance_date == day
                for record in records
            )
            decisions.regularise(request.user, employee)
            applied = _apply_punch_batch(
                request, employee, ops, trusted=True, reopen={day}
            )
            reach = min([day - timedelta(days=1)] + given)
            pair_employee(
                employee,
                since=django_timezone.make_aware(
                    datetime.combine(reach, datetime.min.time())
                ),
                attendance=True,
                override={day} if locked else (),
            )
            settled = Attendance.objects.filter(
                employee_id=employee, attendance_date=day
            )
            if not locked:
                settled = settled.filter(attendance_validated=True)
            settled.update(punch_locked=True)  # kept from the devices from now on
    except PermissionError:
        return _refuse_edits(
            request, _("You Don't Have Permission To Remove These Punches.")
        )
    except decisions.Refused as refused:
        return _refuse_edits(request, refused.message)
    except LockedDay:
        return _refuse_edits(
            request,
            _("The Day Beside It Is Approved, Corrections Go Through A Fix Request."),
        )
    except (ValueError, KeyError, TypeError):
        return _refuse_edits(request, _("Enter A Valid Punch And Time."))
    messages.success(request, _("{n} Changes Saved.").format(n=applied))
    return HttpResponse(CLOSE)


def multi_range(request):
    """The days of a multi-date request (``from`` and ``till`` in the address), up to 31 past days; None for one day."""
    try:
        first = datetime.strptime(request.GET.get("from", ""), "%Y-%m-%d").date()
        last = datetime.strptime(request.GET.get("till", ""), "%Y-%m-%d").date()
    except ValueError:
        return None
    last = min(last, django_timezone.localdate())
    if last < first:
        return None
    last = min(last, first + timedelta(days=30))
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def read_span(values):
    """The days of a multi-date request as dates, at most 31; raises ValueError for anything else."""
    days = sorted({datetime.strptime(v, "%Y-%m-%d").date() for v in values})
    if len(days) > 31:
        raise ValueError
    return days


def _copied_punches(edit):
    """What a day edited for all hands to the other days: the punches it ends with when the app sends them, else the ones it added."""
    if isinstance(edit.get("final"), list):
        return [(int(p["code"]), p["time"]) for p in edit["final"]]
    return [(o["code"], o["time"]) for o in edit.get("ops", []) if o.get("op") == "add"]


def _has_copy(edit):
    """Whether an edit has punches to hand to the other days."""
    try:
        return bool(_copied_punches(edit))
    except (ValueError, KeyError, TypeError):
        return False


def submit_many(request, employee, reason, edits, override=False, span=()):
    """
    One request for each day of a multi-date request. ``edits`` maps each day to what was edited on it and whether
    it was meant for every day: a day edited for itself keeps its own edits, a day left alone takes the punches the
    day last edited for all ends with (``final``; without it, the punches that edit added). ``span`` lists every
    day of the range, so a day nobody opened still takes the copy. Returns the days done, the days skipped for a
    conflict and the days kept for punches of their own.
    """
    edits = dict(edits)
    for day in span:
        edits.setdefault(day, {"ops": []})
    sources = sorted(
        (v for v in edits.values() if v.get("all") and _has_copy(v)),
        key=lambda v: v.get("at", 0),
    )
    source_day = None
    for day, v in edits.items():
        if sources and v is sources[-1]:
            source_day = day
    done, skipped, kept = [], [], []
    for day in sorted(edits):
        ops = list(edits[day].get("ops") or [])
        if not ops and source_day and day != source_day:
            shift = day - source_day
            own = list(
                PunchLog.objects.filter(
                    employee_id=employee, punch_time__date=day
                ).values_list("pk", flat=True)
            )
            if own and not override:
                kept.append(
                    day
                )  # a day with punches of its own is left alone unless the copy may replace them
                continue
            try:
                ops = [{"op": "delete", "id": pk} for pk in own] + [
                    {
                        "op": "add",
                        "code": code,
                        "time": (_moment(moment) + shift).strftime(TIME_FORMAT),
                    }
                    for code, moment in _copied_punches(edits[source_day])
                ]
            except (ValueError, KeyError, TypeError):
                skipped.append(day)
                continue
        if not ops:
            continue
        try:
            changes = build_changes(employee, ops, day)
            clash = summarize(employee, day, changes)["conflicts"]
        except (ValueError, KeyError, TypeError):
            changes, clash = None, True
        if clash:
            skipped.append(day)
            continue
        with transaction.atomic():
            PunchFixRequest.objects.filter(
                employee_id=employee, day=day, status=PunchFixRequest.REQUESTED
            ).update(
                status=PunchFixRequest.CANCELLED,
                review_note=_("Replaced By A Newer Request"),
            )
            PunchFixRequest.objects.create(
                employee_id=employee, day=day, reason=reason, changes=changes
            )
        done.append(day)
    if done:
        _notify(
            request,
            _reviewers(employee),
            gettext_noop("%(employee_name)s has asked to fix the punches of %(day)s"),
            {
                "employee_name": str(employee.get_full_name()),
                "day": f"{done[0]} - {done[-1]}",
            },
            reverse("attendance-activity-view") + "?tab=fix",
        )
    return done, skipped, kept


def _submit_many(request, employee, reason, override=False):
    """The multi-date request of the editor: reads the form, sends the requests and answers with the message."""
    try:
        sent = json.loads(request.POST.get("days", "{}"))
        edits = {datetime.strptime(k, "%Y-%m-%d").date(): v for k, v in sent.items()}
        span = read_span(json.loads(request.POST.get("span", "[]")))
        if not (edits or span) or len(edits) > 31:
            raise ValueError
        _check_shape(list(edits.values()))
    except (ValueError, TypeError, AttributeError):
        messages.error(request, _("The Changes Could Not Be Read, Try Again."))
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
    done, skipped, kept = submit_many(request, employee, reason, edits, override, span)
    if done:
        messages.success(
            request,
            _("%(count)s Requests Were Sent For Approval.") % {"count": len(done)},
        )
    if skipped:
        messages.warning(
            request,
            _("Skipped Days With Conflicting Punches: %(days)s")
            % {"days": ", ".join(d.strftime("%d %b") for d in skipped)},
        )
    if kept:
        messages.info(
            request,
            _("Days With Punches Of Their Own Were Left As They Are: %(days)s")
            % {"days": ", ".join(d.strftime("%d %b") for d in kept)},
        )
    if not done:
        messages.error(
            request, _("Nothing Was Sent, Add Punches Or Resolve The Conflicts.")
        )
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
    return HttpResponse(CLOSE)


@login_required
@require_http_methods(["GET"])
def punch_fix_days(request):
    """The day ribbon of the employee's own editor."""
    from attendance.views.views import _day_ribbon

    employee = request.user.employee_get
    try:
        end = datetime.strptime(request.GET.get("end", ""), "%Y-%m-%d").date()
        current = datetime.strptime(request.GET.get("current", ""), "%Y-%m-%d").date()
    except ValueError:
        return HttpResponseBadRequest()
    from attendance.views.views import request_day_link

    return JsonResponse(
        _day_ribbon(
            employee,
            min(end, django_timezone.localdate()),
            current,
            link=request_day_link,
        )
    )


@login_required
@require_http_methods(["GET"])
def punch_fix_for_attendance(request, pk):
    """Edit of an attendance row: your own opens the request editor on its day, someone else's the direct editor."""
    from attendance.models import Attendance
    from attendance.views.views import _punch_timeline, attendance_regularize

    attendance = get_object_or_404(Attendance, pk=pk)
    if attendance.employee_id.pk == request.user.employee_get.pk:
        return _punch_timeline(
            request,
            attendance.employee_id,
            attendance.attendance_date,
            0,
            request_mode=True,
        )
    return attendance_regularize(request, pk)


def _editor_ops(request):
    """The edits the editor sent, or None when it sent none (a request answered from the list keeps its own)."""
    raw = request.POST.get("ops")
    return None if raw is None else json.loads(raw)


def _changes_of(employee, ops, day):
    return build_changes(employee, ops, day) if ops else []


def _approve(request, fix, sent=None, note="", seen=None):
    """
    Approve a waiting request: the punches are saved as the reviewer left them (``sent``, or the requested changes),
    paired again with the attendance brought in line. Returns (done, text); a day left with a conflict is refused,
    and so is a request that is not the one the reviewer saw (``seen``, its version) any more, or one approved as it
    is without saying which version was seen.
    """
    from attendance.methods.punch_pairing import pair_employee
    from attendance.views.views import _apply_punch_batch, days_of
    from employee.models import Employee

    if sent is None and not seen:
        return False, _("This Request Was Changed Meanwhile, Open It Again.")
    employee = fix.employee_id
    keys = {"op", "id", "code", "time", "day"}
    ops = (
        sent
        if sent is not None
        else [{k: v for k, v in change.items() if k in keys} for change in fix.changes]
    )
    _check_shape(ops)
    if summarize(employee, fix.day, ops)["conflicts"]:
        return False, _("The Punches Still Conflict, Resolve Them Before Approving.")
    if _other_locked_days(employee, ops, fix.day):
        return False, _(
            "The Request Changes Another Day That Is Approved, Ask For A New One."
        )
    changes = (
        _changes_of(employee, ops, fix.day) if sent is not None else fix.changes
    )  # as they were before they are applied
    with transaction.atomic():
        waiting = still_waiting(fix)
        if waiting is None:
            return False, _("This Request Was Already Answered.")
        if waiting.changes != fix.changes or (seen and seen != waiting.version):
            return False, _("This Request Was Changed Meanwhile, Open It Again.")
        # with the employee locked first, as pairing does
        list(
            Employee._base_manager.select_for_update()
            .filter(pk=employee.pk)
            .order_by("pk")
            .values_list("pk")
        )
        named = [fix.day] + [
            datetime.strptime(o["day"], "%Y-%m-%d").date()
            for o in ops
            if o.get("op") == "assign" and o.get("day")
        ]
        if (
            Attendance._base_manager.select_for_update()
            .filter(
                employee_id=employee,
                attendance_date__in=named,
                is_validate_request=True,
            )
            .order_by("pk")
            .first()
        ):  # its hours are typed in and not looked at: they would be validated with the punches
            return False, _(
                "An Attendance Request For This Day Is Still Waiting, Answer It First."
            )
        if not decide(request.user, fix, "punch fix request approved"):
            return False, OWN_REQUEST
        taken = set(
            days_of(
                employee,
                PunchLog.objects.filter(
                    employee_id=employee,
                    pk__in=[int(o["id"]) for o in ops if o.get("op") == "assign"],
                ),
            ).values()
        )  # the days a punch is moved away from
        applied = _apply_punch_batch(
            request, employee, ops, trusted=True, approved=True, fix=fix
        )
        given = [
            datetime.strptime(o["day"], "%Y-%m-%d").date()
            for o in ops
            if o.get("op") == "assign" and o.get("day")
        ]
        reach = min([fix.day - timedelta(days=1)] + given)
        # an approved request is the one way into a locked day, and it locks the day again once it is applied;
        # the days it does not name stay as they were approved
        pair_employee(
            employee,
            since=django_timezone.make_aware(
                datetime.combine(reach, datetime.min.time())
            ),
            attendance=True,
            override={fix.day, *given, *taken},
        )
        settled = Attendance.objects.filter(
            employee_id=employee, attendance_date__in=[fix.day, *given]
        )
        settled.update(punch_locked=True)
        settled.filter(attendance_clock_out__isnull=False).update(
            attendance_validated=True
        )  # an approved request settles the day
        fix.status, fix.reviewed_by, fix.reviewed_at, fix.review_note, fix.changes = (
            PunchFixRequest.APPROVED,
            request.user.employee_get,
            django_timezone.now(),
            note,
            changes,
        )
        fix.save()
    _notify(
        request,
        employee.employee_user_id,
        gettext_noop("Your punch fix request for %(day)s was approved"),
        {"day": str(fix.day)},
        reverse("attendance-activity-view") + "?tab=fix",
    )
    skipped = len(ops) - applied
    if skipped:
        return True, _("Approved, {n} Of The Changes No Longer Applied.").format(
            n=skipped
        )
    return True, _("The Request Was Approved And The Punches Were Updated.")


@login_required
@require_http_methods(["POST"])
def punch_fix_bulk(request):
    """Approve the ticked requests as they were asked for; the ones that conflict, or that are not yours to answer, are left."""
    try:
        ids = [int(i) for i in json.loads(request.POST.get("ids", "[]"))]
        versions = json.loads(request.POST.get("versions") or "{}")
        if not isinstance(versions, dict):
            raise ValueError
    except (ValueError, TypeError):
        return HttpResponseBadRequest()
    done = left = 0
    for fix in (
        requests_visible_to(request)
        .filter(pk__in=ids, status=PunchFixRequest.REQUESTED)
        .select_related("employee_id")
    ):
        if not can_review(request.user, fix.employee_id):
            left += 1
            continue
        try:
            ok, _text = _approve(request, fix, seen=versions.get(str(fix.pk)))
        except (ValueError, KeyError, TypeError, PermissionError):
            ok = False
        done += ok
        left += not ok
    if done:
        messages.success(request, _("{n} Requests Approved.").format(n=done))
    if left:
        messages.warning(
            request,
            _(
                "{n} Requests Were Left. They Conflict, Were Not Shown To You Or Are Not Yours To Answer."
            ).format(n=left),
        )
    return HttpResponse(CLOSE)


@login_required
@require_http_methods(["GET", "POST"])
def punch_fix_review(request, pk):
    """
    A request opened in the timeline editor with its changes drawn on it. The reviewer may correct them there and
    approve (the punches are saved as they stand on the timeline) or reject with a note; the employee may edit it
    or cancel it while it waits. Once answered, it opens as a read-only summary.
    """
    from attendance.views.views import _punch_timeline

    fix = get_object_or_404(requests_visible_to(request), pk=pk)
    employee = fix.employee_id
    reviewer = can_review(request.user, employee)
    owner = employee.employee_user_id_id == request.user.pk
    waiting = fix.status == PunchFixRequest.REQUESTED
    if request.method == "GET":
        if waiting and reviewer:
            return _punch_timeline(
                request, employee, fix.day, 0, fix=fix, reviewer=True
            )
        if waiting and owner:
            return _punch_timeline(
                request, employee, fix.day, 0, request_mode=True, fix=fix
            )
        return render(
            request,
            "cbv/attendance_activity/punch_fix_review.html",
            {"fix": fix, "rows": describe(fix.changes)},
        )
    if not waiting:
        messages.error(request, _("This Request Was Already Answered."))
        return HttpResponse(CLOSE)
    action = request.POST.get("action")
    note = (request.POST.get("note") or "").strip()[:1000]
    redirect = reverse("attendance-activity-view") + "?tab=fix"
    if action in ("cancel", "update"):
        if not owner:
            return HttpResponseForbidden()
        if action == "cancel":
            if change_waiting(fix, status=PunchFixRequest.CANCELLED):
                messages.success(request, _("The Request Was Cancelled."))
            else:
                messages.error(request, _("This Request Was Already Answered."))
            return HttpResponse(CLOSE)
        reason = (request.POST.get("reason") or "").strip()[:1000]
        try:
            changes = build_changes(
                employee, json.loads(request.POST.get("ops", "[]")), fix.day
            )
        except (ValueError, KeyError, TypeError):
            messages.error(request, _("The Changes Could Not Be Read, Try Again."))
            return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
        if not reason:
            messages.error(request, _("Give A Reason For The Request."))
            return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
        if summarize(employee, fix.day, changes)["conflicts"]:
            messages.error(
                request,
                _(
                    "The Punches Still Conflict, Resolve Them Before Updating The Request."
                ),
            )
            return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
        if not change_waiting(fix, reason=reason, changes=changes):
            messages.error(request, _("This Request Was Already Answered."))
            return HttpResponse(CLOSE)
        _notify(
            request,
            _reviewers(employee),
            gettext_noop(
                "%(employee_name)s has changed the request to fix the punches of %(day)s"
            ),
            {"employee_name": str(employee.get_full_name()), "day": str(fix.day)},
            redirect,
        )
        messages.success(request, _("Your Request Was Updated."))
        return HttpResponse(CLOSE)
    if not reviewer:
        return HttpResponseForbidden()
    if action == "approve":
        try:
            sent = _editor_ops(request)
            ok, text = _approve(
                request, fix, sent, note, request.POST.get("version", "")
            )
        except PermissionError:
            return HttpResponseForbidden()
        except (ValueError, KeyError, TypeError):
            ok, text = False, _(
                "The Changes Could Not Be Applied, Reject The Request And Ask For A New One."
            )
        (messages.success if ok else messages.error)(request, text)
        return HttpResponse(
            CLOSE
            if ok or "Conflict" not in text
            else "<script>$('#reloadMessagesButton').click();</script>"
        )
    if action == "reject":
        if not note:
            messages.error(request, _("Give A Note For Rejecting The Request."))
            return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
        if not reject(request.user, fix, note):
            messages.error(request, _("This Request Was Already Answered."))
            return HttpResponse(CLOSE)
        messages.success(request, _("The Request Was Rejected."))
        _notify(
            request,
            employee.employee_user_id,
            gettext_noop("Your punch fix request for %(day)s was rejected"),
            {"day": str(fix.day)},
            redirect,
        )
        return HttpResponse(CLOSE)
    return HttpResponseBadRequest()


@login_required
@require_http_methods(["GET"])
def punch_fix_multiple(request):
    """Asks for one day or a range of days, and whom it is for when the user may answer for others, then opens the editor."""
    from employee.models import Employee

    me = request.user.employee_get
    active = Employee.objects.filter(is_active=True)
    people = joined_rows(
        active,
        rows_with_permission(request.user, active, "attendance.change_attendance"),
        active.filter(employee_work_info__reporting_manager_id=me),
        active.filter(pk=me.pk),
    )
    people = list(people.order_by("employee_first_name", "employee_last_name"))
    return render(
        request,
        "cbv/attendance_activity/punch_fix_multiple.html",
        {
            "today": django_timezone.localdate(),
            "people": people,
            "me": me,
            "can_choose": len(people)
            > 1,  # only managers and admins have anyone to choose besides themselves
            "mode": "multiple" if request.GET.get("mode") == "multiple" else "one",
        },
    )
