"""
admin.py

This page is used to register the model with admins site.
"""

from django.contrib import admin

from horilla.secret_fields import HiddenFieldsAdminMixin, admin_with_secrets
from recruitment.models import (
    Candidate,
    CandidateRating,
    InterviewSchedule,
    LinkedInAccount,
    Recruitment,
    RecruitmentSurvey,
    RecruitmentSurveyAnswer,
    RejectedCandidate,
    SkillZone,
    Stage,
)

# Register your models here.


admin.site.register(Stage)
admin.site.register(Recruitment)


@admin.register(Candidate)
class CandidateAdmin(HiddenFieldsAdminMixin, admin.ModelAdmin):
    """The portal password is set by the product and has no field here."""


admin.site.register(RejectedCandidate)
admin.site.register(RecruitmentSurveyAnswer)
admin.site.register(RecruitmentSurvey)
admin.site.register(CandidateRating)
admin.site.register(SkillZone)
admin.site.register(InterviewSchedule)
admin.site.register(LinkedInAccount, admin_with_secrets("api_token"))
