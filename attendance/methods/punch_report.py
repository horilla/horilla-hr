"""The summary shown before a fetch or a computation is applied: what it would pair, create, update and remove."""

from django.template.loader import render_to_string

from employee.models import Employee

SHOWN = 6  # days listed for each kind of change; the rest are counted


def summarize(report, totals=None, fetched=None):
    """
    Build the context of the summary.

    Parameters:
        report: the pairing.Report of a dry run.
        totals: the punch counts the run returned (paired, open, conflict, unpaired), if any.
        fetched: for a device fetch, a dict with ``read`` (punches the devices answered with) and ``new`` (kept).

    Returns:
        dict for ``attendance/punch_run_summary.html``, with ``changed`` telling whether the run would write anything.
    """
    counts = report.counts
    kinds = [
        ("attendance_removed", "Stale Attendance To Remove"),
        ("attendance_created", "Attendance To Create"),
        ("attendance_updated", "Attendance To Update"),
    ]
    wanted = {employee for kind, employee, _day in report.rows}
    names = (
        {e.pk: e.get_full_name() for e in Employee.objects.filter(pk__in=wanted)}
        if wanted
        else {}
    )
    groups = []
    for kind, title in kinds:
        rows = [(names.get(emp, emp), day) for k, emp, day in report.rows if k == kind]
        if counts[kind]:
            groups.append(
                {
                    "kind": kind,
                    "title": title,
                    "rows": rows[:SHOWN],
                    "more": counts[kind] - len(rows[:SHOWN]),
                }
            )
    fetched = fetched or {}
    changed = any(
        counts[k]
        for k in (
            "punch_changed",
            "activity_added",
            "activity_removed",
            "attendance_created",
            "attendance_updated",
            "attendance_removed",
        )
    ) or bool(fetched.get("new"))
    return {
        "totals": totals or {},
        "counts": counts,
        "groups": groups,
        "fetched": fetched,
        "changed": changed,
    }


def render_summary(report, totals=None, fetched=None):
    """The summary as HTML, with whether the run would change anything."""
    context = summarize(report, totals, fetched)
    return (
        render_to_string("attendance/punch_run_summary.html", context),
        context["changed"],
    )
