"""
employee/accessibility.py

Employee accessibility related methods and functionalites
"""

from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext_lazy as _

from accessibility.accessibility import accessibility_features
from accessibility.filters import AccessibilityFilter
from accessibility.models import DefaultAccessibility
from employee.models import Employee
from horilla.decorators import hx_request_required, login_required, permission_required


@login_required
@permission_required("auth.change_permission")
def user_accessibility(request):
    """
    User accessibility method
    """
    if request.POST:
        feature = request.POST["feature"]
        accessibility = DefaultAccessibility.objects.filter(feature=feature).first()
        accessibility = accessibility if accessibility else DefaultAccessibility()
        accessibility.feature = feature
        accessibility.filter = dict(request.POST)
        accessibility.exclude_all = bool(request.POST.get("exclude_all"))
        accessibility.save()
        employees = AccessibilityFilter(data=accessibility.filter).qs
        accessibility.employees.set(employees)

        if len(request.POST.keys()) > 1:
            messages.success(request, _("Accessibility filter saved"))
        else:
            messages.info(request, _("All filter cleared"))

        return HttpResponse("<script>$('#reloadMessagesButton').click()</script>")

    accessibility_filter = AccessibilityFilter()
    return render(
        request,
        "accessibility/accessibility.html",
        {
            "accessibility": accessibility_features(),
            "accessibility_filter": accessibility_filter,
        },
    )


@login_required
@hx_request_required
@permission_required("auth.change_permission")
def load_accessibility_form(request):
    feature = request.GET.get("feature")

    accessibility = DefaultAccessibility.objects.filter(feature=feature).first()

    filter_data = {}
    exclude_all = False

    if accessibility:
        filter_data = accessibility.filter or {}
        exclude_all = accessibility.exclude_all

    filterset = AccessibilityFilter(
        data=filter_data if filter_data else None,
        queryset=Employee.objects.all(),
    )

    return render(
        request,
        "accessibility/accessibility_form.html",
        {
            "filter": filterset,
            "display": dict(accessibility_features()).get(feature),
            "feature": feature,
            "exclude_all": exclude_all,
        },
    )


@login_required
@hx_request_required
@permission_required("auth.change_permission")
def get_accessibility_data(request):
    """
    Save accessibility filter method
    """
    feature = request.GET.get("feature")
    if not feature:
        return JsonResponse("", safe=False)
    accessibility = DefaultAccessibility.objects.filter(feature=feature).first()
    if not accessibility:
        return JsonResponse("", safe=False)
    return JsonResponse(accessibility.filter)
