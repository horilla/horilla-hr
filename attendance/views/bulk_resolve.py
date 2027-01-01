"""The Bulk Resolve dialog of the Resolve Conflict tab: review, rules, preview and result, one step at a time."""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from django.contrib import messages
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from attendance.methods import bulk_resolve as engine
from attendance.methods.utils import is_reportingmanger
from attendance.models import Attendance, PunchBulkRun
from base.methods import parse_id_list
from horilla.decorators import login_required, manager_can_enter

STEPS = [
    ("review", _("Problems"), _("Pick What To Fix")),
    ("rules", _("Fixes"), _("Choose How To Fix It")),
    ("preview", _("Review"), _("Check And Apply")),
    ("done", _("Result"), _("Saved, With Undo")),
]

STATUS_TONE = {
    "": "",
    "full_present": "ok",
    "half_present": "warn",
    "half_absent": "warn",
    "absent": "bad",
    "rule": "info",
}
STATUS_HELP = {
    "": _("Computed From The Worked Hours"),
    "full_present": _("Full day"),
    "half_present": _("Half day"),
    "half_absent": _("Half day"),
    "absent": _("No pay day"),
    "rule": _("By The Percentages Below"),
}
STATUS_CODE = {
    "full_present": "P",
    "half_present": "HD",
    "half_absent": "HA",
    "absent": "A",
    "rule": "%",
}  # the codes the day-wise summary shows
SAMPLES = 3
ICONS = {
    engine.DUPLICATE: "copy",
    engine.DIRECTION: "swap-horizontal",
    engine.MISSED_OUT: "log-out",
    engine.MISSED_IN: "log-in",
    engine.COMPLEX: "shuffle",
    engine.LIVE: "time",
    engine.WAITING: "shield-checkmark",
}
STATUS_ORDER = ["full_present", "half_present", "half_absent", "absent", ""]


# why a day is left out, in short: the chip under the totals shows how many days each reason took
REFUSAL_SHORT = [
    (_("The Employee Is Not Active"), _("Inactive Employee")),
    (_("Your Own Attendance"), _("Your Own Days")),
    (_("Not Your Team"), _("Not Your Team")),
    (
        _("Already Validated, Corrections Go Through A Fix Request"),
        _("Already Validated"),
    ),
    (_("A Validation Request Is Pending"), _("Request Pending")),
]


def _breakdown(refused):
    """The refused days counted by reason, the largest first: [{"count", "label", "why"}]."""
    short = {str(why): label for why, label in REFUSAL_SHORT}
    counts = Counter(str(why) for _a, why in refused)
    return [
        {"count": n, "label": short.get(why, why), "why": why}
        for why, n in counts.most_common()
    ]


def _rows(request, ids):
    """(allowed attendances, refused as (attendance, reason)): the ones this person may act on and may still change."""
    found = Attendance.objects.filter(pk__in=ids[: engine.MAX_ROWS]).select_related(
        "employee_id",
        "employee_id__employee_work_info",
        "employee_id__employee_work_info__shift_id",
        "shift_id",
    )
    me = request.user.employee_get
    allowed, refused = [], []
    for attendance in found:
        if not attendance.employee_id.is_active:
            refused.append((attendance, _("The Employee Is Not Active")))
        elif attendance.employee_id_id == me.pk and not request.user.is_superuser:
            refused.append((attendance, _("Your Own Attendance")))
        elif not (
            request.user.is_superuser
            or request.user.has_perm("attendance.change_attendance")
            or is_reportingmanger(request, attendance)
        ):
            refused.append((attendance, _("Not Your Team")))
        elif (
            attendance.attendance_validated
            and attendance.attendance_clock_out is not None
        ):
            refused.append(
                (
                    attendance,
                    _("Already Validated, Corrections Go Through A Fix Request"),
                )
            )
        elif attendance.is_validate_request:
            refused.append((attendance, _("A Validation Request Is Pending")))
        else:
            allowed.append(attendance)
    return allowed, refused


