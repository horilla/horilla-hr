"""
context_processor.py

This module is used to register context processor`
"""

from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.urls import path
from django.utils.functional import SimpleLazyObject
from django.utils.translation import gettext_lazy as _

from base.models import (
    Company,
    CompanyLanguageSetting,
    DefaultExportPermission,
    TrackLateComeEarlyOut,
)
from base.settings_cache import cached_context, cached_setting
from base.urls import urlpatterns
from employee.models import EmployeeGeneralSetting, ProfileEditFeature
from horilla.__version__ import __version__
from horilla.decorators import hx_request_required, login_required
from horilla.http.response import HorillaRedirect
from horilla.methods import get_horilla_model_class
from horilla.week import first_day_of_week as _first_day_of_week


def company_icon_url(company):
    """
    The company's logo URL, or "" when it has none.

    FieldFile.url is patched in horilla/models.py to answer "/404/" for an empty
    field; that string must not reach the session or an <img src>.
    """
    icon = getattr(company, "icon", None)
    return icon.url if icon else ""


class AllCompany:
    """
    Dummy class for the "all companies" switcher entry.
    """

    class Urls:
        url = "https://ui-avatars.com/api/?name=All+Company&background=random"

    company = "All Company"
    icon = Urls()
    text = "All companies"
    id = None


class AllMyCompanies(AllCompany):
    """Non-superuser combined view over assignment companies only."""

    class Urls:
        url = "https://ui-avatars.com/api/?name=All+My+Companies&background=random"

    company = "All my companies"
    icon = Urls()
    text = "All my companies"


def get_companies(request):
    """
    Companies for the header switcher.

    With COMPANY_SCOPED_PERMISSIONS on, non-superusers see assignment companies
    plus their work-info company. "All my companies" appears when they hold
    roles in 2+ companies (combined view over those assignment IDs only).
    """
    from base.auth_backends import (
        company_scoped_active,
        get_allowed_company_ids,
        get_assigned_company_ids,
    )

    scoped = (
        company_scoped_active()
        and request.user.is_authenticated
        and not request.user.is_superuser
    )
    allowed_ids = get_allowed_company_ids(request.user) if scoped else None
    assigned_ids = get_assigned_company_ids(request.user) if scoped else None
    all_companies = cached_setting(
        request,
        "companies",
        lambda: [
            (company.id, company.company, company_icon_url(company))
            for company in Company.objects.all()
        ],
    )
    companies = [
        [*company, False]
        for company in all_companies
        if not scoped or company[0] in (allowed_ids or [])
    ]
    if scoped and assigned_ids and len(assigned_ids) >= 2:
        companies = [
            [
                "all",
                "All my companies",
                "https://ui-avatars.com/api/?name=All+My+Companies&background=random",
                False,
            ],
        ] + companies
    elif not scoped:
        companies = [
            [
                "all",
                "All Company",
                "https://ui-avatars.com/api/?name=All+Company&background=random",
                False,
            ],
        ] + companies
    selected_company = request.session.get("selected_company")
    company_selected = False
    if selected_company and selected_company == "all":
        if companies and companies[0][0] == "all":
            companies[0][3] = True
            company_selected = True
    else:
        for company in companies:
            if str(company[0]) == selected_company:
                company[3] = True
                company_selected = True

    if not request.user.is_authenticated:
        show_switcher = False
    elif scoped:
        show_switcher = len(companies) > 1
    else:
        show_switcher = request.user.has_perm("base.change_company")
    return {
        "all_companies": companies,
        "company_selected": company_selected,
        "show_company_switcher": show_switcher,
    }


