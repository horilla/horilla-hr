"""
accessibility/accessibility.py
"""

from django.utils.translation import gettext_lazy as _

# Filled while the apps are loaded, never changed by a request.
ACCESSBILITY_FEATURE = [
    ("employee_view", _("Default Employee View")),
    ("employee_detailed_view", _("Default Employee Detailed View")),
    ("organisation_chart", _("Can view Organization Chart")),
]


def accessibility_features():
    """
    The features an administrator can open or restrict now. Profile editing is one of
    them only while its switch is on; the switch is read from the database, so every
    process of the server shows the same list.
    """
    from employee.models import ProfileEditFeature

    features = list(ACCESSBILITY_FEATURE)
    switch = ProfileEditFeature.objects.first()
    if switch and switch.is_enabled:
        features.append(("profile_edit", _("Profile Edit Access")))
    return features
