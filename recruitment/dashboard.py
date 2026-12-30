"""
Recruitment dashboard views: the page, the KPI summary and the chart data.
"""

from datetime import date, timedelta

from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _

from employee.models import Employee
from horilla.company_scope import rows_or_own, work_where_held
from horilla.date_range import chart_period
from horilla.decorators import login_required
from horilla.methods import handle_no_permission
from recruitment.methods import (
    counted_candidates,
    visible_candidates,
    visible_recruitments,
)
from recruitment.models import Recruitment, Stage


def _has_recruitment_permission(request):
    """Return True if the user may access the recruitment dashboard."""
    user = request.user
    if user.is_superuser or user.has_perm("recruitment.view_recruitment"):
        work_where_held(user, "recruitment.view_recruitment")
        return True
    employee = Employee.objects.filter(employee_user_id=user).first()
    return employee is not None and (
        Stage.objects.filter(stage_managers=employee).exists()
        or Recruitment.objects.filter(recruitment_managers=employee).exists()
    )


def _recruitments(request):
    """The recruitments the user may read."""
    return visible_recruitments(request.user)


def _candidates(request):
    """The candidates the user's figures count."""
    return counted_candidates(request.user)


def _parse_period(request):
    """Parse from_date and to_date from GET params. Defaults to current month."""
    today = date.today()
    from_str = request.GET.get("from_date")
    to_str = request.GET.get("to_date")
    try:
        from_date = date.fromisoformat(from_str) if from_str else today.replace(day=1)
    except (ValueError, TypeError):
        from_date = today.replace(day=1)
    try:
        to_date = date.fromisoformat(to_str) if to_str else today
    except (ValueError, TypeError):
        to_date = today
    return chart_period(from_date, to_date)


def _upcoming_interview_period(request):
    """
    Return the (from, to) dates for upcoming interviews: the requested
    period, or today through the next 30 days when none is given.
    """
    if not request.GET.get("from_date") and not request.GET.get("to_date"):
        today = date.today()
        return today, today + timedelta(days=30)
    return _parse_period(request)


def _candidates_in_period(request):
    """Return Candidate queryset filtered to the requested period (by created_at)."""
    from recruitment.models import Candidate

    from_date, to_date = _parse_period(request)
    return _candidates(request).filter(
        is_active=True,
        created_at__date__gte=from_date,
        created_at__date__lte=to_date,
    )


@login_required
def recruitment_dashboard_view(request):
    """Render the modern recruitment dashboard page."""
    if not _has_recruitment_permission(request):
        return handle_no_permission(request)
    return render(request, "recruitment/dashboard.html")


@login_required
def recruitment_kpi_data(request):
    """Return recruitment KPI summary data as JSON."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    recruitments = _recruitments(request).filter(closed=False, is_event_based=False)
    ongoing = recruitments.count()

    total_vacancy = 0
    for rec in recruitments:
        if rec.vacancy is not None:
            total_vacancy += rec.vacancy

    from_date, to_date = _parse_period(request)
    candidates = _candidates_in_period(request)
    total_candidates = candidates.count()

    hired_candidates = candidates.filter(
        Q(hired=True) | Q(stage_id__stage_type="shortlisted")
    ).distinct()
    total_hired = hired_candidates.count()

    conversion_rate = 0
    if total_candidates > 0:
        conversion_rate = round((total_hired / total_candidates) * 100, 1)

    # Offers accepted / offers made, as in the Offer & Acceptance report. A
    # candidate who joined has accepted the offer. None when no offer was made.
    accepted = candidates.filter(offer_letter_status__in=["accepted", "joined"]).count()
    offers = candidates.filter(
        offer_letter_status__in=["sent", "accepted", "rejected", "joined"]
    ).count()
    acceptance_rate = round((accepted / offers) * 100, 1) if offers else None

    onboarding_count = 0
    try:
        onboarding_count = hired_candidates.filter(start_onboard=True).count()
    except Exception:
        pass

    return JsonResponse(
        {
            "total_vacancy": total_vacancy,
            "ongoing_recruitments": ongoing,
            "total_hired": total_hired,
            "total_candidates": total_candidates,
            "conversion_rate": conversion_rate,
            "acceptance_rate": acceptance_rate,
            "accepted_count": accepted,
            "offers_count": offers,
            "onboarding_count": onboarding_count,
            "period_from_date": from_date.isoformat(),
            "period_to_date": to_date.isoformat(),
        }
    )


@login_required
def recruitment_offer_status(request):
    """Candidate offer letter status breakdown."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})
    from recruitment.models import Candidate

    statuses = ["not_sent", "sent", "accepted", "rejected", "joined"]
    labels = [_("Not Sent"), _("Sent"), _("Accepted"), _("Rejected"), _("Joined")]
    data = []

    base_qs = _candidates(request).filter(is_active=True, recruitment_id__closed=False)
    for status in statuses:
        data.append(base_qs.filter(offer_letter_status=status).count())

    return JsonResponse({"labels": labels, "data": data, "statuses": statuses})


