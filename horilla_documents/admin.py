from django.contrib import admin

from horilla.decision_admin import DecisionAdmin
from horilla_documents.models import Document, DocumentRequest

# Register your models here.


@admin.register(Document)
class DocumentAdmin(DecisionAdmin):
    decision_fields = ("status",)


admin.site.register(DocumentRequest)
