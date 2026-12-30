""" Django notifications admin file """

# -*- coding: utf-8 -*-
import json

from django.contrib import admin
from django.utils.translation import gettext_lazy
from swapper import load_model

from base.email_redaction import redact_credential_body
from horilla.secret_fields import HiddenFieldsAdminMixin
from notifications.base.admin import AbstractNotificationAdmin

Notification = load_model("notifications", "Notification")


def mark_unread(modeladmin, request, queryset):
    queryset.update(unread=True)


mark_unread.short_description = gettext_lazy("Mark selected notifications as unread")


class NotificationAdmin(HiddenFieldsAdminMixin, AbstractNotificationAdmin):
    hidden_fields = ("description", "data")
    raw_id_fields = ("recipient",)
    readonly_fields = ("action_object_url", "actor_object_url", "target_object_url")
    list_display = ("recipient", "actor", "level", "target", "unread", "public")
    list_filter = (
        "level",
        "unread",
        "public",
        "timestamp",
    )
    actions = [mark_unread]

    # A notification may carry the personal link of its recipient: one that was sent
    # shows its texts as the mail log does, and stays with the recipient it has.
    def get_exclude(self, request, obj=None):
        return self.hidden_fields if obj else None

    def get_readonly_fields(self, request, obj=None):
        fields = tuple(super().get_readonly_fields(request, obj))
        if obj is None:
            return fields
        return ("recipient", "verb", "shown_description", "shown_data") + fields

    @admin.display(description=gettext_lazy("description"))
    def shown_description(self, notification):
        return redact_credential_body("", notification.description)

    @admin.display(description=gettext_lazy("data"))
    def shown_data(self, notification):
        if not notification.data:
            return ""
        return redact_credential_body("", json.dumps(notification.data, default=str))

    def get_queryset(self, request):
        qs = super(NotificationAdmin, self).get_queryset(request)
        return qs.prefetch_related("actor", "action_object", "target")


admin.site.register(Notification, NotificationAdmin)