# ===== legacy =====
@login_required
def recruitment_stage_summary(request):
    """Candidates grouped by stage type across all active recruitments."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    recruitments = _recruitments(request).filter(closed=False)

    stages = []
    for type_key, type_label in Stage.stage_types:
        count = (
            _candidates(request)
            .filter(
                stage_id__stage_type=type_key,
                is_active=True,
            )
            .count()
        )
        stages.append({"type": type_key, "label": str(type_label), "count": count})

    return JsonResponse({"stages": stages})


# ===== legacy =====
@login_required
def recruitment_pipeline_data(request):
    """Hiring pipeline — candidates per stage per recruitment."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    recruitments = _recruitments(request).filter(closed=False)
    all_candidates = _candidates(request).filter(is_active=True)
    pipeline = []

    for rec in recruitments:
        rec_cands = all_candidates.filter(recruitment_id=rec)
        total = rec_cands.count()
        if not total:
            continue
        stages = {}
        for stage_type, stage_label in Stage.stage_types:
            stages[stage_type] = rec_cands.filter(
                stage_id__stage_type=stage_type
            ).count()
        pipeline.append(
            {
                "id": rec.id,
                "recruitment": rec.title or str(rec),
                "stages": stages,
                "total": total,
            }
        )

    return JsonResponse({"pipeline": pipeline, "stage_types": dict(Stage.stage_types)})


@login_required
def recruitment_source_quality(request):
    """Top recruitments by hire rate."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    recruitments = _recruitments(request).filter(closed=False)
    sources = []

    for rec in recruitments:
        rec_cands = _candidates(request).filter(recruitment_id=rec, is_active=True)
        total = rec_cands.count()
        if total == 0:
            continue
        hired = (
            rec_cands.filter(Q(hired=True) | Q(stage_id__stage_type="shortlisted"))
            .distinct()
            .count()
        )
        rate = round((hired / total) * 100, 1) if total > 0 else 0
        sources.append(
            {
                "recruitment": rec.title or str(rec),
                "total": total,
                "hired": hired,
                "rate": rate,
            }
        )

    sources.sort(key=lambda x: x["rate"], reverse=True)

    return JsonResponse({"sources": sources[:10]})


@login_required
def recruitment_vacancy_vs_hired(request):
    """Vacancy target vs hired count for each ongoing recruitment."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    recruitments = []

    for rec in _recruitments(request).filter(closed=False):
        rec_cands = _candidates(request).filter(recruitment_id=rec, is_active=True)
        hired = (
            rec_cands.filter(Q(hired=True) | Q(stage_id__stage_type="shortlisted"))
            .distinct()
            .count()
        )
        vacancy = rec.vacancy or 0
        recruitments.append(
            {
                "recruitment": rec.title or str(rec),
                "vacancy": vacancy,
                "hired": hired,
                "applied": rec_cands.count(),
                "fill_rate": round((hired / vacancy) * 100, 1) if vacancy else 0,
            }
        )

    recruitments.sort(key=lambda x: x["vacancy"], reverse=True)

    return JsonResponse({"recruitments": recruitments[:10]})