def _by_shift(rows):
    """The days that cannot be fixed, grouped by the shift they belong to (the biggest first, those with no shift last): [{"name", "index", "rows"}]."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["shift_name"]].append(row)
    found = sorted(
        groups.items(), key=lambda item: (item[0] == "", -len(item[1]), item[0])
    )
    return [
        {"name": name or _("Not Set"), "index": n, "rows": items}
        for n, (name, items) in enumerate(found)
    ]


def _clock(delta):
    """A span as hours and minutes, with a sign when it is negative."""
    minutes = int(delta.total_seconds() // 60)
    return f"{'-' if minutes < 0 else ''}{abs(minutes) // 60}h {abs(minutes) % 60:02d}m"


def _now():
    return timezone.localtime().replace(tzinfo=None)


def _run_context(run):
    """What the working and the result screens show of a run: how far it got, or what it did and left alone."""
    skipped = []
    for who, day, why in run.skipped:
        skipped.append(
            (who, datetime.strptime(day, "%Y-%m-%d").date() if day else None, why)
        )
    if run.state == "running":
        percent = round(run.processed / run.total * 100) if run.total else 0
        return {
            "step": "working",
            "step_index": 4,
            "locked": True,
            "token": run.token,
            "processed": run.processed,
            "total_rows": run.total,
            "percent": percent,
        }
    return {
        "step": "done",
        "step_index": 4,
        "locked": True,
        "token": run.token,
        "failed": run.state == "failed",
        "done": run.rows,
        "assumed": sum(1 for item in run.rows if item.get("assumed")),
        "validated": sum(1 for item in run.rows if item.get("validated")),
        "fixed": sum(1 for item in run.rows if not item.get("validated")),
        "skipped": skipped,
        "undone": run.undone,
    }


@login_required
@manager_can_enter("attendance.change_attendance")
@require_http_methods(["POST"])
def bulk_resolve(request):
    """One step of the dialog: ``step`` says which to show; the options chosen so far travel in the posted values."""
    ids = parse_id_list(request.POST.get("ids"))
    options = engine.Options(request.POST)
    step = request.POST.get("step") or "review"
    context = {
        "ids": json.dumps(ids),
        "step": step,
        "steps": STEPS,
        "options": options,
        "statuses": engine.STATUSES,
        "bases": engine.BASES,
    }
    keys = [item[0] for item in STEPS]
    context["step_index"] = keys.index(step) + 1 if step in keys else 4

    if step == "undo":
        restored, skipped = engine.undo(request, request.POST.get("token", ""))
        context.update(
            step="done",
            step_index=4,
            locked=True,
            undone=True,
            restored=restored,
            skipped=skipped,
        )
        return render(request, "cbv/attendances/bulk_resolve.html", context)
    if step == "progress":
        run = PunchBulkRun.objects.filter(token=request.POST.get("token", "")).first()
        if run is None:
            return render(
                request,
                "cbv/attendances/bulk_resolve.html",
                {
                    **context,
                    "step": "done",
                    "step_index": 4,
                    "locked": True,
                    "done": [],
                    "skipped": [],
                    "failed": True,
                },
            )
        context.update(_run_context(run), total=run.total)
        return render(request, "cbv/attendances/bulk_resolve.html", context)

    allowed, refused = _rows(request, ids)
    context.update(
        total=len(ids),
        refused=refused,
        refused_why=_breakdown(refused),
        held=max(0, len(ids) - engine.MAX_ROWS),
    )
    engine.warm(allowed)  # the shifts of every day, asked once per date

    planned = None
    if step == "preview":
        planned = [engine.plan(a, options) for a in allowed]
        missing = {r["case"] for r in planned if r["reason"] == engine.NEED_TIMES}
        if (
            missing
        ):  # the times of a custom fix are not typed: back to the fixes, not on to the review
            step = "rules"
            context.update(step="rules", step_index=2, missing=missing)

    if step == "review":
        states = defaultdict(list)
        for attendance in allowed:
            states[engine._day_state(attendance, options, _now())["case"]].append(
                attendance
            )
        probe = engine.Options(
            {
                **request.POST.dict(),
                "use_touched": "1",
                **{f"use_{case}": "1" for case in engine.CASES},
            }
        )
        groups = [
            {
                "case": case,
                "icon": ICONS[case],
                "label": engine.LABELS[case],
                "help": engine.HELP[case],
                "count": len(states[case]),
                "samples": [engine.plan(a, probe) for a in states[case][:SAMPLES]],
                "more": max(0, len(states[case]) - SAMPLES),
                "fix": (
                    dict(engine.STRATEGIES[case]).get(options.strategy[case])
                    if case in engine.STRATEGIES
                    else ""
                ),
                "assumes": case in (engine.MISSED_OUT, engine.MISSED_IN),
                "on": options.use.get(case, False),
                "locked": case == engine.LIVE,
            }
            for case in engine.CASES
            if states[case]
        ]
        context.update(
            groups=groups,
            clean=len(states[engine.CLEAN]),
            fixable=sum(g["count"] for g in groups if not g["locked"]),
            protected=len(states[engine.LIVE]),
        )
        if not ids:
            messages.warning(request, _("No Rows Are Selected."))
    elif step == "rules":
        present, first = Counter(), {}
        for attendance in allowed:
            case = engine._day_state(attendance, options, _now())["case"]
            present[case] += 1
            first.setdefault(case, attendance)
        everything = {
            "use_touched": "1",
            **{f"use_{case}": "1" for case in engine.CASES},
        }

        def groups():
            for case in engine.CASES:
                if (
                    case not in present
                    or not options.use.get(case)
                    or case not in engine.STRATEGIES
                ):
                    continue
                chosen = (
                    options.strategy[case]
                    if options.strategy[case] != "skip"
                    else engine.STRATEGIES[case][0][0]
                )
                values = [
                    (value, label)
                    for value, label in engine.STRATEGIES[case]
                    if value != "skip"
                ]  # not fixing is decided by switching the case off
                examples = engine.shared_bars(
                    [
                        engine.plan(
                            first[case],
                            engine.Options(
                                {
                                    **request.POST.dict(),
                                    **everything,
                                    f"strategy_{case}": value,
                                }
                            ),
                        )
                        for value, _label in values
                    ]
                )
                tiles = [
                    {
                        "value": value,
                        "label": label,
                        "help": engine.STRATEGY_HELP[value],
                        "example": example,
                        "custom": value == "custom",
                    }
                    for (value, label), example in zip(values, examples)
                ]
                yield {
                    "example": examples[0] if examples else None,
                    "case": case,
                    "icon": ICONS[case],
                    "label": engine.LABELS[case],
                    "count": present[case],
                    "tiles": tiles,
                    "strategy": chosen,
                    "missing": case in context.get("missing", ()),
                    "custom_in": (
                        options.custom[case][0].strftime("%H:%M")
                        if options.custom[case][0]
                        else ""
                    ),
                    "custom_out": (
                        options.custom[case][1].strftime("%H:%M")
                        if options.custom[case][1]
                        else ""
                    ),
                    "custom_break": options.custom_break[case],
                    "status": options.status[case],
                    "assumes": case in (engine.MISSED_OUT, engine.MISSED_IN),
                }

        context["status_help"] = [
            {
                "value": v,
                "label": label,
                "help": STATUS_HELP[v],
                "tone": STATUS_TONE[v],
                "code": STATUS_CODE.get(v, ""),
            }
            for v, label in engine.STATUSES
        ]
        context["groups"] = list(groups())
    elif step == "preview":
        rows = planned
        ready = [r for r in rows if r["ok"]]
        sections = [
            {
                "case": case,
                "icon": ICONS[case],
                "label": engine.LABELS[case],
                "rows": [r for r in ready if r["case"] == case],
                "assumed": sum(1 for r in ready if r["case"] == case and r["assumed"]),
            }
            for case in engine.CASES
            if any(r["case"] == case for r in ready)
        ]
        spread = Counter(r["status"] for r in ready)
        labels = {value: label for value, label in engine.STATUSES}
        context.update(
            sections=sections,
            spread=[
                {
                    "value": v,
                    "label": labels.get(v) or _("Status Not Changed"),
                    "tone": STATUS_TONE.get(v, ""),
                    "count": spread[v],
                    "share": round(spread[v] / len(ready) * 100, 1),
                }
                for v in STATUS_ORDER
                if spread[v]
            ],
            gained=_clock(
                sum(
                    (
                        r["figs"]["after"]["worked"] - r["figs"]["before"]["worked"]
                        for r in ready
                    ),
                    timedelta(),
                )
            ),
            removed=sum(r["removed"] for r in ready),
            ready=ready,
            counts={
                "ready": len(ready),
                "careful": sum(1 for r in ready if r["warnings"]),
                "assumed": sum(1 for r in ready if r["assumed"]),
                "protected": sum(1 for r in rows if r["case"] == engine.LIVE),
                "skipped": [
                    r
                    for r in rows
                    if not r["ok"]
                    and r["case"] not in (engine.CLEAN, engine.LIVE)
                    and r["reason"] != _("This Case Was Not Chosen")
                ],
                "unchosen": sum(
                    1 for r in rows if r["reason"] == _("This Case Was Not Chosen")
                ),
            },
        )
        context["unfixed"] = _by_shift(context["counts"]["skipped"])
    elif step == "apply":
        by_id = {a.pk: a for a in allowed}
        chosen, prints = set(), {}
        for value in request.POST.getlist(
            "row"
        ):  # "<id>-<fingerprint>", one field a day keeps a big run under the field limit
            pk, _dash, fp = value.partition("-")
            if pk.isdigit() and int(pk) in by_id:
                chosen.add(int(pk))
                prints[int(pk)] = fp or request.POST.get(f"fp_{pk}")
        own = {}
        for value in request.POST.getlist(
            "own"
        ):  # "<id>-<fingerprint>-<group>": a day that could not be fixed, given the times typed for its shift group
            pk, _dash, rest = value.partition("-")
            fp, _dash, group = rest.partition("-")
            given = (
                engine.Options._clock(request.POST.get(f"ownin_{group}")),
                engine.Options._clock(request.POST.get(f"ownout_{group}")),
            )
            if pk.isdigit() and int(pk) in by_id and any(given):
                chosen.add(int(pk))
                prints[int(pk)] = fp
                own[int(pk)] = (
                    *given,
                    request.POST.get(f"ownbreak_{group}") in ("1", "on", "true"),
                )
        options.own = own
        edits = {}
        for (
            name,
            value,
        ) in (
            request.POST.items()
        ):  # "edit_<place>_<id>": a check in or out the reviewer dragged on the card, the place being in, out or its number in the day
            match = re.fullmatch(r"edit_(in|out|\d+)_(\d+)", name)
            if not match or int(match.group(2)) not in chosen:
                continue
            try:
                moved = datetime.strptime(value, engine.FORMAT)
            except ValueError:
                continue
            place = match.group(1)
            edits.setdefault(int(match.group(2)), {})[
                int(place) if place.isdigit() else place
            ] = moved
        token = engine.start(
            request.user, [a.pk for a in allowed], chosen, prints, options, edits
        )
        context.update(_run_context(PunchBulkRun.objects.get(token=token)))
    shown = {
        "review": {"dup_minutes", "buffer_hours", "use_touched"}
        | {f"use_{case}" for case in engine.CASES},
        "rules": {"basis", "full_pct", "half_pct"}
        | {
            f"{kind}_{case}"
            for case in engine.STRATEGIES
            for kind in (
                "strategy",
                "status",
                "custom_in",
                "custom_out",
                "custom_break",
            )
        },
    }.get(step, set())
    context["carry"] = [
        (key, value) for key, value in options.carry().items() if key not in shown
    ]
    return render(request, "cbv/attendances/bulk_resolve.html", context)
