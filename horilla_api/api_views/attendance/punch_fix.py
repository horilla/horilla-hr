"""
REST API of the attendance fix requests (the timeline editor's requests), for the mobile app. The older attendance
request endpoints stay as they are, so an older app keeps working; these are the extra ones a newer app uses.
"""

from datetime import datetime, time, timedelta

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from attendance.methods.punch_fix_summary import hms, summarize
from attendance.models import Attendance, PunchFixRequest, PunchLog
from attendance.views import punch_fix as core
from attendance.views.views import _day_ribbon, day_seal
from employee.models import Employee

DAY_FORMAT = "%Y-%m-%d"


def _day(text):
    try:
        return datetime.strptime(str(text), DAY_FORMAT).date()
    except ValueError:
        return None


def _who(employee):
    return {
        "id": employee.pk,
        "name": employee.get_full_name(),
        "badge_id": employee.badge_id,
        "avatar": employee.get_avatar(),
    }


def _figures(found):
    """The summary of a day as plain values the app shows in its chips."""
    return {
        "first_in": (
            found["first_in"].strftime("%H:%M:%S") if found["first_in"] else None
        ),
        "last_out": (
            found["last_out"].strftime("%H:%M:%S") if found["last_out"] else None
        ),
        "worked": hms(found["worked"]),
        "break": hms(found["away"]),
        "pending": hms(found["pending"]),
        "overtime": hms(found.get("overtime")),
        "pairs": found["pairs"],
        "conflicts": found["conflicts"],
        "open": found["open"],
        "cell": found["cell"],
        "shift": found["shift"],
        "shift_start": found["start"].strftime("%H:%M") if found["start"] else None,
        "shift_end": found["end"].strftime("%H:%M") if found["end"] else None,
        "minimum_hour": found["minimum"] or None,
        "spans": [
            [a.strftime("%Y-%m-%dT%H:%M:%S"), b.strftime("%Y-%m-%dT%H:%M:%S")]
            for a, b in found["spans"]
        ],
        "opens": [m.strftime("%Y-%m-%dT%H:%M:%S") for m in found["opens"]],
        "stray": [m.strftime("%Y-%m-%dT%H:%M:%S") for m in found.get("stray", [])],
    }


def _punch(p):
    return {
        "id": p.pk,
        "code": p.punch_code,
        "time": timezone.localtime(p.punch_time).strftime("%Y-%m-%dT%H:%M:%S"),
        "source": p.source,
        "device": str(p.device) if p.device_id else "",
        "pair_status": p.pair_status,
    }


def _request_json(fix, request, detail=False):
    user = request.user
    employee = fix.employee_id
    figures = fix.figures()
    data = {
        "id": fix.pk,
        "employee": _who(employee),
        "day": fix.day.isoformat(),
        "status": fix.status,
        "status_display": fix.get_status_display(),
        "reason": fix.reason,
        "change_count": fix.change_count,
        "version": fix.version,
        "created_at": fix.created_at.isoformat() if fix.created_at else None,
        "reviewed_by": str(fix.reviewed_by) if fix.reviewed_by_id else None,
        "reviewed_at": fix.reviewed_at.isoformat() if fix.reviewed_at else None,
        "review_note": fix.review_note,
        "figures": _figures(figures),
        "can_review": fix.status == PunchFixRequest.REQUESTED
        and core.can_review(user, employee),
        "is_owner": employee.employee_user_id_id == user.pk,
    }
    if detail:
        data["changes"] = fix.changes
        data["rows"] = [
            {"kind": k, "before": b, "after": a}
            for k, b, a in core.describe(fix.changes)
        ]
        data["punches"] = [_punch(p) for p in _day_punches(employee, fix.day)]
    return data


def _day_punches(employee, day):
    low = timezone.make_aware(datetime.combine(day, time.min))
    return PunchLog.objects.filter(
        employee_id=employee,
        punch_time__gte=low,
        punch_time__lt=low + timedelta(days=1),
    ).order_by("punch_time", "id")


def _employee(request, raw):
    """The employee a request is made for: the user, or someone they may answer for."""
    me = request.user.employee_get
    if not raw or str(raw) == str(me.pk):
        return me
    other = Employee.objects.filter(
        pk=raw if str(raw).isdecimal() and len(str(raw)) < 10 else 0
    ).first()
    return other if other is not None and core.can_review(request.user, other) else me


def _error(text, status=400):
    return Response({"error": text}, status=status)