@login_required
def recruitment_talent_pool(request):
    """Active candidate count per talent pool."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})
    from recruitment.models import SkillZone

    candidates = _candidates(request).values("pk")
    pools = [
        {
            "pool": zone.title,
            "count": zone.get_active().filter(candidate_id__in=candidates).count(),
        }
        for zone in SkillZone.objects.all()
    ]
    pools = [p for p in pools if p["count"] > 0]
    pools.sort(key=lambda p: p["count"], reverse=True)

    return JsonResponse({"pools": pools})


# ===== legacy =====
@login_required
def recruitment_time_to_hire(request):
    """Average time from candidate creation to hired stage, per recruitment."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    recruitments = _recruitments(request).filter(closed=False)
    period_candidates = _candidates_in_period(request)
    data = []

    for rec in recruitments:
        hired = (
            period_candidates.filter(recruitment_id=rec)
            .filter(Q(hired=True) | Q(stage_id__stage_type="shortlisted"))
            .distinct()
        )
        if not hired.exists():
            continue

        days_list = []
        for c in hired:
            if c.joining_date and c.created_at:
                try:
                    delta = (c.joining_date - c.created_at.date()).days
                    if delta >= 0:
                        days_list.append(delta)
                except Exception:
                    pass

        avg_days = round(sum(days_list) / len(days_list)) if days_list else None
        data.append(
            {
                "recruitment": rec.title or str(rec),
                "avg_days": avg_days,
                "hired_count": hired.count(),
            }
        )

    return JsonResponse({"data": data})


# ===== legacy =====
@login_required
def recruitment_managers_data(request):
    """Ongoing recruitments with their managers."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    recruitments = _recruitments(request).filter(closed=False)
    period_candidates = _candidates_in_period(request)
    data = []

    for rec in recruitments:
        managers = [m.get_full_name() for m in rec.recruitment_managers.all()]
        data.append(
            {
                "recruitment": rec.title or str(rec),
                "managers": managers,
                "vacancy": rec.vacancy or 0,
                "candidates": period_candidates.filter(recruitment_id=rec).count(),
            }
        )

    return JsonResponse({"recruitments": data})


@login_required
def recruitment_rejection_reasons(request):
    """Rejected candidates grouped by rejection reason.

    A candidate can be rejected for several reasons; they count once under each
    (so the bars can add up to more than ``total``). Candidates rejected without
    picking a reason are grouped under "No Reason".
    """
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})
    from recruitment.models import RejectedCandidate

    rejected = RejectedCandidate.objects.filter(
        candidate_id__canceled=True,
        candidate_id__is_active=True,
        candidate_id__in=_candidates(request).values("pk"),
    )
    reasons = [
        {
            "id": row["reject_reason_id"],
            "reason": row["reject_reason_id__title"],
            "count": row["count"],
        }
        for row in rejected.filter(reject_reason_id__isnull=False)
        .values("reject_reason_id", "reject_reason_id__title")
        .annotate(count=Count("candidate_id", distinct=True))
        .order_by("-count", "reject_reason_id__title")
    ]
    no_reason = rejected.filter(reject_reason_id__isnull=True).count()
    if no_reason:
        reasons.append({"id": None, "reason": _("No Reason"), "count": no_reason})
        reasons.sort(key=lambda r: -r["count"])

    return JsonResponse({"reasons": reasons, "total": rejected.count()})


# ===== legacy =====
@login_required
def recruitment_source_of_hire(request):
    """Candidate count grouped by source (Application, Inside software, Other)."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})
    from django.db.models import Q

    from recruitment.models import Candidate

    base_qs = _candidates(request).filter(is_active=True)
    sources = []

    try:
        source_labels = {
            "application": _("Application Form"),
            "software": _("Inside Software"),
            "other": _("Other"),
        }

        for key, label in source_labels.items():
            count = base_qs.filter(source=key).count()
            if count > 0:
                sources.append({"source": label, "key": key, "count": count})

        referral_count = base_qs.filter(referral__isnull=False).count()
        if referral_count > 0:
            sources.append(
                {"source": _("Referral"), "key": "referral", "count": referral_count}
            )

        not_set_count = base_qs.filter(
            Q(source__isnull=True) | Q(source=""), referral__isnull=True
        ).count()
        if not_set_count > 0:
            sources.append(
                {
                    "source": _("Not Specified"),
                    "key": "not_set",
                    "count": not_set_count,
                }
            )

        sources.sort(key=lambda x: x["count"], reverse=True)

    except Exception:
        pass

    return JsonResponse({"sources": sources})


