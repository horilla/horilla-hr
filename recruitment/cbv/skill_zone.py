"""
this page is handling the cbv methods of talent pool page
"""

from django.contrib import messages
from django.http import HttpResponse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from horilla.company_scope import rows_or_own
from horilla.decorators import hx_request_required
from horilla.http import HorillaRedirect
from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import login_required
from horilla_views.generic.cbv.views import HorillaFormView, HorillaListView
from recruitment.cbv_decorators import manager_can_enter
from recruitment.filters import SkillZoneCandidateFilter
from recruitment.forms import (
    SkillZoneCandidateForm,
    SkillZoneCreateForm,
    TalentPoolRecruitForm,
)
from recruitment.methods import (
    can_manage_candidate,
    can_manage_talent_pool,
    can_view_candidate,
    manageable_candidates,
    visible_pool_candidates,
)
from recruitment.models import Candidate, Recruitment, SkillZone, SkillZoneCandidate


@method_decorator(login_required, name="dispatch")
@method_decorator(manager_can_enter("recruitment.add_skillzone"), name="dispatch")
class SkillZoneFormView(HorillaFormView):
    """
    form view for create talent pool
    """

    form_class = SkillZoneCreateForm
    model = SkillZone
    new_display_title = _("Create Talent Pool")

    def dispatch(self, request, *args, **kwargs):
        pool = SkillZone.objects.filter(pk=kwargs.get("pk")).first()
        if pool is not None and not can_manage_talent_pool(
            request, pool, "recruitment.change_skillzone"
        ):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.form.instance.pk:
            self.form_class.verbose_name = _("Update Talent Pool")

        return context

    def form_valid(self, form: SkillZoneCreateForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                message = _("Talent Pool updated successfully.")
            else:
                message = _("Talent Pool created successfully")
            form.save()

            messages.success(self.request, _(message))
            return self.HttpResponse(script="$('.filterButton').first().click();")
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter("recruitment.add_skillzonecandidate"), name="dispatch"
)
class SkillZoneCandidateFormView(HorillaFormView):
    """
    form view for create talent pool candidate
    """

    form_class = SkillZoneCandidateForm
    model = SkillZoneCandidate
    new_display_title = _("Add Candidate to Talent Pool")

    def dispatch(self, request, *args, **kwargs):
        entry = SkillZoneCandidate.objects.filter(pk=kwargs.get("pk")).first()
        if entry is not None and not can_manage_candidate(
            request, entry.candidate_id, self.get_perm()
        ):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def get_perm(self):
        action = "change" if self.kwargs.get("pk") else "add"
        return f"recruitment.{action}_skillzonecandidate"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        id = self.kwargs.get("sz_id")
        self.form.fields["skill_zone_id"].initial = id
        self.form.fields["candidate_id"].queryset = manageable_candidates(
            self.request,
            self.get_perm(),
            self.form.fields["candidate_id"].queryset,
        )
        if cand_id := self.request.GET.get("candidate"):
            self.form.fields["candidate_id"].queryset = self.form.fields[
                "candidate_id"
            ].queryset.filter(id=cand_id)

        # if self.form.instance.pk:
        #     self.form_class.verbose_name = _("Update Talent Pool")
        return context

    def form_valid(self, form: SkillZoneCandidateForm) -> HttpResponse:
        if form.is_valid():
            chosen = form.cleaned_data["candidate_id"]
            # an edit names one candidate, a new entry several
            chosen = [chosen] if isinstance(chosen, Candidate) else chosen
            chosen = {candidate.pk for candidate in chosen}
            allowed = manageable_candidates(self.request, self.get_perm()).filter(
                pk__in=chosen
            )
            if chosen - set(allowed.values_list("pk", flat=True)):
                return handle_no_permission(self.request)
            if form.instance.pk:
                message = _("Candidate updated successfully.")
            else:
                message = _("Candidate added successfully.")
            form.save(commit=True)
            messages.success(self.request, _(message))
            return self.HttpResponse(script="$('.filterButton').first().click();")
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(hx_request_required, name="dispatch")
@method_decorator(
    manager_can_enter("recruitment.view_skillzonecandidate"), name="dispatch"
)
class TalentPoolRecruitFormView(HorillaFormView):
    """
    Form view to add a talent pool candidate to a recruitment.
    """

    form_class = TalentPoolRecruitForm
    model = SkillZoneCandidate
    new_display_title = _("Add to Recruitment")
    write_rule = "a recruitment the user adds candidates to or manages"

    def dispatch(self, request, *args, **kwargs):
        """
        Allow only a talent pool entry the user can see, and a user who can
        add candidates.

        Parameters:
            request: the current request.

        Returns:
            HttpResponse: the form, or a refusal.
        """
        self.entry = (
            visible_pool_candidates(request.user)
            .filter(pk=kwargs.get("sz_cand_id"))
            .first()
        )
        if self.entry is None:
            messages.error(request, _("Candidate not found."))
            return HorillaRedirect(request)
        open_now = Recruitment.objects.filter(is_active=True, closed=False)
        employee = getattr(request.user, "employee_get", None)
        self.recruitments = rows_or_own(
            request.user,
            open_now,
            (
                open_now.filter(recruitment_managers=employee)
                if employee
                else open_now.none()
            ),
            "recruitment.add_candidate",
        )
        if (
            not request.user.has_perm("recruitment.add_candidate")
            and not self.recruitments.exists()
        ):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def init_form(self, *args, data=None, files=None, instance=None, **kwargs):
        """
        Build the form for the talent pool entry.

        Parameters:
            data: the posted data.
            files: the posted files.
            instance: not used.

        Returns:
            TalentPoolRecruitForm: the form.
        """
        return self.form_class(
            data,
            files,
            candidate=self.entry.candidate_id,
            recruitments=self.recruitments,
        )

    def form_valid(self, form: TalentPoolRecruitForm) -> HttpResponse:
        """
        Create the candidate and close the modal.

        Parameters:
            form: the submitted form.

        Returns:
            HttpResponse: the modal closing script.
        """
        if form.is_valid():
            form.save()
            messages.success(self.request, _("Candidate added to the recruitment."))
            return self.HttpResponse()
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    manager_can_enter("recruitment.add_skillzonecandidate"), name="dispatch"
)
class SkillZoneProfileListView(HorillaListView):
    """
    Talent Pool Candidate profile List View
    """

    model = SkillZoneCandidate
    filter_class = SkillZoneCandidateFilter
    show_filter_tags = False
    filter_selected = False
    bulk_select_option = False
    template_name = "skill_zone/candidate_profile_tab.html"
    show_toggle_form = False

    columns = [
        (_("Title"), "skill_zone_id__title"),
        "added_on",
        "reason",
    ]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Fixed (not auto-random) so pagination/sort/search requests - which
        # all hx-target="#{{view_id}}" from generic/horilla_list_table.html -
        # can be recognized in get_template_names() below and answered with
        # just that fragment. Without this, every such request re-renders the
        # full tab (header + Add button included) and htmx's outerHTML swap
        # dumps that whole response in place of the table, duplicating the
        # header on each page/sort/search click.
        self.view_id = "skillZoneCandidateList"

    def dispatch(self, request, *args, **kwargs):
        candidate = Candidate.objects.filter(pk=kwargs.get("pk")).first()
        if candidate is not None and not can_view_candidate(request.user, candidate):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    def get_template_names(self):
        if self.request.headers.get("HX-Target") == self.view_id:
            return ["generic/horilla_list_table.html"]
        return [self.template_name]

    def get_queryset(self):
        qureryset = super().get_queryset()
        cand_id = self.kwargs.get("pk")
        return qureryset.filter(candidate_id=cand_id)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["candidate"] = Candidate.objects.get(id=self.kwargs.get("pk"))
        return context
