"""Record, for the links that are open now, whom they serve.

A link keeps working for its candidate: it takes the candidate's address, and at the
bank details step the account it created. When the candidate's address was changed
after the link was sent, the address it was sent to is not known, so it is left empty:
the visitor is asked to contact HR, and HR is told to send the link again.
"""

from django.db import migrations


def bind_open_portals(apps, schema_editor):
    OnboardingPortal = apps.get_model("onboarding", "OnboardingPortal")
    History = apps.get_model("recruitment", "HistoricalCandidate")
    portals = (
        OnboardingPortal._base_manager.filter(used=False, issued_email="")
        .select_related("candidate_id__converted_employee_id__employee_user_id")
        .iterator()
    )
    for portal in portals:
        candidate = portal.candidate_id
        address = (candidate.email or "").strip()
        history = History._base_manager.filter(id=candidate.pk)
        sent = portal.created_at
        since = list(
            history.filter(history_date__gt=sent).values_list("email", flat=True)
            if sent
            else history.values_list("email", flat=True)
        )
        before = sent and (
            history.filter(history_date__lte=sent)
            .order_by("-history_date", "-history_id")
            .values_list("email", flat=True)
            .first()
        )
        if any(
            (email or "").strip().casefold() != address.casefold()
            for email in since + ([before] if before else [])
        ):
            continue
        values = {"issued_email": address}
        employee = candidate.converted_employee_id
        if portal.count >= 3 and employee is not None and employee.is_from_onboarding:
            account = employee.employee_user_id
            if account and account.username.casefold() == address.casefold():
                values["account_id"] = account
        OnboardingPortal._base_manager.filter(pk=portal.pk).update(**values)


class Migration(migrations.Migration):

    dependencies = [
        ("onboarding", "0004_onboardingportal_issued_email_and_account"),
        ("recruitment", "0015_recruitmentvacancy"),
        ("employee", "0012_employee_email_optional"),
    ]

    operations = [
        migrations.RunPython(bind_open_portals, migrations.RunPython.noop),
    ]