@login_required
def recruitment_upcoming_interviews(request):
    """Interviews scheduled within the selected period."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})
    from recruitment.models import InterviewSchedule

    from_date, to_date = _upcoming_interview_period(request)
    today = date.today()
    interviews = []

    try:
        scheduled = InterviewSchedule.objects.filter(
            candidate_id__is_active=True,
            interview_date__gte=from_date,
            interview_date__lte=to_date,
        )
        own = scheduled.filter(
            Q(candidate_id__in=visible_candidates(request.user).values("pk"))
            | Q(
                pk__in=InterviewSchedule.objects.filter(
                    employee_id=request.user.employee_get
                ).values("pk")
            )
        )
        scheduled = rows_or_own(
            request.user, scheduled, own, "recruitment.view_interviewschedule"
        )
        qs = scheduled.select_related(
            "candidate_id", "candidate_id__stage_id"
        ).order_by("interview_date", "interview_time")[:15]

        for iv in qs:
            cand = iv.candidate_id
            interviews.append(
                {
                    "id": iv.id,
                    "candidate": cand.name if cand else "—",
                    "candidate_id": cand.id if cand else None,
                    "stage": cand.stage_id.stage if cand and cand.stage_id else "—",
                    "date": iv.interview_date.strftime("%b %d"),
                    "time": (
                        iv.interview_time.strftime("%I:%M %p")
                        if iv.interview_time
                        else ""
                    ),
                    "days_away": (iv.interview_date - today).days,
                }
            )
    except Exception:
        pass

    return JsonResponse({"interviews": interviews})


# ===== legacy =====
@login_required
def recruitment_open_by_department(request):
    """Open positions grouped by department, scoped to recruitments active in the selected period."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})
    from base.models import Department

    from_date, to_date = _parse_period(request)
    departments = []

    try:
        recruitments = (
            _recruitments(request)
            .filter(
                closed=False,
                is_event_based=False,
                start_date__lte=to_date,
            )
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=from_date))
        )

        dept_data = {}
        for rec in recruitments:
            vacancy = rec.vacancy or 0
            filled = (
                rec.candidate.filter(
                    Q(hired=True) | Q(stage_id__stage_type="shortlisted"),
                    is_active=True,
                )
                .distinct()
                .count()
            )
            open_count = max(0, vacancy - filled)

            if rec.job_position_id and rec.job_position_id.department_id:
                dept_name = rec.job_position_id.department_id.department
            else:
                dept_name = "Unassigned"

            if dept_name not in dept_data:
                dept_data[dept_name] = {"open": 0, "total_vacancy": 0, "filled": 0}
            dept_data[dept_name]["open"] += open_count
            dept_data[dept_name]["total_vacancy"] += vacancy
            dept_data[dept_name]["filled"] += filled

        for dept, counts in dept_data.items():
            if counts["total_vacancy"] > 0:
                departments.append(
                    {
                        "department": dept,
                        "open": counts["open"],
                        "filled": counts["filled"],
                        "total": counts["total_vacancy"],
                    }
                )

        departments.sort(key=lambda x: x["open"], reverse=True)
    except Exception:
        pass

    return JsonResponse({"departments": departments})


