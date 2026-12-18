from datetime import timedelta

from django import template

register = template.Library()


@register.filter(name="add_days")
def add_days(value, days):
    # Check if value is not None before adding days
    if value is not None:
        return value + timedelta(days=days)
    else:
        return None


@register.filter(name="edit_accessibility")
def edit_accessibility(emp):
    return emp.default_accessibility.filter(feature="profile_edit").exists()


@register.simple_tag
def document_locked(document, user, perm):
    """
    True when ``user`` is the document's employee and it was uploaded by
    someone else, so the edit and delete controls must be hidden.
    """
    return document.is_locked_for(user, perm)