class PunchFixDayView(APIView):
    """GET one day of an employee: the punches, the figures, whether it is locked and the request waiting for it."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        day = _day(request.GET.get("date")) or timezone.localdate()
        employee = _employee(request, request.GET.get("employee_id"))
        waiting = PunchFixRequest.objects.filter(
            employee_id=employee, day=day, status=PunchFixRequest.REQUESTED
        ).first()
        locked = Attendance.objects.filter(
            employee_id=employee, attendance_date=day, punch_locked=True
        ).exists()
        return Response(
            {
                "date": day.isoformat(),
                "employee": _who(employee),
                "locked": locked,
                "seal": day_seal(employee, day),
                "future": day > timezone.localdate(),
                "punches": [_punch(p) for p in _day_punches(employee, day)],
                "figures": _figures(summarize(employee, day)),
                "waiting_request": (
                    _request_json(waiting, request, detail=True) if waiting else None
                ),
            }
        )


class PunchFixPreviewView(APIView):
    """POST the edits staged on a day and get the figures they add up to, so the app shows the same numbers as the web."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        day = _day(request.data.get("day"))
        if day is None:
            return _error(_("Choose A Date."))
        employee = _employee(request, request.data.get("employee_id"))
        ops = request.data.get("ops") or []
        try:
            changes = core.build_changes(employee, ops, day) if ops else []
            found = summarize(employee, day, changes)
        except (ValueError, KeyError, TypeError):
            return _error(_("The Changes Could Not Be Read."))
        return Response(_figures(found))


class PunchFixRibbonView(APIView):
    """GET what each day from ``from`` to ``till`` (at most 31) holds, for the colour under the date chips of the app."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        first, last = _day(request.GET.get("from")), _day(request.GET.get("till"))
        if first is None or last is None or last < first or (last - first).days >= 31:
            return _error(_("Choose A Range Of At Most 31 Days."))
        employee = _employee(request, request.GET.get("employee_id"))
        found = _day_ribbon(
            employee, last, first, link=lambda day: "", count=(last - first).days + 1
        )
        return Response(
            {
                "days": [
                    {"date": d["date"], "state": d["state"], "punches": d["punches"]}
                    for d in found["days"]
                ]
            }
        )


class PunchFixRequestsView(APIView):
    """GET the requests the user may see (``search`` narrows them by person, badge or reason); POST a new one for a day, or for several days."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        queryset = core.requests_visible_to(request).select_related(
            "employee_id", "reviewed_by"
        )
        status = request.GET.get("status")
        if status:
            queryset = queryset.filter(status=status)
        for word in (request.GET.get("search") or "").split()[
            :5
        ]:  # every word has to match the person, the badge or the reason
            queryset = queryset.filter(
                Q(employee_id__employee_first_name__icontains=word)
                | Q(employee_id__employee_last_name__icontains=word)
                | Q(employee_id__badge_id__icontains=word)
                | Q(reason__icontains=word)
            )
        if request.GET.get("scope") == "mine":
            queryset = queryset.filter(employee_id__employee_user_id=request.user)
        elif request.GET.get("scope") == "team":
            queryset = queryset.exclude(employee_id__employee_user_id=request.user)
        total = queryset.count()
        try:
            page = max(int(request.GET.get("page", 1) or 1), 1)
            size = min(max(int(request.GET.get("page_size", 20) or 20), 1), 100)
        except ValueError:
            return _error(_("The Page Could Not Be Read."))
        rows = list(queryset.order_by("-created_at")[(page - 1) * size : page * size])
        return Response(
            {"count": total, "results": [_request_json(f, request) for f in rows]}
        )

    def post(self, request):
        employee = _employee(request, request.data.get("employee_id"))
        reason = (request.data.get("reason") or "").strip()[:1000]
        if not reason:
            return _error(_("Give A Reason For The Request."))
        days = request.data.get("days")
        if days or request.data.get("span"):
            try:
                edits = {
                    datetime.strptime(k, DAY_FORMAT).date(): v
                    for k, v in (days or {}).items()
                }
                span = core.read_span(request.data.get("span") or [])
                if not (edits or span) or len(edits) > 31:
                    raise ValueError
                core._check_shape(list(edits.values()))
            except (ValueError, TypeError, AttributeError):
                return _error(_("The Changes Could Not Be Read."))
            done, skipped, kept = core.submit_many(
                request,
                employee,
                reason,
                edits,
                bool(request.data.get("override")),
                span,
            )
            if not done:
                return _error(
                    _("Nothing Was Sent, Add Punches Or Resolve The Conflicts.")
                )
            return Response(
                {
                    "created": [d.isoformat() for d in done],
                    "skipped": [d.isoformat() for d in skipped],
                    "kept": [d.isoformat() for d in kept],
                },
                status=201,
            )
        day = _day(request.data.get("day"))
        if day is None or day > timezone.localdate():
            return _error(_("Choose A Date That Is Not In The Future."))
        try:
            ops = request.data.get("ops") or []
            changes = core.build_changes(employee, ops, day)
        except (ValueError, KeyError, TypeError):
            return _error(_("The Changes Could Not Be Read."))
        if summarize(employee, day, changes)["conflicts"]:
            return _error(
                _(
                    "The Punches Still Conflict, Resolve Them Before Sending The Request."
                )
            )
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
        core._notify(
            request,
            core._reviewers(employee),
            "%(employee_name)s has asked to fix the punches of %(day)s",
            {"employee_name": str(employee.get_full_name()), "day": str(day)},
            "/attendance/attendance-activity-view/?tab=fix",
        )
        return Response(_request_json(fix, request, detail=True), status=201)


