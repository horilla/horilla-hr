"""
The Punch Restrictions settings: locations (Geofencing), networks (IP Restriction) and punch treatments.

Each has its own page under Attendance settings: a Create button and the instances already created, no
standing form. Creating or editing one is a three-step form, as for a payroll allowance: its details and
company (the company is always required), the groups it applies to (department, job position, job role,
shift, work type; all optional), and the employees, picked from a table. A rule with nothing assigned reaches
the whole company; employees picked are always reached.

The company's default fence and default IP list, set up before these pages existed, are listed as "Default"
rows and edited in place. How the rules are applied is decided in ``attendance.methods.punch_restrictions``.
"""

import json

from django.apps import apps
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q, prefetch_related_objects
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_http_methods

from attendance.methods.punch_restrictions import (
    network_checked_on_mobile,
    set_network_checked_on_mobile,
)
from attendance.methods.utils import get_client_ip
from attendance.punch_forms import (
    GROUPS,
    AllowedNetworkForm,
    DefaultFenceFieldsForm,
    DefaultFenceForm,
    DefaultIpListForm,
    GeoLocationForm,
    PunchTreatmentForm,
)
from base.methods import get_session_company
from base.models import (
    AllowedNetwork,
    AttendanceAllowedIP,
    Company,
    EmployeePunchTreatment,
    PunchTreatment,
)
from employee.models import Employee
from horilla.company_scope import (
    may_write_company,
    may_write_record,
    rows_in_company,
    work_where_held,
)
from horilla.decorators import hx_request_required, login_required, permission_required

# Who may manage each kind: the permission that already guards its sibling setting.
PERMISSION = {
    "location": "geofencing.add_geofencing",
    "network": "attendance.add_attendance",
    "treatment": "attendance.add_attendance",
}
FORM = {
    "location": GeoLocationForm,
    "network": AllowedNetworkForm,
    "treatment": PunchTreatmentForm,
}
TITLE = {
    "location": _("Location"),
    "network": _("Network"),
    "treatment": _("Treatment"),
}
VIA = {
    "departments": _("Department"),
    "job_positions": _("Job Position"),
    "job_roles": _("Job Role"),
    "shifts": _("Shift"),
    "work_types": _("Work Type"),
}
PAGE_SIZE = 40
MATCHED_LIMIT = 30  # employees offered to leave out of the groups; the rest are reached by searching the table


def _reload():
    """
    Say that a change was made. The page closes the form and reloads only the list, not the whole page (see
    ``_punch_section.html``); the response itself is empty.
    """
    response = HttpResponse("")
    response["HX-Trigger"] = "punchListChanged"
    return response


def _model(kind):
    if kind == "location":
        from geofencing.models import GeoLocation

        return GeoLocation
    return {"network": AllowedNetwork, "treatment": PunchTreatment}[kind]


def _check(request, kind):
    """404 for an unknown kind; a refusal response for a user who may not manage it; else None."""
    if kind not in PERMISSION:
        raise Http404
    if kind == "location" and not apps.is_installed("geofencing"):
        raise Http404
    if not request.user.has_perm(PERMISSION[kind]):
        return HttpResponse(_("You Do Not Have Permission To Manage This."), status=403)
    work_where_held(request.user, PERMISSION[kind])
    return None


# ---------------------------------------------------------------- what the pages list
def _company_name(company):
    return company.company if company is not None else _("All Companies")


def _out_free(detail, unrestricted_out):
    """``detail`` with a note that checking out is not restricted, when it is not."""
    return f"{detail} · {_('Unrestricted Check Out')}" if unrestricted_out else detail


def _describe(kind, rule):
    if kind == "location":
        return _out_free(
            f"{rule.latitude}, {rule.longitude} · {rule.radius_in_meters} m",
            rule.unrestricted_out,
        )
    if kind == "network":
        return _out_free(rule.network, rule.unrestricted_out)
    detail = rule.get_mode_display()
    if rule.check_ip_on_mobile:
        detail += " · " + str(_("Network Checked On Mobile"))
    if rule.face_mode != PunchTreatment.FACE_INHERIT:
        detail += " · " + str(rule.get_face_mode_display())
    return detail


