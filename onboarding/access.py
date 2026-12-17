"""Which onboarding candidates a user may read.

The onboarding pipeline lists candidates of every recruitment. Holders of the
view permission see all of them; anyone else sees the candidates of the
recruitments they manage, or where they manage an onboarding stage or task (the
same rule ``onboarding_view`` applies to the recruitments it lists).
"""

from django.db.models import Q

from recruitment.models import Candidate

VIEW_PERMS = ("onboarding.view_onboardingstage", "recruitment.view_recruitment")


def visible_onboarding_candidates(user, queryset=None, prefix=""):
    """``queryset`` of candidates (or of rows pointing at one through
    ``prefix``, e.g. ``"candidate_id__"``) narrowed to the ones ``user`` may read."""
    queryset = Candidate.objects.all() if queryset is None else queryset
    if any(user.has_perm(perm) for perm in VIEW_PERMS):
        return queryset
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return queryset.none()
    rec = f"{prefix}recruitment_id__"
    return queryset.filter(
        Q(**{f"{rec}recruitment_managers": employee})
        | Q(**{f"{rec}onboarding_stage__employee_id": employee})
        | Q(**{f"{rec}onboarding_stage__onboarding_task__employee_id": employee})
    ).distinct()


def can_view_onboarding_candidate(user, candidate):
    """The single-record form of ``visible_onboarding_candidates``."""
    if candidate is None:
        return False
    return visible_onboarding_candidates(
        user, Candidate.objects.filter(pk=candidate.pk)
    ).exists()