class PunchFixRequestDetailView(APIView):
    """
    GET one request with its changes; POST an answer: approve (with its version, or the edited ops), reject
    (employee's cancel and update included).
    """

    permission_classes = [IsAuthenticated]

    def _fix(self, request, pk):
        return get_object_or_404(core.requests_visible_to(request), pk=pk)

    def get(self, request, pk):
        return Response(_request_json(self._fix(request, pk), request, detail=True))

    def post(self, request, pk):
        fix = self._fix(request, pk)
        employee = fix.employee_id
        if fix.status != PunchFixRequest.REQUESTED:
            return _error(_("This Request Was Already Answered."))
        action = request.data.get("action")
        note = (request.data.get("note") or "").strip()[:1000]
        owner = employee.employee_user_id_id == request.user.pk
        if action in ("cancel", "update"):
            if not owner:
                return _error(
                    _("Only The Employee Can Change Or Cancel The Request."), 403
                )
            if action == "cancel":
                if not core.change_waiting(fix, status=PunchFixRequest.CANCELLED):
                    return _error(_("This Request Was Already Answered."))
                return Response(_request_json(fix, request, detail=True))
            reason = (request.data.get("reason") or "").strip()[:1000]
            try:
                ops = request.data.get("ops") or []
                changes = core.build_changes(employee, ops, fix.day)
            except (ValueError, KeyError, TypeError):
                return _error(_("The Changes Could Not Be Read."))
            if not reason:
                return _error(_("Give A Reason For The Request."))
            if summarize(employee, fix.day, changes)["conflicts"]:
                return _error(
                    _(
                        "The Punches Still Conflict, Resolve Them Before Updating The Request."
                    )
                )
            if not core.change_waiting(fix, reason=reason, changes=changes):
                return _error(_("This Request Was Already Answered."))
            core._notify(
                request,
                core._reviewers(employee),
                "%(employee_name)s has changed the request to fix the punches of %(day)s",
                {"employee_name": str(employee.get_full_name()), "day": str(fix.day)},
                "/attendance/attendance-activity-view/?tab=fix",
            )
            return Response(_request_json(fix, request, detail=True))
        if not core.can_review(request.user, employee):
            return _error(_("Only A Manager Or Admin Can Answer This Request."), 403)
        if action == "approve":
            sent = request.data.get("ops")
            try:
                ok, text = core._approve(
                    request,
                    fix,
                    sent if sent else None,
                    note,
                    request.data.get("version"),
                )
            except PermissionError:
                return _error(
                    _("Only A Manager Or Admin Can Answer This Request."), 403
                )
            except (ValueError, KeyError, TypeError):
                return _error(
                    _(
                        "The Changes Could Not Be Applied, Reject The Request And Ask For A New One."
                    )
                )
            if not ok:
                return _error(text)
            fix.refresh_from_db()
            return Response(
                {**_request_json(fix, request, detail=True), "message": text}
            )
        if action == "reject":
            if not note:
                return _error(_("Give A Note For Rejecting The Request."))
            if not core.reject(request.user, fix, note):
                return _error(_("This Request Was Already Answered."))
            core._notify(
                request,
                employee.employee_user_id,
                "Your punch fix request for %(day)s was rejected",
                {"day": str(fix.day)},
                "/attendance/attendance-activity-view/?tab=fix",
            )
            return Response(_request_json(fix, request, detail=True))
        return _error(_("Unknown Action."))


class PunchFixBulkApproveView(APIView):
    """
    POST ids and versions ({id: version}, as the list gave them): approve the requests as they were asked for; those
    that conflict, changed since, come without a version or are not the user's to answer are left.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            ids = [int(i) for i in (request.data.get("ids") or [])]
        except (ValueError, TypeError):
            return _error(_("The Selection Could Not Be Read."))
        versions = request.data.get("versions")
        versions = versions if isinstance(versions, dict) else {}
        done, left = [], []
        for fix in (
            core.requests_visible_to(request)
            .filter(pk__in=ids, status=PunchFixRequest.REQUESTED)
            .select_related("employee_id")
        ):
            try:
                ok = (
                    core.can_review(request.user, fix.employee_id)
                    and core._approve(request, fix, seen=versions.get(str(fix.pk)))[0]
                )
            except (ValueError, KeyError, TypeError, PermissionError):
                ok = False
            (done if ok else left).append(fix.pk)
        return Response({"approved": done, "left": left})