def _with_a_company(people, company=None):
    """
    The active employees of ``company`` (of every company when it is None). An employee with no company is
    left out everywhere on these pages: no place or network can reach them.
    """
    people = people.filter(is_active=True, employee_work_info__company_id__isnull=False)
    return rows_in_company(people, company, "employee_work_info__company_id")


def _company_head_count(company):
    """The active employees of ``company``; of every company when it is None."""
    return _with_a_company(Employee.objects.entire(), company).count()


def _company_head_ids(company):
    return set(
        _with_a_company(Employee.objects.entire(), company).values_list("pk", flat=True)
    )


def _rule_entries(kind, company, within=None):
    """The rules of ``kind``; with ``within`` (employee ids), only the ones that reach any of those."""
    model = _model(kind)
    rules = rows_in_company(model.objects.entire(), company)
    entries = []
    for rule in (
        rules.select_related("company_id")
        .prefetch_related(*model.PREFETCH)
        .order_by("id")
    ):
        if within is not None and rule.reached_ids().isdisjoint(within):
            continue
        entries.append(
            {
                "default": False,
                "pk": rule.pk,
                "name": getattr(rule, "name", None)
                or getattr(rule, "label", None)
                or _("Treatment"),
                "company": _company_name(rule.company_id),
                "detail": _describe(kind, rule),
                "applies_to": rule.applies_to_summary(),
                "reach": rule.reach_count(),
                "active": rule.is_active,
            }
        )
    return entries


def _default_entries(kind, company, within=None):
    """
    The default fence and the default IP list of a company, listed as rows that are edited in place. With
    ``within`` (employee ids), only the ones that reach any of those.
    """
    entries = []
    if kind == "location":
        from geofencing.models import GeoFencing

        fences = GeoFencing.objects.all().select_related("company_id", "scope")
        if company is not None:
            own = fences.filter(company_id=company)
            fences = own if own.exists() else fences.filter(company_id__isnull=True)
        else:
            fences = rows_in_company(fences, None, shared=True)
        for fence in fences.order_by("id"):
            scope = getattr(fence, "scope", None)
            if scope is not None:
                prefetch_related_objects([scope], *scope.PREFETCH)
            if within is not None:
                reached = (
                    scope.reached_ids()
                    if scope
                    else _company_head_ids(fence.company_id)
                )
                if reached.isdisjoint(within):
                    continue
            entries.append(
                {
                    "default": True,
                    "shared": fence.company_id is None,
                    "pk": fence.pk,
                    "name": _("Default Location"),
                    "company": _company_name(fence.company_id),
                    "detail": _out_free(
                        f"{fence.latitude}, {fence.longitude} · {fence.radius_in_meters} m",
                        bool(scope and scope.unrestricted_out),
                    ),
                    "applies_to": (
                        scope.applies_to_summary()
                        if scope
                        else _company_name(fence.company_id)
                    ),
                    "reach": (
                        scope.reach_count()
                        if scope
                        else _company_head_count(fence.company_id)
                    ),
                    "active": fence.start,
                }
            )
    elif kind == "network":
        rules = rows_in_company(
            AttendanceAllowedIP.objects.all().select_related("company_id"),
            company,
            shared=company is None,
        )
        for rule in rules.order_by("id"):
            addresses = (rule.additional_data or {}).get("allowed_ips", [])
            if not addresses and not rule.is_enabled:
                continue
            shown = ", ".join(addresses[:3]) + (
                f" +{len(addresses) - 3}" if len(addresses) > 3 else ""
            )
            if within is not None and _company_head_ids(rule.company_id).isdisjoint(
                within
            ):
                continue
            entries.append(
                {
                    "default": True,
                    "shared": rule.company_id is None,
                    "pk": rule.pk,
                    "name": _("Default IP List"),
                    "company": _company_name(rule.company_id),
                    "detail": _out_free(
                        shown or "-",
                        (rule.additional_data or {}).get("unrestricted_out"),
                    ),
                    "applies_to": _company_name(rule.company_id),
                    "reach": _company_head_count(rule.company_id),
                    "active": rule.is_enabled,
                }
            )
    return entries


