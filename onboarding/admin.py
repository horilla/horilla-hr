from django.contrib import admin

from horilla.secret_fields import admin_with_secrets
from onboarding.models import (
    CandidateStage,
    CandidateTask,
    OnboardingPortal,
    OnboardingStage,
    OnboardingTask,
)

admin.site.register(OnboardingStage)
admin.site.register(OnboardingTask)
admin.site.register(CandidateStage)
admin.site.register(CandidateTask)
admin.site.register(OnboardingPortal, admin_with_secrets("token"))
