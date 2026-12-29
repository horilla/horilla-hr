from django.contrib import admin

from helpdesk.models import (
    FAQ,
    Attachment,
    ClaimRequest,
    Comment,
    DepartmentManager,
    FAQCategory,
    Ticket,
    TicketType,
)
from horilla.decision_admin import DecisionAdmin

# Register your models here.
admin.site.register(Ticket)
admin.site.register(TicketType)
admin.site.register(Comment)
admin.site.register(FAQ)
admin.site.register(FAQCategory)
admin.site.register(Attachment)
admin.site.register(DepartmentManager)


@admin.register(ClaimRequest)
class ClaimRequestAdmin(DecisionAdmin):
    decision_fields = ("is_approved", "is_rejected")