@login_required
@hx_request_required
def update_selected_company(request):
    """
    This method is used to update the selected company on the session
    """
    from base.auth_backends import (
        company_scoped_active,
        get_allowed_company_ids,
        get_assigned_company_ids,
    )

    company_id = request.GET.get("company_id")
    next_url = request.META.get("HTTP_REFERER") or "/"

    if company_scoped_active() and not request.user.is_superuser:
        allowed = get_allowed_company_ids(request.user)
        assigned = get_assigned_company_ids(request.user)
        if company_id == "all":
            # Combined view over assignment companies only (need 2+ roles)
            target_allowed = len(assigned) >= 2
        else:
            try:
                target_allowed = int(company_id) in allowed
            except (TypeError, ValueError):
                target_allowed = False
        if not target_allowed:
            messages.error(request, _("You do not have access to that company."))
            return HorillaRedirect(request, redirect_to=next_url)
    elif not request.user.has_perm("base.change_company"):
        messages.error(request, _("You do not have permission to switch the company."))
        return HorillaRedirect(request, redirect_to=next_url)
    user = request.user.employee_get
    user_company = getattr(
        getattr(user, "employee_work_info", None), "company_id", None
    )
    request.session["selected_company"] = company_id
    request.session.pop("hlv_selected_ids", None)
    request.session.pop("prev_path", None)
    scoped_all = (
        company_id == "all"
        and company_scoped_active()
        and not request.user.is_superuser
    )
    company = (
        AllMyCompanies()
        if scoped_all
        else (
            AllCompany()
            if company_id == "all"
            else (
                Company.objects.filter(id=company_id).first()
                if Company.objects.filter(id=company_id).first()
                else AllCompany()
            )
        )
    )

    if company_id == "all":
        text = "All my companies" if scoped_all else "All companies"
    elif company_id == user_company:
        text = "My Company"
    else:
        text = "Other Company"

    company = {
        "company": company.company,
        "icon": company_icon_url(company),
        "text": text,
        "id": company.id,
    }
    request.session["selected_company_instance"] = company
    return HorillaRedirect(request, redirect_to=next_url)


urlpatterns.append(
    path(
        "update-selected-company/",
        update_selected_company,
        name="update-selected-company",
    )
)


def white_labelling_company(request):
    white_labelling = getattr(settings, "WHITE_LABELLING", False)
    if white_labelling:
        hq = Company.objects.filter(hq=True).last()
        try:
            company = (
                request.user.employee_get.get_company()
                if request.user.employee_get.get_company()
                else hq
            )
        except:
            company = hq

        return {
            "white_label_company_name": company.company if company else "Horilla",
            "white_label_company": company,
        }
    else:
        return {
            "white_label_company_name": "Horilla",
            "white_label_company": None,
        }


def doc_base_url(request):
    """
    Base domain for in-app help/doc links. Templates build the full link as
    "{{ DOC_BASE_URL }}<path>" so only this one setting needs to change for
    white-labelled deployments.
    """
    return {
        "DOC_BASE_URL": getattr(settings, "DOC_BASE_URL", "https://www.horilla.com")
    }


@cached_context
def resignation_request_enabled(request):
    """
    Check weather resignation_request enabled of not in offboarding
    """
    selected_company = request.session.get("selected_company")
    enabled_resignation_request = False
    first = None
    if apps.is_installed("offboarding"):
        OffboardingGeneralSetting = get_horilla_model_class(
            app_label="offboarding", model="offboardinggeneralsetting"
        )
        if selected_company and selected_company != "all":
            first = OffboardingGeneralSetting.objects.filter(
                company_id=selected_company
            ).first()
        else:
            first = OffboardingGeneralSetting.objects.first()
    if first:
        enabled_resignation_request = first.resignation_request
    return {"enabled_resignation_request": enabled_resignation_request}


@cached_context
def timerunner_enabled(request):
    """
    Whether Time Runner (at-work tracker) is enabled for the selected company.
    Prefers the company-specific AttendanceGeneralSetting, then the global
    (company_id=None) row, then defaults to enabled.
    """
    enabled_timerunner = True
    if apps.is_installed("attendance"):
        AttendanceGeneralSetting = get_horilla_model_class(
            app_label="attendance", model="attendancegeneralsetting"
        )
        selected_company = request.session.get("selected_company")
        if selected_company and selected_company != "all":
            company = Company.objects.filter(id=selected_company).first()
        else:
            company = None
        setting = AttendanceGeneralSetting.objects.filter(company_id=company).first()
        if not setting and company is not None:
            setting = AttendanceGeneralSetting.objects.filter(company_id=None).first()
        if setting:
            enabled_timerunner = setting.time_runner
    return {"enabled_timerunner": enabled_timerunner}