@login_required
def recruitment_stage_conversion(request):
    """Funnel conversion rates between stages."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    conversions = []

    try:
        stage_types = [st[0] for st in Stage.stage_types]
        stage_labels = dict(Stage.stage_types)

        counts = {}
        for st in stage_types:
            counts[st] = (
                _candidates(request)
                .filter(
                    stage_id__stage_type=st,
                    is_active=True,
                    recruitment_id__closed=False,
                )
                .count()
            )

        total = (
            _candidates(request)
            .filter(
                is_active=True,
                canceled=False,
                recruitment_id__closed=False,
            )
            .count()
        )

        by_position = {}
        position_rows = (
            _candidates(request)
            .filter(is_active=True, recruitment_id__closed=False)
            .values("stage_id__stage_type", "job_position_id__job_position")
            .annotate(n=Count("id"))
            .order_by()
        )
        for row in position_rows:
            name = row["job_position_id__job_position"] or str(_("Not specified"))
            bucket = by_position.setdefault(row["stage_id__stage_type"], {})
            bucket[name] = bucket.get(name, 0) + row["n"]

        for st in stage_types:
            current = counts.get(st, 0)
            rate = round((current / total * 100), 1) if total > 0 else 0
            conversions.append(
                {
                    "stage": str(stage_labels.get(st, st)),
                    "type": st,
                    "count": current,
                    "conversion_rate": rate,
                    "by_position": by_position.get(st, {}),
                }
            )
    except Exception:
        pass

    return JsonResponse(
        {
            "conversions": conversions,
            "total_candidates": conversions[0]["count"] if conversions else 0,
        }
    )


@login_required
def recruitment_source_conversion(request):
    """Hire rate per candidate source.

    The source is the application form's "How did you hear about us?" answer
    (``Candidate.referral_source``); candidates that never answered it are
    grouped under "Not Specified".
    """
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})
    from recruitment.models import Candidate

    # This card has no period picker: count every active candidate unless the
    # caller sends a period (_candidates_in_period would otherwise default to
    # the current month, which is empty most of the time).
    if request.GET.get("from_date") or request.GET.get("to_date"):
        candidates = _candidates_in_period(request)
    else:
        candidates = _candidates(request).filter(is_active=True)

    labels = dict(Candidate.referral_source_choices)
    totals = {}
    for row in candidates.values("referral_source").annotate(
        total=Count("id", distinct=True),
        hired=Count(
            "id",
            filter=Q(hired=True) | Q(stage_id__stage_type="shortlisted"),
            distinct=True,
        ),
    ):
        key = row["referral_source"] or "not_set"
        bucket = totals.setdefault(key, {"total": 0, "hired": 0})
        bucket["total"] += row["total"]
        bucket["hired"] += row["hired"]

    sources = [
        {
            "source": labels.get(key) or _("Not Specified"),
            "key": key,
            "total": b["total"],
            "hired": b["hired"],
            "rate": round(b["hired"] / b["total"] * 100, 1),
        }
        for key, b in totals.items()
        if b["total"] > 0
    ]
    # Busiest source first; the unanswered ones last.
    sources.sort(key=lambda x: (x["key"] == "not_set", -x["total"]))
    return JsonResponse({"sources": sources})


@login_required
def recruitment_joinings_monthly(request):
    """Hired candidates grouped by joining-date month within the selected period."""
    if not _has_recruitment_permission(request):
        return JsonResponse({"no_permission": True})

    from_date, to_date = _parse_period(request)

    month_names = [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ]

    buckets = []
    cursor = date(from_date.year, from_date.month, 1)
    end_marker = date(to_date.year, to_date.month, 1)
    while cursor <= end_marker:
        buckets.append({"year": cursor.year, "month": cursor.month, "count": 0})
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)

    qs = (
        _candidates(request)
        .filter(
            Q(hired=True) | Q(stage_id__stage_type="shortlisted"),
            is_active=True,
            joining_date__gte=from_date,
            joining_date__lte=to_date,
        )
        .distinct()
    )
    for candidate in qs:
        for b in buckets:
            if (
                b["year"] == candidate.joining_date.year
                and b["month"] == candidate.joining_date.month
            ):
                b["count"] += 1
                break

    multi_year = from_date.year != to_date.year
    labels = [
        (
            f"{month_names[b['month'] - 1][:3]} {b['year']}"
            if multi_year
            else month_names[b["month"] - 1]
        )
        for b in buckets
    ]
    data = [b["count"] for b in buckets]

    return JsonResponse({"labels": labels, "data": data, "buckets": buckets})
