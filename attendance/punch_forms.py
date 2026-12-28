"""Forms of the Punch Restrictions settings: locations, networks and treatments, plus the company defaults."""

import ipaddress

from django import forms
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from base.models import (
    AllowedNetwork,
    AttendanceAllowedIP,
    Company,
    Department,
    EmployeeShift,
    JobPosition,
    JobRole,
    PunchScopedModel,
    PunchTreatment,
    WorkType,
    split_networks,
    validate_ip_networks,
)
from employee.models import Employee
from geofencing.models import GeoFencing, GeoFencingScope, GeoLocation
from horilla.company_scope import companies_to_choose

PICKER = {"class": "oh-select oh-select-2 w-100", "style": "width:100%"}


class CompanyAwareSelectMultiple(forms.SelectMultiple):
    """
    A multiple select whose options say which companies they belong to (``data-companies``), so the form can
    switch off the ones of any company other than the one chosen. An option tied to no company is open to all.
    """

    def create_option(
        self, name, value, label, selected, index, subindex=None, attrs=None
    ):
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )
        instance = getattr(value, "instance", None)
        if instance is not None:
            option["attrs"]["data-companies"] = ",".join(
                str(c.pk) for c in instance.company_id.all()
            )
        return option


def belongs_to(item, company):
    """True when ``item`` (a department, shift, ...) is open to ``company``: tied to it, or to no company at all."""
    linked = [c.pk for c in item.company_id.all()]
    return not linked or company.pk in linked


# form field -> (queryset, label); the same five groups on every rule
GROUPS = {
    "departments": (Department, _("Departments")),
    "job_positions": (JobPosition, _("Job Positions")),
    "job_roles": (JobRole, _("Job Roles")),
    "shifts": (EmployeeShift, _("Shifts")),
    "work_types": (WorkType, _("Work Types")),
}


