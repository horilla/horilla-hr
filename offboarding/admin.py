from django.contrib import admin

from horilla.decision_admin import DecisionAdmin
from offboarding.models import (
    EmployeeTask,
    OffboardingEmployee,
    OffboardingNote,
    OffboardingStage,
    OffboardingStageMultipleFile,
    OffboardingTask,
    ResignationLetter,
)


@admin.register(ResignationLetter)
class ResignationLetterAdmin(DecisionAdmin):
    decision_fields = ("status",)


# Register your models here.

admin.site.register(
    [
        OffboardingStageMultipleFile,
        OffboardingNote,
        OffboardingTask,
        EmployeeTask,
        OffboardingEmployee,
        OffboardingStage,
    ]
)
