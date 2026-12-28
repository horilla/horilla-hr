import datetime
from typing import Any

from django import forms
from django.apps import apps
from django.contrib import messages
from django.http import HttpResponse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from base.templatetags.horillafilters import is_asset_fine_enabled
from employee.models import Employee
from horilla.company_scope import work_where_held
from horilla.http.response import HorillaRedirect
from horilla.methods import get_horilla_model_class, handle_no_permission
from horilla_views.cbv_methods import login_required
from horilla_views.generic.cbv.views import HorillaFormView
from payroll.forms.component_forms import AssetFineForm, LoanAccountForm
from payroll.models.models import LoanAccount


@method_decorator(login_required, name="dispatch")
class AssetFineFormView(HorillaFormView):
    """
    form view for create asset assign form
    """

    model = LoanAccount
    form_class = AssetFineForm
    new_display_title = _("Asset Fine")

    def dispatch(self, request, *args, **kwargs):
        if not is_asset_fine_enabled(request):
            return HorillaRedirect(request, message=_("Asset fine is not enabled."))
        # a fine becomes deductions on someone's payslips, so it is an HR action,
        # as the button that opens this form already assumes
        if not request.user.has_perm("payroll.add_loanaccount"):
            return handle_no_permission(request)
        work_where_held(request.user, "payroll.add_loanaccount")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form: AssetFineForm) -> HttpResponse:
        if apps.is_installed("asset"):
            Asset = get_horilla_model_class(app_label="asset", model="asset")
        asset_id = self.request.GET["asset_id"]
        employee_id = self.request.GET["employee_id"]
        asset = Asset.objects.get(id=asset_id)
        employee = Employee.objects.get(id=employee_id)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.employee_id = employee
            instance.type = "fine"
            instance.provided_date = datetime.date.today()
            instance.asset_id = asset
            instance.save()
            messages.success(self.request, _("Asset fine added"))
            return HttpResponse(
                "<script>$('#dynamicCreateModal').toggleClass('oh-modal--show'); $('#reloadMessagesButton').click()</script>"
            )
        return super().form_valid(form)