@login_required
@permission_required("geofencing.add_geofencing")
def geofencing_settings_view(request):
    """Geofencing: the company default and the locations created."""
    if not apps.is_installed("geofencing"):
        raise Http404
    return render(
        request,
        "attendance/settings/geofencing.html",
        {},
    )


@login_required
@permission_required("attendance.add_attendance")
def ip_restriction_settings_view(request):
    """IP Restriction: the company default list and the networks created."""
    company = get_session_company(request)
    return render(
        request,
        "attendance/settings/ip_restriction.html",
        {
            "your_address": get_client_ip(request),
            "company": company,
            "checked_on_mobile": company is not None
            and network_checked_on_mobile(company),
        },
    )


@login_required
@require_http_methods(["POST"])
def network_on_mobile_set(request):
    """The switch of the IP Restriction page, for the selected company: do its networks count for the mobile app?"""
    refused = _check(request, "network")
    if refused:
        return refused
    company = get_session_company(request)
    if company is None or not may_write_company(request.user, company):
        messages.error(request, _("Select a company to change this setting."))
        return redirect("ip-restriction-settings")
    checked = request.POST.get("check_ip_on_mobile") == "on"
    set_network_checked_on_mobile(company, checked)
    messages.success(
        request,
        (
            _("The Network Is Now Checked On Mobile Punches Too.")
            if checked
            else _("The Network Is No Longer Checked On Mobile Punches.")
        ),
    )
    return redirect("ip-restriction-settings")


@login_required
@permission_required("attendance.add_attendance")
def punch_treatments_settings_view(request):
    """Punch Treatments: how location and network checks are combined."""
    return render(
        request,
        "attendance/settings/punch_treatments.html",
        {},
    )


# ---------------------------------------------------------------- the three-step form
def _scoped(kind, company, pk):
    """One rule, or a 404: a rule of another company is not found."""
    rules = _model(kind).objects.entire().filter(pk=pk)
    rule = rows_in_company(rules, company).first()
    if rule is None:
        raise Http404
    return rule


def _wizard(request, kind, form, pk, picked, **extra):
    return render(
        request,
        "attendance/settings/punch_rule_form.html",
        {
            "kind": kind,
            "title": TITLE[kind],
            "form": form,
            "pk": pk,
            "details": [
                form[name]
                for name in form.fields
                if name not in GROUPS
                and name not in ("company_id", "employees", "excluded_employees")
            ],
            "company_field": form["company_id"],
            "groups": [form[name] for name in GROUPS],
            "excluded": form["excluded_employees"],
            "picked": picked,
            **extra,
        },
    )


@login_required
@hx_request_required
@require_http_methods(["GET", "POST"])
def punch_rule_form(request, kind, pk=None):
    """Create or edit one rule, in a modal."""
    refused = _check(request, kind)
    if refused:
        return refused
    session_company = get_session_company(request)
    instance = _scoped(kind, session_company, pk) if pk else None

    if request.method == "POST":
        form = FORM[kind](request.POST, instance=instance, company=session_company)
        posted = request.POST.get("company_id")
        if session_company is not None and posted and posted != str(session_company.pk):
            # nothing is made for another company than the one selected
            form.is_valid()
            form.add_error(
                None, _("You can only create entries for the selected company.")
            )
            return _wizard(request, kind, form, pk, request.POST.getlist("employees"))
        if form.is_valid():
            form.save()
            messages.success(request, _("Saved successfully."))
            return _reload()
        return _wizard(request, kind, form, pk, request.POST.getlist("employees"))

    form = FORM[kind](instance=instance, company=session_company)
    picked = [str(e.pk) for e in instance.employees.all()] if instance else []
    return _wizard(request, kind, form, pk, picked)