class _RuleForm(forms.ModelForm):
    """
    What every rule shares. The company is always required. The groups and the employees are optional: with
    nothing picked a rule reaches the whole company (see ``PunchScopedModel``).
    """

    company_id = forms.ModelChoiceField(
        queryset=Company.objects.none(),
        required=True,
        label=_("Company"),
        empty_label=_("Select A Company"),
        widget=forms.Select(
            attrs={"class": "oh-select oh-select-2 w-100", "style": "width:100%"}
        ),
    )
    employees = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.none(), required=False, label=_("Employees")
    )
    excluded_employees = forms.ModelMultipleChoiceField(
        queryset=Employee.objects.none(),
        required=False,
        label=_("Excluded Employees"),
        help_text=_(
            "Employees to leave out of the groups chosen above. Available once a group is chosen."
        ),
    )

    def __init__(self, *args, company=None, **kwargs):
        """``company`` is the company selected in the session: when there is one, nothing can be made for another."""
        super().__init__(*args, **kwargs)
        self.fields["company_id"].queryset = companies_to_choose().order_by("company")
        if company is not None and not self.instance.pk:
            self.fields["company_id"].queryset = Company.objects.filter(pk=company.pk)
            self.fields["company_id"].empty_label = None
            self.fields["company_id"].disabled = True
            self.initial["company_id"] = company.pk
        if self.fields["company_id"].disabled:
            # a locked company is shown as a locked box, not as a search box
            self.fields["company_id"].widget.attrs["class"] = "oh-select w-100"
        for name, (model, label) in GROUPS.items():
            self.fields[name] = forms.ModelMultipleChoiceField(
                queryset=model.objects.all().prefetch_related("company_id"),
                required=False,
                label=label,
                widget=CompanyAwareSelectMultiple(attrs=PICKER),
            )
        everyone = Employee.objects.filter(is_active=True)
        if self.instance.pk:  # with the people the rule already names
            named = Q(pk__in=self.instance.employees.values("pk")) | Q(
                pk__in=self.instance.excluded_employees.values("pk")
            )
            everyone = (
                Employee.objects.entire()
                .filter(is_active=True)
                .filter(named | Q(pk__in=everyone.order_by().values("pk")))
            )
        self.fields["employees"].queryset = everyone
        self.fields["employees"].widget = forms.MultipleHiddenInput()
        # the choices to leave out are filled in live from the groups chosen (an employee list can be long), so
        # only the ones already chosen are drawn; any active employee is still accepted when saving
        excluded = self.fields["excluded_employees"]
        excluded.queryset = everyone
        excluded.widget = forms.SelectMultiple(attrs={**PICKER, "data-exclusion": "1"})
        chosen = (
            self.data.getlist("excluded_employees")
            if self.is_bound
            else (
                [e.pk for e in self.instance.excluded_employees.all()]
                if self.instance.pk
                else []
            )
        )
        excluded.widget.choices = [
            (e.pk, e.get_full_name())
            for e in everyone.filter(pk__in=[c for c in chosen if str(c).isdigit()])
        ]
        has_group = (
            any(self.data.getlist(name) for name in GROUPS)
            if self.is_bound
            else bool(
                self.instance.pk
                and any(getattr(self.instance, name).exists() for name in GROUPS)
            )
        )
        if not has_group:
            excluded.widget.attrs["disabled"] = (
                "disabled"  # switched on once a group is chosen
            )
        if self.instance.pk:
            # a rule stays with its company: its employees were picked from that company
            self.fields["company_id"].disabled = True
            self.fields["company_id"].widget.attrs["class"] = "oh-select w-100"
            # the groups and employees are declared here, not in Meta.fields, so a ModelForm does not
            # fill them in or save them by itself
            for name in PunchScopedModel.PREFETCH:
                self.initial.setdefault(
                    name,
                    list(getattr(self.instance, name).values_list("pk", flat=True)),
                )

    def _save_m2m(self):
        super()._save_m2m()
        for name in PunchScopedModel.PREFETCH:
            getattr(self.instance, name).set(self.cleaned_data.get(name) or [])

    def clean(self):
        cleaned = super().clean()
        company = cleaned.get("company_id") or getattr(
            self.instance, "company_id", None
        )
        if company is not None:
            for name in GROUPS:
                strangers = [
                    str(item)
                    for item in cleaned.get(name) or []
                    if not belongs_to(item, company)
                ]
                if strangers:
                    self.add_error(
                        name,
                        _("Not available to %(company)s: %(items)s")
                        % {"company": company.company, "items": ", ".join(strangers)},
                    )
        excluded = cleaned.get("excluded_employees")
        if excluded:
            both = [
                e.get_full_name()
                for e in excluded
                if e in (cleaned.get("employees") or [])
            ]
            if both:
                self.add_error(
                    "excluded_employees",
                    _("Picked and excluded at once: %(names)s")
                    % {"names": ", ".join(both)},
                )
        return cleaned

    def _of_the_company(self, employees):
        company = self.cleaned_data.get("company_id") or getattr(
            self.instance, "company_id", None
        )
        if company is None or not employees:
            return employees
        strangers = [
            e
            for e in employees
            if getattr(getattr(e, "employee_work_info", None), "company_id_id", None)
            != company.pk
        ]
        if strangers:
            raise forms.ValidationError(_("Pick employees of the chosen company only."))
        return employees

    def clean_employees(self):
        return self._of_the_company(self.cleaned_data.get("employees"))

    def clean_excluded_employees(self):
        return self._of_the_company(self.cleaned_data.get("excluded_employees"))


class GeoLocationForm(_RuleForm):
    class Meta:
        model = GeoLocation
        fields = [
            "company_id",
            "name",
            "latitude",
            "longitude",
            "radius_in_meters",
            "unrestricted_out",
            "is_active",
        ]