@cached_context
def intial_notice_period(request):
    """
    Check weather resignation_request enabled of not in offboarding
    """
    initial = 30
    first = None
    if apps.is_installed("payroll"):
        PayrollGeneralSetting = get_horilla_model_class(
            app_label="payroll", model="payrollgeneralsetting"
        )
        selected_company = request.session.get("selected_company")
        if selected_company and selected_company != "all":
            first = PayrollGeneralSetting.objects.filter(
                company_id=selected_company
            ).first()
            if not first:
                first = PayrollGeneralSetting.objects.filter(company_id=None).first()
        else:
            first = PayrollGeneralSetting.objects.first()
    if first:
        initial = first.notice_period
    return {"get_initial_notice_period": initial}


def check_candidate_recruitment_setting(request):
    """
    This method is used to resolve the RecruitmentGeneralSetting for the current request
    """
    if hasattr(request, "_recruitment_general_setting_cache"):
        return request._recruitment_general_setting_cache

    RecruitmentGeneralSetting = get_horilla_model_class(
        app_label="recruitment", model="recruitmentgeneralsetting"
    )
    candidate_id = request.session.get("candidate_id")
    setting = None
    # Anonymous candidate sessions never carry selected_company, so resolve via
    # the candidate's own company instead of the company_id IS NULL fallback.
    if not request.user.is_authenticated and candidate_id:
        Candidate = get_horilla_model_class(app_label="recruitment", model="candidate")
        candidate = Candidate.objects.filter(pk=candidate_id).first()
        company_id = getattr(
            getattr(candidate, "recruitment_id", None), "company_id_id", None
        )
        if company_id:
            setting = RecruitmentGeneralSetting.objects.filter(
                company_id_id=company_id
            ).first()
        if not setting:
            setting = RecruitmentGeneralSetting.objects.filter(
                company_id__isnull=True
            ).first()
    else:
        selected_company = request.session.get("selected_company")
        if selected_company and selected_company != "all":
            setting = RecruitmentGeneralSetting.objects.filter(
                company_id_id=selected_company
            ).first()
        else:
            setting = RecruitmentGeneralSetting.objects.filter(
                company_id__isnull=True
            ).first()

    request._recruitment_general_setting_cache = setting
    return setting


def check_candidate_self_tracking(request):
    """
    This method is used to get the candidate self tracking is enabled or not
    """

    def _resolve():
        if not apps.is_installed("recruitment"):
            return False
        first = check_candidate_recruitment_setting(request)
        return bool(first and first.candidate_self_tracking)

    return {"check_candidate_self_tracking": SimpleLazyObject(_resolve)}


def check_candidate_self_tracking_rating(request):
    """
    This method is used to check enabled/disabled of rating option
    """

    def _resolve():
        if not apps.is_installed("recruitment"):
            return False
        first = check_candidate_recruitment_setting(request)
        return bool(first and first.show_overall_rating)

    return {"check_candidate_self_tracking_rating": SimpleLazyObject(_resolve)}


def get_default_probation_period(request):
    """
    This method is used to get the default probation period (in days) used
    to auto-fill a candidate's probation end date from their joining date
    """

    def _resolve():
        default = 90
        if not apps.is_installed("recruitment"):
            return default
        first = check_candidate_recruitment_setting(request)
        if first and first.default_probation_period is not None:
            return first.default_probation_period
        return default

    return {"get_default_probation_period": SimpleLazyObject(_resolve)}


@cached_context
def get_initial_prefix(request):
    """
    This method is used to get the initial prefix
    """
    settings = EmployeeGeneralSetting.objects.first()
    instance_id = None
    prefix = "PEP"
    if settings:
        instance_id = settings.id
        prefix = settings.badge_id_prefix
    return {"get_initial_prefix": prefix, "prefix_instance_id": instance_id}