@login_required
@require_http_methods(["POST"])
def punch_rule_employees(request):
    """
    What the form's employee steps need, for the employees of the chosen company and the groups picked so far.
    ``named`` are the employees ticked in the table (always reached) and ``excluded`` the ones left out of the
    groups (never reached). By default it answers with table rows; ``count_only`` with just the counts, ``ids_only``
    with the ids the select-all box ticks, and ``matched_json`` with the employees the groups reach, for the
    exclusion picker.
    """
    refused = _check(request, request.POST.get("kind", ""))
    if refused:
        return refused
    company = Company.objects.filter(pk=request.POST.get("company") or 0).first()
    if company is None or not may_write_company(request.user, company):
        # no company yet, or another company than the one being worked in: nobody is listed
        nobody = {"X-Total": "0", "X-Reached": "0", "X-Next": ""}
        if request.POST.get("ids_only"):
            return JsonResponse({"ids": []}, headers=nobody)
        if request.POST.get("matched_json"):
            return JsonResponse({"results": [], "truncated": False}, headers=nobody)
        if request.POST.get("count_only"):
            return HttpResponse("", headers=nobody)
        response = render(
            request,
            "attendance/settings/_punch_employee_rows.html",
            {"rows": [], "no_company": True},
        )
        for header, value in nobody.items():
            response[header] = value
        return response

    employees = Employee.objects.entire().filter(
        is_active=True, employee_work_info__company_id=company
    )
    columns = {
        "departments": "department_id",
        "job_positions": "job_position_id",
        "job_roles": "job_role_id",
        "shifts": "shift_id",
        "work_types": "work_type_id",
    }
    groups = {
        name: [v for v in request.POST.getlist(name) if v.isdigit()] for name in columns
    }
    groups = {name: ids for name, ids in groups.items() if ids}
    matched = employees
    for name, ids in groups.items():
        matched = matched.filter(**{f"employee_work_info__{columns[name]}__in": ids})
    matched_ids = set(matched.values_list("pk", flat=True)) if groups else set()
    named_ids = {int(v) for v in request.POST.getlist("named") if v.isdigit()}
    excluded_ids = {int(v) for v in request.POST.getlist("excluded") if v.isdigit()}
    reached_by_groups = matched_ids - excluded_ids
    total = employees.count()
    everyone = not groups and not named_ids
    if everyone:
        # nothing narrows it: every employee of the company is reached, bar the ones left out
        left_out = set(
            employees.filter(pk__in=excluded_ids).values_list("pk", flat=True)
        )
        reached = total - len(left_out)
    else:
        left_out = excluded_ids & matched_ids
        reached = len(reached_by_groups | named_ids)
    headers = {"X-Total": str(total), "X-Reached": str(reached), "X-Next": ""}

    if request.POST.get("count_only"):
        return HttpResponse("", headers=headers)
    if request.POST.get("matched_json"):
        # the employees the groups reach, searched and paged for the excluded-employees picker
        people = matched.order_by("employee_first_name", "employee_last_name", "pk")
        only = _ids(request.POST.get("only", ""))
        if only:
            people = people.filter(pk__in=only)
        term = request.POST.get("q", "").strip()
        if term:
            people = people.filter(
                Q(employee_first_name__icontains=term)
                | Q(employee_last_name__icontains=term)
                | Q(badge_id__icontains=term)
            )
        pages = Paginator(people, MATCHED_LIMIT)
        number = (
            int(request.POST.get("page") or 1)
            if str(request.POST.get("page") or "1").isdigit()
            else 1
        )
        if number > pages.num_pages:
            return JsonResponse({"results": [], "more": False}, headers=headers)
        page = pages.page(number)
        return JsonResponse(
            {
                "results": [
                    {
                        "id": e.pk,
                        "text": (
                            f"{e.get_full_name()} ({e.badge_id})"
                            if e.badge_id
                            else e.get_full_name()
                        ),
                    }
                    for e in page.object_list
                ],
                "more": page.has_next(),
            },
            headers=headers,
        )

    search = request.POST.get("q", "").strip()
    listing = employees.select_related(
        "employee_work_info__department_id", "employee_work_info__job_position_id"
    ).order_by("employee_first_name", "employee_last_name", "pk")
    if search:
        listing = listing.filter(
            Q(employee_first_name__icontains=search)
            | Q(employee_last_name__icontains=search)
            | Q(badge_id__icontains=search)
        )
    if request.POST.get("ids_only"):
        blocked = set() if everyone else reached_by_groups | excluded_ids
        tickable = listing.exclude(pk__in=blocked).values_list("pk", flat=True)
        return JsonResponse({"ids": list(tickable)}, headers=headers)

    page = Paginator(listing, PAGE_SIZE).get_page(request.POST.get("page") or 1)
    response = render(
        request,
        "attendance/settings/_punch_employee_rows.html",
        {
            "rows": page.object_list,
            "matched": reached_by_groups,
            "excluded": left_out,
            "everyone": everyone,
            "readonly": bool(request.POST.get("readonly")),
            "via": ", ".join(str(VIA[name]) for name in groups),
            "company_name": company.company,
        },
    )
    response["X-Total"] = headers["X-Total"]
    response["X-Reached"] = headers["X-Reached"]
    response["X-Next"] = str(page.next_page_number()) if page.has_next() else ""
    return response


