"""
dynamic_fields/views.py
"""

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from dynamic_fields import forms, models
from dynamic_fields.methods import structured
from horilla.decorators import login_required, permission_required
from horilla.methods import handle_no_permission
from horilla_views.generic.cbv.views import HorillaFormView


@method_decorator(login_required, name="dispatch")
@method_decorator(permission_required("dynamic_fields.add_choice"), name="dispatch")
class ChoiceFormView(HorillaFormView):
    """
    ChoiceFormView
    """

    model = models.DynamicField
    form_class = forms.ChoiceForm
    is_dynamic_create_view = True


@method_decorator(login_required, name="dispatch")
class DynamicFieldFormView(HorillaFormView):
    """
    DynamicFieldFormView
    """

    model = models.DynamicField
    form_class = forms.DynamicFieldForm
    template_name = "dynamic_fields/form.html"
    # dynamic_create_fields = [
    #     ("choices", ChoiceFormView),
    # ]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        setattr(self.form_class, "structured", structured)

    def dispatch(self, request, *args, **kwargs):
        """
        A new field takes the add permission, a saved one the change permission
        """
        action = "change" if kwargs.get("pk") else "add"
        if not request.user.has_perm(f"dynamic_fields.{action}_dynamicfield"):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form: forms.DynamicFieldForm) -> HttpResponse:
        model_path = self.request.GET.get("df_model_path", "")
        if form.is_valid():
            if not form.instance.pk:
                form.instance.model = model_path
            message = _("New field added")
            form.save()

            messages.success(self.request, message)
            return self.HttpResponse("<script>window.location.reload()</script>")
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    permission_required("dynamic_fields.delete_dynamicfield"), name="dispatch"
)
class RemoveDf(View):
    """
    RemoveDf view
    """

    def post(self, *args, **kwargs):
        """
        Post method
        """
        pk = self.request.POST.get("pk", "")
        df = get_object_or_404(models.DynamicField, pk=pk if pk.isdecimal() else 0)
        df.remove_column = True
        df.save()
        return HttpResponse({"type": "success"})
