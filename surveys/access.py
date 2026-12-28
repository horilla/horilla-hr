from horilla.company_scope import holds_permission_on

"""Who may do what with a survey.

The module permissions cover HR; a survey's managers may see its results and
send reminders without them, like offboarding managers.
"""


def can_manage(user, survey):
    if holds_permission_on(user, "surveys.change_survey", survey):
        return True
    try:
        return survey.managers.filter(pk=user.employee_get.pk).exists()
    except Exception:
        return False


def can_view(user, survey):
    return holds_permission_on(user, "surveys.view_survey", survey) or can_manage(
        user, survey
    )


def can_view_results(user, survey):
    if holds_permission_on(user, "surveys.view_surveyresponse", survey):
        return True
    return can_manage(user, survey)