# ---------------------------------------------------------------- the treatment of each employee
def _session_employees(request):
    """The active employees the user may work with: the selected company's, or everyone's under All Companies."""
    return _with_a_company(Employee.objects.entire(), get_session_company(request))


def _saved(message):
    response = HttpResponse("")
    response["HX-Trigger"] = json.dumps({"punchTreatmentSaved": str(message)})
    return response


@login_required
@hx_request_required
@require_http_methods(["POST"])
def punch_treatment_set(request, pk):
    """Set the treatment of one employee, from the select in the list."""
    refused = _check(request, "treatment")
    if refused:
        return refused
    employee = get_object_or_404(_session_employees(request), pk=pk)
    mode = request.POST.get("mode")
    if mode not in dict(PunchTreatment.MODE_CHOICES):
        return HttpResponse(_("Choose A Treatment From The List."), status=400)
    EmployeePunchTreatment.objects.entire().update_or_create(
        employee_id=employee, defaults={"mode": mode}
    )
    return _saved(_("Treatment Saved."))


def _ids(text):
    """Employee ids from ``1,2,3`` or a JSON list."""
    cleaned = text.replace("[", "").replace("]", "").replace('"', "")
    return [int(value) for value in cleaned.split(",") if value.strip().isdigit()]


def split_row_ids(tokens):
    """
    The rows picked in a list of entries, as ``(entry ids, default ids)``. A company default is picked as
    ``default-<id>``, an entry created as its plain id.
    """
    entries, defaults = [], []
    for token in tokens:
        text = str(token).strip()
        if text.isdigit():
            entries.append(int(text))
        elif text.startswith("default-") and text[len("default-") :].isdigit():
            defaults.append(int(text[len("default-") :]))
    return entries, defaults


def set_active_for(kind, tokens, active, company, shared=False):
    """
    Switch the rows picked on or off, and return how many there were. Only the entries and defaults of
    ``company`` are touched, or without one those of the companies the caller works with; with ``shared`` also
    the defaults of all companies.
    """
    entries, defaults = split_row_ids(tokens)
    rules = _model(kind).objects.entire().filter(pk__in=entries)
    rules = rows_in_company(rules, company)
    count = rules.update(is_active=active)
    if kind == "location":
        from geofencing.models import GeoFencing

        fences = GeoFencing.objects.filter(pk__in=defaults)
        fences = rows_in_company(fences, company, shared=shared)
        count += fences.update(start=active)
    elif kind == "network":
        lists = AttendanceAllowedIP.objects.filter(pk__in=defaults)
        lists = rows_in_company(lists, company, shared=shared)
        count += lists.update(is_enabled=active)
    return count


