"""Rules of the shared delete dialog for accounts, roles and the mail server."""

from django.utils.translation import gettext_lazy as _

from horilla_views.delete_rules import register_delete_rule, superuser_only


def mail_server_rule(user, config):
    """The rule of the mail server page: a superuser, and never the last or
    the primary configuration."""
    refusal = superuser_only(user, config)
    if refusal:
        return refusal
    if type(config)._base_manager.count() <= 1:
        return _("You have only 1 Mail server configuration that can't be deleted")
    if config.is_primary:
        return _("Choose another primary mail server before deleting this one.")
    return None


register_delete_rule("base.DynamicEmailConfiguration", mail_server_rule)
register_delete_rule("base.CompanyGroupAssignment", superuser_only)
register_delete_rule("horilla_auth.HorillaUser", superuser_only, whole=True)
