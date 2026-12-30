"""
accessibility/methods.py
"""

import logging

from django.core.cache import cache

from accessibility.accessibility import accessibility_features
from accessibility.filters import AccessibilityFilter
from accessibility.models import DefaultAccessibility
from horilla.horilla_middlewares import _thread_locals

logger = logging.getLogger(__name__)


def check_is_accessible(feature, cache_key, employee):
    """
    Method to check the employee is accessible for the feature or not
    """
    if not employee:
        return False

    accessibility = DefaultAccessibility.objects.filter(
        feature=feature, is_enabled=True
    ).first()

    if accessibility and accessibility.exclude_all:
        return False
    if not feature or not accessibility:
        return True

    data: dict = cache.get(cache_key, default={})
    if data and data.get(feature) is not None:
        return data.get(feature)

    employees = accessibility.employees.all()
    accessible = employee in employees
    return accessible


def update_employee_accessibility_cache(cache_key, employee):
    """
    Cache for get all the queryset
    """
    feature_accessible = {}
    for accessibility, _display in accessibility_features():
        feature_accessible[accessibility] = check_is_accessible(
            accessibility, cache_key, employee
        )
    cache.set(cache_key, feature_accessible)


def can_view_organisation_chart(user):
    """Check whether the user may view the organization chart."""
    if user.is_superuser or user.has_perm("employee.view_employee"):
        return True
    employee = getattr(user, "employee_get", None)
    return check_is_accessible(
        "organisation_chart", f"org-chart-access-{user.pk}", employee
    )


def can_edit_own_profile(user):
    """May ``user`` edit their own profile details?

    The "profile edit" switch is a restriction: with it off (the default) every
    employee may edit their own profile; with it on, only the employees granted
    ``profile_edit`` accessibility may. The web views and the API share this.
    """
    from employee.models import ProfileEditFeature

    if not ProfileEditFeature.objects.filter(is_enabled=True).exists():
        return True
    employee = getattr(user, "employee_get", None)
    # A key nothing populates, so the grant list is read fresh.
    return check_is_accessible("profile_edit", f"api-profile-edit-{user.pk}", employee)