def set_treatment_for(employees, mode):
    """Give every employee in ``employees`` the treatment ``mode``; returns how many there were."""
    chosen = list(employees.values_list("pk", flat=True))
    records = EmployeePunchTreatment.objects.entire()
    records.filter(employee_id__in=chosen).update(mode=mode)
    have = set(
        records.filter(employee_id__in=chosen).values_list("employee_id", flat=True)
    )
    EmployeePunchTreatment.objects.bulk_create(
        [
            EmployeePunchTreatment(employee_id_id=pk, mode=mode)
            for pk in chosen
            if pk not in have
        ]
    )
    return len(chosen)


# ---------------------------------------------------------------- the company defaults and delete
def _default_instance(kind, pk, company):
    """The default fence or default IP list, or a 404."""
    if kind == "location":
        from geofencing.models import GeoFencing

        model = GeoFencing
    elif kind == "network":
        model = AttendanceAllowedIP
    else:
        raise Http404
    rows = model.objects.filter(pk=pk)
    row = rows_in_company(rows, company, shared=True).first()
    if row is None:
        raise Http404
    return row


def _default_of_all(request, row):
    """The refusal for a default of all companies, for who may not write for each of them."""
    if may_write_record(request.user, row):
        return None
    return HttpResponse(
        _("This entry applies to all companies. Add one for your own company instead."),
        status=403,
    )


@login_required
@hx_request_required
@require_http_methods(["GET", "POST"])
def punch_default_form(request, kind, pk):
    """Edit the company's default fence or default IP list, in place."""
    refused = _check(request, kind)
    if refused:
        return refused
    row = _default_instance(kind, pk, get_session_company(request))
    refused = _default_of_all(request, row)
    if refused:
        return refused
    if kind == "location" and row.company_id_id:
        # a company's own default: edited like any other location, with the groups and employees it applies to
        form = DefaultFenceForm(request.POST or None, fence=row)
        if request.method == "POST" and form.is_valid():
            form.save()
            messages.success(request, _("Saved successfully."))
            return _reload()
        scope = form.instance if form.instance.pk else None
        picked = (
            request.POST.getlist("employees")
            if request.method == "POST"
            else ([str(e.pk) for e in scope.employees.all()] if scope else [])
        )
        return _wizard(
            request,
            kind,
            form,
            pk,
            picked,
            is_default=True,
            title=_("Default Location"),
        )
    if kind == "location":
        form = DefaultFenceFieldsForm(request.POST or None, instance=row)
    else:
        form = DefaultIpListForm(request.POST or None, instance=row)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Saved successfully."))
        return _reload()
    # the same three steps as any entry; the company and the employees are the company's own, read only
    return render(
        request,
        "attendance/settings/punch_rule_form.html",
        {
            "kind": kind,
            "title": (
                _("Default Location") if kind == "location" else _("Default IP List")
            ),
            "form": form,
            "pk": pk,
            "is_default": True,
            "default_readonly": True,
            "details": list(form.visible_fields()),
            "company": _company_name(row.company_id),
            "default_company_pk": row.company_id_id or "",
            "picked": [],
        },
    )


@login_required
@hx_request_required
@require_http_methods(["POST"])
def punch_default_delete(request, kind, pk):
    """Remove the company's default fence, or empty and switch off its default IP list."""
    refused = _check(request, kind)
    if refused:
        return refused
    row = _default_instance(kind, pk, get_session_company(request))
    refused = _default_of_all(request, row)
    if refused:
        return refused
    if kind == "location":
        row.delete()
    else:
        row.additional_data = {"allowed_ips": []}
        row.is_enabled = False
        row.save()
    messages.success(request, _("Removed successfully."))
    return _reload()


@login_required
@hx_request_required
@require_http_methods(["POST"])
def punch_rule_delete(request, kind, pk):
    """Remove one rule. The company defaults are not touched."""
    refused = _check(request, kind)
    if refused:
        return refused
    _scoped(kind, get_session_company(request), pk).delete()
    messages.success(request, _("Removed successfully."))
    return _reload()