class AllowedNetworkForm(_RuleForm):
    class Meta:
        model = AllowedNetwork
        fields = ["company_id", "label", "network", "unrestricted_out", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # the page checks the list as it is typed (see punch_rule_form.html); the server checks it again
        self.fields["network"].widget.attrs["data-ip-list"] = "1"
        self.fields["network"].widget.attrs[
            "placeholder"
        ] = "10.0.20.65, 203.0.113.0/24"

    def clean_network(self):
        """Every entry checked as typed (an empty one is a mistake), then tidied: one space after each comma, each once."""
        typed = self.cleaned_data["network"]
        validate_ip_networks(typed)
        return ", ".join(dict.fromkeys(split_networks(typed)))


class PunchTreatmentForm(_RuleForm):
    class Meta:
        model = PunchTreatment
        fields = ["company_id", "mode", "check_ip_on_mobile", "face_mode", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["mode"].widget.attrs.update({"class": "oh-select w-100"})
        self.fields["face_mode"].widget.attrs.update({"class": "oh-select w-100"})
        # a form that does not mention it keeps the treatment following the company setting
        self.fields["face_mode"].required = False

    def clean_face_mode(self):
        return self.cleaned_data.get("face_mode") or PunchTreatment.FACE_INHERIT


class DefaultFenceFieldsForm(forms.ModelForm):
    """The company's own default fence as it always was: the place, the radius and whether it is on."""

    class Meta:
        model = GeoFencing
        fields = ["latitude", "longitude", "radius_in_meters", "start"]
        labels = {"start": _("Active")}


class DefaultFenceForm(_RuleForm):
    """
    The default fence of a company, edited like any other location: its place and radius, and the groups and
    employees it applies to. Who it applies to is kept in a ``GeoFencingScope`` beside the fence; a fence
    narrowed to nobody in particular has no scope row and applies to the whole company, as before.
    """

    class Meta:
        model = GeoFencingScope
        fields = ["company_id", "unrestricted_out"]

    def __init__(self, *args, fence, **kwargs):
        self.fence = fence
        try:
            scope = fence.scope
        except GeoFencingScope.DoesNotExist:
            scope = GeoFencingScope(fence=fence, company_id=fence.company_id)
        # the company of a default is the company it belongs to
        super().__init__(*args, instance=scope, company=fence.company_id, **kwargs)
        fields = DefaultFenceFieldsForm(instance=fence)
        for name in DefaultFenceFieldsForm._meta.fields:
            self.fields[name] = fields.fields[name]
            self.initial.setdefault(name, getattr(fence, name))
        self.order_fields(
            ["company_id", *DefaultFenceFieldsForm._meta.fields, "unrestricted_out"]
        )
        self.fence_form = (
            DefaultFenceFieldsForm(self.data, instance=fence) if self.is_bound else None
        )

    def clean(self):
        cleaned = super().clean()
        if self.fence_form is not None and not self.fence_form.is_valid():
            for name, errors in self.fence_form.errors.items():
                self.add_error(name if name in self.fields else None, errors)
        return cleaned

    def save(self, commit=True):
        self.fence_form.save()
        scope = super().save(commit=False)
        scope.fence = self.fence
        scope.company_id = self.fence.company_id
        scope.save()
        self._save_m2m()
        narrowed = any(
            getattr(scope, name).exists() for name in PunchScopedModel.PREFETCH
        )
        if not narrowed and not scope.unrestricted_out:
            scope.delete()  # nothing narrows it and it asks for nothing more: the fence is the company's, as it was
        return self.fence


class DefaultIpListForm(forms.Form):
    """The company's own default list of addresses and ranges, one per line, and whether it is on."""

    addresses = forms.CharField(
        required=False,
        label=_("Allowed IP Addresses Or Networks"),
        help_text=_(
            "One address or range per line, or several separated by commas, for example 203.0.113.0/24."
        ),
        widget=forms.Textarea(
            attrs={"rows": 6, "class": "form-control oh-input", "data-ip-list": "1"}
        ),
    )
    unrestricted_out = forms.BooleanField(
        required=False,
        label=_("Unrestricted Check Out"),
        help_text=_(
            "When On, Only Checking In Has To Be On These Networks; Checking Out Is Allowed From Anywhere."
        ),
    )
    is_enabled = forms.BooleanField(required=False, label=_("Active"))

    def __init__(self, *args, instance=None, **kwargs):
        self.instance = instance
        if instance is not None and not args and "initial" not in kwargs:
            kwargs["initial"] = {
                "addresses": "\n".join(
                    (instance.additional_data or {}).get("allowed_ips", [])
                ),
                "unrestricted_out": bool(
                    (instance.additional_data or {}).get("unrestricted_out")
                ),
                "is_enabled": instance.is_enabled,
            }
        super().__init__(*args, **kwargs)

    def clean_addresses(self):
        entries = []
        for line in self.cleaned_data["addresses"].replace(",", "\n").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ipaddress.ip_network(line, strict=False)
            except ValueError:
                raise forms.ValidationError(
                    _("Invalid IP address or network prefix: %(value)s")
                    % {"value": line}
                )
            if line not in entries:
                entries.append(line)
        return entries

    def save(self):
        rule: AttendanceAllowedIP = self.instance
        data = dict(rule.additional_data or {})
        data["allowed_ips"] = self.cleaned_data["addresses"]
        data["unrestricted_out"] = bool(self.cleaned_data["unrestricted_out"])
        rule.additional_data = data
        rule.is_enabled = self.cleaned_data["is_enabled"]
        rule.save()
        return rule
