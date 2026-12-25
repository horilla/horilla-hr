"""
Reverting a record to an earlier state from its history.

A revert is an edit. It is allowed only for the models listed here, and it
goes through the edit form of that model: the same permission, the same
fields and the same validation as an edit on the screen. Columns the form
does not offer, and the fields the rule names as fixed, are left as they are.
"""

from dataclasses import dataclass

from django.apps import apps
from django.contrib import messages
from django.forms.models import model_to_dict
from django.utils.module_loading import import_string
from django.utils.translation import gettext as _
from simple_history.utils import get_history_model_for_model

from horilla_views.generic.cbv.history import HorillaHistoryView
from horilla_views.generic.cbv.views import HorillaFormView


@dataclass(frozen=True)
class RevertRule:
    """The edit form of a model and the check its edit screen makes."""

    form: str
    allowed: str
    # Fields a revert never changes: they keep the value of the record as it
    # is now. The permission is checked on the record as it is now, so every
    # field that decides who may edit the record belongs here.
    fixed: tuple


# "app_label.modelname" -> rule. A model that is not listed cannot be reverted.
REVERT_RULES = {
    "pms.employeekeyresult": RevertRule(
        form="pms.forms.EmployeeKeyResultForm",
        allowed="pms.access.can_edit_employee_key_result",
        fixed=("employee_objective_id",),
    ),
}


def revert_rule(model):
    """The revert rule of a model, or None when it has none."""
    if model is None or not apps.is_installed(model._meta.app_label):
        return None
    return REVERT_RULES.get(model._meta.label_lower)


def can_revert(user, instance) -> bool:
    """True when the user may edit this record through its form."""
    rule = revert_rule(type(instance))
    if rule is None:
        return False
    return bool(import_string(rule.allowed)(user, instance))


def revert_form(instance, snapshot):
    """
    The edit form of the record, filled with the values of the snapshot.
    None when the model has no revert rule.
    """
    rule = revert_rule(type(instance))
    if rule is None:
        return None
    form_class = import_string(rule.form)
    names = list(form_class(instance=instance).fields)
    values = model_to_dict(snapshot, fields=names)
    values.update(model_to_dict(instance, fields=[n for n in names if n in rule.fixed]))
    data = {name: "" if value is None else value for name, value in values.items()}
    return form_class(data, instance=instance)


class HistoryRevertView(HorillaHistoryView):
    """Writes an earlier state of a record back through its edit form."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        self.model = self._resolve_model(request)
        instance = (
            self.get_queryset().filter(pk=kwargs.get("pk")).first()
            if revert_rule(self.model)
            else None
        )
        if instance is None or not can_revert(request.user, instance):
            messages.info(request, _("You don't have permission."))
            return HorillaFormView.HttpResponse()
        history = (
            get_history_model_for_model(self.model)
            .objects.filter(history_id=kwargs.get("history_id"), id=instance.pk)
            .first()
        )
        if history is None:
            messages.error(request, _("History record not found."))
            return HorillaFormView.HttpResponse()
        form = revert_form(instance, history.instance)
        if not form.is_valid():
            messages.error(
                request,
                _("This earlier state is no longer valid and cannot be restored."),
            )
            return HorillaFormView.HttpResponse()
        form.save()
        messages.success(request, _("History reverted"))
        return HorillaFormView.HttpResponse()