def biometric_app_exists(request):
    from django.conf import settings

    biometric_app_exists = "biometric" in settings.INSTALLED_APPS
    return {"biometric_app_exists": biometric_app_exists}


@cached_context
def enable_late_come_early_out_tracking(request):
    if request is None:
        tracking = TrackLateComeEarlyOut.objects.first()
        enable = tracking.is_enable if tracking else True
        return {"tracking": enable, "late_come_early_out_tracking": enable}
    selected_company = request.session.get("selected_company")
    if selected_company == "all":
        company = None
    else:
        company = Company.objects.filter(id=selected_company).first()

    tracking = TrackLateComeEarlyOut.objects.filter(company_id=company).first()
    enable = tracking.is_enable if tracking else True
    return {"tracking": enable, "late_come_early_out_tracking": enable}


def enable_profile_edit(request):
    from accessibility.accessibility import ACCESSBILITY_FEATURE

    def _resolve():
        profile_edit = ProfileEditFeature.objects.filter().first()
        return bool(profile_edit and profile_edit.is_enabled)

    # Only the lookup is cached: each worker still has to register the feature below.
    enable = cached_setting(request, "profile_edit_enabled", _resolve)
    if enable:
        if not any(item[0] == "profile_edit" for item in ACCESSBILITY_FEATURE):
            ACCESSBILITY_FEATURE.append(("profile_edit", _("Profile Edit Access")))

    return {"profile_edit_enabled": enable}


def export_access_enabled(request):
    """
    Exposes whether the "Default Export Access" setting is enabled for
    the user's current company, so templates can decide whether to show
    export buttons/menu options without requiring per-view context.
    Superusers always see export actions regardless of the setting.
    """
    if request.user.is_superuser:
        return {"export_access_enabled": True}
    return _company_export_access(request)


@cached_context
def _company_export_access(request):
    selected_company = request.session.get("selected_company")
    if not selected_company or selected_company == "all":
        company = None
    else:
        company = Company.objects.filter(id=selected_company).first()

    setting = DefaultExportPermission.objects.filter(company_id=company).first()
    enabled = setting is None or bool(setting.is_enabled)
    return {"export_access_enabled": enabled}


@cached_context
def navbar_languages(request):
    """
    Exposes the list of languages available in the navbar language
    switcher for the user's current company. The switcher is only shown
    when a company has explicitly enabled more than one language; with
    zero or one language enabled, there is nothing to switch to, so it
    stays hidden.
    """
    selected_company = request.session.get("selected_company")
    if not selected_company or selected_company == "all":
        company = None
    else:
        company = Company.objects.filter(id=selected_company).first()

    setting = CompanyLanguageSetting.objects.filter(company_id=company).first()
    if setting and setting.enabled_languages:
        enabled_codes = set(setting.enabled_languages)
        languages = [
            language for language in settings.LANGUAGES if language[0] in enabled_codes
        ]
        if len(languages) > 1:
            return {"navbar_languages": languages, "show_language_switcher": True}

    return {"navbar_languages": [], "show_language_switcher": False}


def horilla_version(request):
    """
    Expose the running product version to every template.

    Until now `horilla/__version__.py` was read only by the build -- the Docker
    label, and the CI check that the tag matches it. Nothing showed it to the
    people running the product, so "which version are you on?" could not be
    answered from the screen. Support threads answered it with a branch name,
    which spans several releases and cannot say whether a given security fix is
    present.

    Deliberately not added to `/health/` or `/ready/`: both are unauthenticated
    and publicly reachable, and a version string there hands any scanner the
    exact set of advisories that apply.
    """
    return {"horilla_version": __version__}


def first_day_of_week(request):
    """
    Exposes settings.HORILLA_FIRST_DAY_OF_WEEK (0 = Sunday ... 6 = Saturday,
    Monday when unset or invalid) so the dashboards' "This Week" presets
    start the week on the same day as the server-side filters.
    """
    return {"first_day_of_week": _first_day_of_week()}
