"""
Bonus points of an employee: how many can be given at once, and who gives them.

The points stand on one ``BonusPoint`` row per employee. ``add_points`` is the way to
change them; it locks the row, so two changes at the same time both count.
"""

from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from employee.models import BonusPoint

MAX_POINTS = 100000


def check_points(points, lowest=1):
    """Refuse an amount below ``lowest`` or above ``MAX_POINTS``."""
    if points is None or points == 0 or (points < lowest and lowest > 0):
        raise ValidationError(_("Point should be greater than zero."))
    if points < lowest:
        raise ValidationError(
            _("The employee has only %(count)s points.") % {"count": -lowest}
        )
    if points > MAX_POINTS:
        raise ValidationError(
            _("At most %(count)s points can be given at once.") % {"count": MAX_POINTS}
        )


def locked_account(employee):
    """The points row of ``employee``, locked; call it inside a transaction."""
    account = (
        BonusPoint._base_manager.select_for_update()
        .filter(employee_id=employee)
        .first()
    )
    return account or BonusPoint.objects.create(employee_id=employee)


def add_points(employee, points, reason):
    """Add ``points`` (also a negative correction) and return the row."""
    account = locked_account(employee)
    account.points += points
    account.reason = reason
    account.save()
    return account
