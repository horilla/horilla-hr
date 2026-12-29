"""
What the leave pages offer a person on a request: the same rules the views ask when the button is used.
"""

from django import template

from horilla.own_request import is_own_request, may_decide
from leave.services import may_edit_leave_request

register = template.Library()


@register.simple_tag
def own_request_of(user, record):
    """Nobody decides on an own allocation request, a superuser neither."""
    return is_own_request(user, record)


@register.filter
def may_decide_on(record, user):
    """Not on an own request, except for a superuser."""
    return may_decide(user, record)


@register.filter
def may_reject(leave_request, user):
    """A waiting leave request, or an approved one of somebody else."""
    return leave_request.status == "requested" or (
        leave_request.status == "approved" and may_decide(user, leave_request)
    )


@register.filter
def may_edit(leave_request, user):
    """A waiting request, or a decided one for somebody with the permission."""
    return may_edit_leave_request(user, leave_request)
