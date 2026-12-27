from django import template

from helpdesk import methods
from helpdesk.models import ClaimRequest, Ticket

register = template.Library()

TICKET_RULES = {
    "change_ticket": methods.can_change_ticket,
    "change_comment": methods.can_change_comment,
    "delete_comment": methods.can_delete_comment,
    "delete_attachment": methods.can_delete_attachment,
}


@register.filter(name="tag_pill_style")
def tag_pill_style(color):
    """
    Build the pill style for a tag colour

    Parameters:
        color (str): the colour stored on a tag

    Returns:
        str: style declarations with the tag colour as the background
    """
    return Ticket.get_tag_pill_style(color)


@register.filter(name="claim_request_exists")
def claim_request_exists(ticket, employee):
    return ClaimRequest.objects.filter(ticket_id=ticket, employee_id=employee).exists()


@register.filter(name="is_department_manager")
def is_department_manager(employee, ticket):
    """
    Check requested user is a department manger or not
    """
    return methods.manages_department_of(employee, ticket)


@register.simple_tag(takes_context=True)
def ticket_allows(context, action, record):
    """
    Whether the signed in user may do ``action`` with a ticket, comment or file

    Parameters:
        action (str): a key of ``TICKET_RULES``
        record: the ticket, comment or attachment

    Returns:
        bool: the answer of the same rule the view asks
    """
    return TICKET_RULES[action](context["request"], record)
