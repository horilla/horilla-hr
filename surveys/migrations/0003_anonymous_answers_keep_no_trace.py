"""
Answers of anonymous surveys that came in with an earlier version: the account that
was signed in, the time of day, and the time on the invitation are removed. The answers
stay as they are.

Answers of anonymous surveys are shown in groups: a survey that has enough of them starts
with all of them shown, one that has fewer waits for the rest of the first group.
"""

from django.conf import settings
from django.db import migrations, models
from django.db.models import F
from django.utils import timezone


def _is_a_day(moment):
    """Already cut to a day, in the time zone of whoever answered."""
    return not (moment.microsecond or moment.second or moment.minute % 15)


def forget_who_answered(apps, schema_editor):
    # An answer that still knows its invitation came in while the survey was not
    # anonymous: it is left alone.
    responses = apps.get_model("surveys", "SurveyResponse")._base_manager.filter(
        survey__is_anonymous=True, is_draft=False, invitation__isnull=True
    )
    dated = responses.filter(submitted_at__isnull=False)
    for pk, moment in list(dated.values_list("pk", "submitted_at")):
        if not _is_a_day(moment):
            day = timezone.localtime(moment).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            responses.filter(pk=pk).update(submitted_at=day)
    dated.update(created_at=F("submitted_at"), started_at=F("submitted_at"))
    responses.update(created_by=None, modified_by=None)
    apps.get_model("surveys", "SurveyInvitation")._base_manager.filter(
        survey__is_anonymous=True, status="submitted", response__isnull=True
    ).update(submitted_at=None)


def release_answers(apps, schema_editor):
    minimum = max(getattr(settings, "HORILLA_SURVEY_MIN_ANONYMOUS_ANSWERS", 3), 1)
    responses = apps.get_model("surveys", "SurveyResponse")._base_manager.filter(
        survey__is_anonymous=True, is_draft=False, is_released=False
    )
    counts = responses.order_by().values("survey").annotate(n=models.Count("pk"))
    enough = [row["survey"] for row in counts if row["n"] >= minimum]
    responses.filter(survey__in=enough).update(is_released=True)


class Migration(migrations.Migration):
    dependencies = [("surveys", "0002_survey_library")]

    operations = [
        migrations.AlterModelOptions(
            name="surveyanswer",
            options={
                "verbose_name": "Survey answer",
                "verbose_name_plural": "Survey answers",
            },
        ),
        migrations.AddField(
            model_name="surveyresponse",
            name="is_released",
            field=models.BooleanField(
                default=False, editable=False, verbose_name="Shown in the results"
            ),
        ),
        migrations.RunPython(forget_who_answered, migrations.RunPython.noop),
        migrations.RunPython(release_answers, migrations.RunPython.noop),
    ]
