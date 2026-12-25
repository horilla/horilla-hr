"""
Rules of the shared delete dialog (``/generic-delete/``).

The dialog deletes a record of any model for a caller who holds the model's
delete permission. Some records need more than that, and their own delete
routes say so: a login account with more privileges than the caller's, the last
superuser, the mail server, a role assignment. A rule registered here is asked
by the dialog too, so the two ways of deleting agree.

    register_delete_rule("employee.Employee", rule, whole=True)

``rule(user, instance)`` returns the reason for a refusal, or ``None``. With
``whole=True`` the rule also counts when the record would only go together with
another one, and the dialog then deletes nothing.
"""

from django.utils.translation import gettext_lazy as _

# Accounts, groups, permissions, sessions and tokens are managed by superusers.
SUPERUSER_ONLY_APPS = frozenset(
    {
        "admin",
        "auth",
        "axes",
        "contenttypes",
        "horilla_auth",
        "sessions",
        "sites",
        "token_blacklist",
    }
)

_RULES = {}


def register_delete_rule(label, rule, whole=False):
    """Register ``rule`` for the model named ``app_label.ModelName``."""
    _RULES[label.lower()] = (rule, whole)


def superuser_only(user, instance):
    """The rule of records that only a superuser removes."""
    if user.is_superuser:
        return None
    return _("Only a superuser can delete %(instance)s.") % {"instance": instance}


def delete_refusal(user, instance, together=False):
    """Why ``user`` may not delete ``instance`` here, or ``None``.

    ``together`` is set for a record that is deleted along with the one that
    was asked for.
    """
    meta = instance._meta
    rule, whole = _RULES.get(meta.label_lower, (None, False))
    if rule is None:
        if together or meta.app_label not in SUPERUSER_ONLY_APPS:
            return None
        return superuser_only(user, instance)
    if together and not whole:
        return None
    return rule(user, instance)
