"""
Answers of anonymous surveys that came in with an earlier version: the account that
was signed in, the time of day, and the time on the invitation are removed. The answers
stay as they are.
"""

from django.db import migrations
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


class Migration(migrations.Migration):
    dependencies = [("surveys", "0002_survey_library")]

    operations = [
        migrations.RunPython(forget_who_answered, migrations.RunPython.noop),
    ]
