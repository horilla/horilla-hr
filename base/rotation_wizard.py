"""Multi-step rotation setup: the form, the objects it builds and the forecast preview."""

from datetime import date, datetime, timedelta

from django import forms
from django.db import transaction
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from base.methods import WEEKDAY_NAMES, get_company_leave_dates
from base.models import (
    DAY,
    EmployeeShift,
    EmployeeShiftSchedule,
    RotatingShift,
    RotatingShiftAssign,
)
from base.rotation import (
    OFF,
    REST_MODES,
    cycle_entries,
    cycle_ids,
    owns_weekoffs,
    parse_rule,
    rotation_days,
    validate_rule,
)
from employee.filters import EmployeeFilter
from employee.models import Employee
from horilla_widgets.widgets.horilla_multi_select_field import HorillaMultiSelectField
from horilla_widgets.widgets.select_widgets import HorillaMultiSelectWidget

UNITS = [
    ("days", _("Calendar Days")),
    ("workdays", _("Working Days")),
    ("weekly", _("Every Week On A Weekday")),
    ("monthly", _("Every Month On A Day")),
]
UNIT_BASED_ON = {
    "days": "after",
    "workdays": "workdays",
    "weekly": "weekly",
    "monthly": "monthly",
}
BASED_ON_UNIT = {value: key for key, value in UNIT_BASED_ON.items()}
WEEKOFF_PATTERNS = [
    ("shift", _("Follow Each Shift's Weekly Schedule")),
    ("fixed", _("Fixed Weekdays")),
    ("weeks", _("Chosen Weeks Of The Month")),
    ("work_rest", _("Work A Few Days, Then Rest")),
    ("before_switch", _("Rest Days Before Each Shift Change")),
    ("after_switch", _("Rest Days After Each Shift Change")),
    ("cycle", _("Week-Offs From The Shift Cycle")),
    ("company", _("Company Weekly Off Days")),
    ("none", _("No Week-Offs")),
]
WEEKDAY_CHOICES = [
    (str(number), label)
    for number, label in enumerate(
        [
            _("Monday"),
            _("Tuesday"),
            _("Wednesday"),
            _("Thursday"),
            _("Friday"),
            _("Saturday"),
            _("Sunday"),
        ]
    )
]
WEEK_CHOICES = [
    ("0", _("First")),
    ("1", _("Second")),
    ("2", _("Third")),
    ("3", _("Fourth")),
    ("4", _("Fifth")),
]
STAGGER_CHOICES = [
    ("same", _("Everyone Starts On The First Shift")),
    ("step", _("Each Member Starts One Shift Later")),
]
FORECAST_WEEKS = [
    ("2", _("2 Weeks")),
    ("4", _("4 Weeks")),
    ("6", _("6 Weeks")),
    ("8", _("8 Weeks")),
]
FORECAST_UNTIL_END = ("until", _("Until End Date"))
MAX_FORECAST_DAYS = 182
MONTH_DAYS = [(str(number), str(number)) for number in range(1, 32)] + [
    ("last", _("Last Day"))
]
MAX_RUN = 6
MIN_REST_HOURS = 11
SWATCHES = [
    ("#e8f0fe", "#3a5bbf"),
    ("#ede7f6", "#5e35b1"),
    ("#e0f2f1", "#00695c"),
    ("#fff8e1", "#8d6e00"),
    ("#fce4ec", "#ad1457"),
    ("#e8f5e9", "#2e7d32"),
]


class RotationWizardForm(forms.Form):
    """
    The four steps of a rotation: details, shift cycle, week-off rules and review.

    The shifts of the cycle are posted as repeated ``shifts`` fields, each with a
    matching ``block_days`` field, in the order the person works them.
    """

    name = forms.CharField(
        max_length=50,
        label=_("Rotation Name"),
        help_text=_("Choose A Saved Rotation Or Type A New Name."),
    )
    start_date = forms.DateField(
        label=_("Start Date"),
        initial=date.today,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    end_date = forms.DateField(
        label=_("End Date"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text=_("Leave empty to rotate until the rotation is archived."),
    )
    forecast_weeks = forms.ChoiceField(
        label=_("Forecast Length"),
        choices=FORECAST_WEEKS + [FORECAST_UNTIL_END],
        initial="4",
        required=False,
    )
    saved_rotation = forms.ModelChoiceField(
        label=_("Use A Saved Shift Cycle"),
        queryset=RotatingShift.objects.none(),
        required=False,
        widget=forms.HiddenInput,
    )
    unit = forms.ChoiceField(
        label=_("Shift Changes Every"), choices=UNITS, initial="days"
    )
    rotate_after_day = forms.IntegerField(
        label=_("Number Of Days"), min_value=1, max_value=366, initial=7, required=False
    )
    rotate_every_weekend = forms.ChoiceField(
        label=_("Change On"),
        choices=DAY,
        initial="monday",
        required=False,
    )
    rotate_every = forms.ChoiceField(
        label=_("Change On Day"), choices=MONTH_DAYS, initial="1", required=False
    )
    rest_on_change = forms.BooleanField(
        label=_("Week Off Day When The Shift Changes"), required=False
    )
    stagger = forms.ChoiceField(
        label=_("Where Members Start"),
        choices=STAGGER_CHOICES,
        initial="same",
        required=False,
    )
    resolve = forms.CharField(required=False, widget=forms.HiddenInput)
    weekoff = forms.ChoiceField(
        label=_("Week-Off Pattern"), choices=WEEKOFF_PATTERNS, initial="shift"
    )
    weekoff_days = forms.MultipleChoiceField(
        label=_("Week-Off Days"),
        choices=WEEKDAY_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    weekoff_weeks = forms.MultipleChoiceField(
        label=_("Weeks Of The Month"),
        choices=WEEK_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Leave empty for every week."),
    )
    work_days = forms.IntegerField(
        label=_("Working Days"), min_value=1, max_value=366, initial=5, required=False
    )
    rest_days = forms.IntegerField(
        label=_("Rest Days"), min_value=1, max_value=366, initial=2, required=False
    )
    weekoff_stagger_days = forms.IntegerField(
        label=_("Move Each Member's Cycle By (Days)"),
        min_value=0,
        max_value=366,
        initial=0,
        required=False,
    )

    def __init__(
        self, *args, employees=None, revise=None, preview=False, user=None, **kwargs
    ):
        self.revise = revise
        self.preview = preview
        self.user = user
        self.conflicts = []
        self.moves = []
        if revise is not None:
            employees = Employee.objects.filter(pk=revise.employee_id_id)
            kwargs["initial"] = {
                **initial_from(revise),
                **(kwargs.get("initial") or {}),
            }
        super().__init__(*args, **kwargs)
        self.fields["saved_rotation"].queryset = RotatingShift.objects.all()
        self.fields["employee_id"] = HorillaMultiSelectField(
            queryset=(
                employees
                if employees is not None
                else Employee.objects.filter(
                    employee_work_info__isnull=False, is_active=True
                )
            ),
            widget=HorillaMultiSelectWidget(
                filter_route_name="employee-widget-filter",
                filter_class=EmployeeFilter,
                filter_instance_context_name="f",
                filter_template_path="employee_filters.html",
            ),
            label=_("Employees"),
            required=False,
        )
        self.field_order = ["name", "employee_id"]
        self.order_fields(self.field_order)
        self.shift_rows = self._shift_rows()

    @property
    def shift_choices(self):
        """
        The shifts a cycle may use.

        Returns:
            queryset of EmployeeShift.
        """
        return EmployeeShift.objects.all().order_by("employee_shift")

    def _shift_rows(self):
        """
        The shift rows to show, from the posted data or two empty rows.

        Returns:
            list of dicts with the chosen shift id and its days.
        """
        if self.is_bound:
            shifts = self.data.getlist("shifts")
            days = self.data.getlist("block_days")
            days += [""] * (len(shifts) - len(days))
            rows = [
                {"shift": shift, "days": days[index]}
                for index, shift in enumerate(shifts)
            ]
        else:
            rows = []
        initial = self.initial.get("shift_rows")
        if not rows and initial:
            rows = list(initial)
        while len(rows) < 2:
            rows.append({"shift": "", "days": ""})
        return rows

    def _cycle(self):
        """
        The cycle posted: shift ids and the days of each, in order.

        Returns:
            tuple of (shift ids, days per shift) as lists; days entries may be empty text.
        """
        picked = [
            (shift, days)
            for shift, days in zip(
                self.data.getlist("shifts"),
                self.data.getlist("block_days")
                + [""] * len(self.data.getlist("shifts")),
            )
            if shift
        ]
        return [shift for shift, _days in picked], [days for _shift, days in picked]

    def _saved_by_name(self, cleaned):
        """
        The saved rotation the name picks, if any; a new name picks none.

        Parameters:
            cleaned: the cleaned data, updated with the saved rotation and its name.

        Returns:
            the RotatingShift or None.
        """
        saved = cleaned.get("saved_rotation")
        name = (cleaned.get("name") or "").strip()
        if saved is None and name and self.revise is None:
            # Older versions saved a copy on every edit: the newest copy is the one in use.
            saved = (
                RotatingShift.objects.filter(name__iexact=name).order_by("-pk").first()
            )
        if saved is not None and self.revise is None:
            cleaned["saved_rotation"] = saved
            cleaned["name"] = saved.name
        return saved

    def clean(self):
        cleaned = super().clean()
        today = date.today()
        saved = self._saved_by_name(cleaned)
        self._clean_dates(cleaned, today)
        self._clean_members(cleaned, today)
        if saved is None:
            self._clean_cycle(cleaned)
        unit = cleaned.get("unit")
        if (
            unit in ("days", "workdays")
            and not cleaned.get("rotate_after_day")
            and not (saved is None and cleaned.get("block_days"))
        ):
            self.add_error("rotate_after_day", _("Enter the number of days."))
        if unit == "weekly" and not cleaned.get("rotate_every_weekend"):
            self.add_error("rotate_every_weekend", _("Choose a weekday."))
        if unit == "monthly" and not cleaned.get("rotate_every"):
            self.add_error("rotate_every", _("Choose a day of the month."))
        if saved is None:
            self._clean_rule(cleaned)
        return cleaned

    def _clean_dates(self, cleaned, today):
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        if start and start < today and self.revise is not None:
            self.add_error(
                "start_date", _("Date must be greater than or equal to today")
            )
        if start and end and end < start:
            self.add_error(
                "end_date", _("The end date cannot be before the start date.")
            )

    def _clean_members(self, cleaned, today):
        members = list(cleaned.get("employee_id") or [])
        if not members:
            self.add_error("employee_id", _("Choose at least one employee."))
            return
        busy = {}
        for assign in (
            RotatingShiftAssign.objects.entire()
            .filter(employee_id__in=members, is_active=True)
            .exclude(valid_to__lt=today)
            .exclude(pk=self.revise.pk if self.revise is not None else None)
            .select_related("employee_id", "rotating_shift_id")
            .order_by("start_date", "pk")
        ):
            busy[assign.employee_id_id] = assign
        left_out, unresolved = set(), False
        for employee in members:
            assign = busy.get(employee.pk)
            if assign is None:
                continue
            choice = (
                self.data.get(f"conflict_{employee.pk}", "") if self.is_bound else ""
            )
            self.conflicts.append(
                {"employee": employee, "assign": assign, "choice": choice}
            )
            if choice == "skip":
                left_out.add(employee.pk)
            elif choice == "move":
                self.moves.append(assign)
            else:
                unresolved = True
        if unresolved:
            self.add_error(
                "resolve",
                _(
                    "Some of these people are already on a rotation. Choose what to do with each."
                ),
            )
        remaining = [member for member in members if member.pk not in left_out]
        if not remaining and not unresolved:
            self.add_error("employee_id", _("Choose at least one employee."))
        cleaned["employee_id"] = remaining

    def _clean_cycle(self, cleaned):
        ids, days = self._cycle()
        known = set(
            EmployeeShift.objects.filter(
                pk__in=[value for value in ids if value.isdigit()]
            ).values_list("pk", flat=True)
        )
        if not [value for value in ids if value != OFF]:
            raise forms.ValidationError(
                {"unit": _("Choose at least one shift for the cycle.")}
            )
        if len(ids) < 2 and not self.preview:
            raise forms.ValidationError(
                {
                    "unit": _(
                        "Add at least two rows: two shifts, or a shift and a week off."
                    )
                }
            )
        if any(
            value != OFF and (not value.isdigit() or int(value) not in known)
            for value in ids
        ):
            raise forms.ValidationError({"unit": _("Choose valid shifts.")})
        if any(first == second for first, second in zip(ids, ids[1:])):
            raise forms.ValidationError(
                {"unit": _("Select different shift continuously")}
            )
        cleaned["cycle"] = [OFF if value == OFF else int(value) for value in ids]
        filled = [value for value in days if str(value).strip()]
        if filled:
            if cleaned.get("unit") not in ("days", "workdays"):
                raise forms.ValidationError(
                    {
                        "unit": _(
                            "Days per shift only work with calendar or working days."
                        )
                    }
                )
            if not all(
                str(value).strip().isdigit() and int(value) > 0
                for value in days
                if str(value).strip()
            ):
                raise forms.ValidationError(
                    {"unit": _("Days must be positive numbers.")}
                )
            default = self._default_days(cleaned)
            cleaned["block_days"] = [
                int(value) if str(value).strip() else (1 if entry == OFF else default)
                for entry, value in zip(ids, days)
            ]
        elif self._rest_between(cleaned) or OFF in ids:
            default = self._default_days(cleaned)
            cleaned["block_days"] = [1 if entry == OFF else default for entry in ids]
        else:
            cleaned["block_days"] = []
        if self._rest_between(cleaned):
            self._add_week_offs(cleaned)

    def _default_days(self, cleaned):
        """
        Days a shift runs when its row is left empty: six when a week off follows each
        shift, so shift and week off fill a week.
        """
        default = cleaned.get("rotate_after_day") or 7
        return 6 if cleaned.get("rest_on_change") and default == 7 else default

    def _rest_between(self, cleaned):
        return bool(cleaned.get("rest_on_change")) and cleaned.get("unit") in (
            "days",
            "workdays",
        )

    def _add_week_offs(self, cleaned):
        """
        Turn "week off day when the shift changes" into real week off rows: one day off
        after every shift that is followed by another shift.
        """
        cycle, lengths = cleaned["cycle"], cleaned["block_days"]
        entries, days = [], []
        for index, entry in enumerate(cycle):
            entries.append(entry)
            days.append(lengths[index])
            if entry != OFF and cycle[(index + 1) % len(cycle)] != OFF:
                entries.append(OFF)
                days.append(1)
        cleaned["cycle"], cleaned["block_days"] = entries, days
        cleaned["rest_on_change"] = False

    def _clean_rule(self, cleaned):
        # "shift" keeps the days a shift has no schedule for as week-offs, as the review
        # step says and as the shift does outside a rotation.
        mode = cleaned.get("weekoff") or "shift"
        has_off = OFF in (cleaned.get("cycle") or [])
        if has_off and mode in ("none", "shift"):
            mode = "cycle"
        elif not has_off and mode == "cycle":
            mode = "none"
        cleaned["weekoff"] = mode
        data = {
            "weekoff": mode,
            "weekoff_days": [int(value) for value in cleaned.get("weekoff_days") or []],
            "weekoff_weeks": [
                int(value) for value in cleaned.get("weekoff_weeks") or []
            ],
            "block_days": cleaned.get("block_days") or [],
            "rest_on_change": bool(cleaned.get("rest_on_change")),
        }
        if OFF in (cleaned.get("cycle") or []):
            data["cycle"] = cleaned["cycle"]
        if mode == "work_rest":
            data["work_days"] = cleaned.get("work_days")
        if mode in REST_MODES:
            data["rest_days"] = cleaned.get("rest_days")
        errors = validate_rule(data, len(cleaned.get("cycle") or []) or None)
        for message in errors:
            self.add_error("weekoff", _(message))
        cleaned["rule"] = data

    def members_in_order(self):
        """
        The chosen employees in the order they were picked.

        Returns:
            list of Employee.
        """
        found = {
            str(employee.pk): employee for employee in self.cleaned_data["employee_id"]
        }
        order = [value for value in self.data.getlist("employee_id") if value in found]
        return [found[value] for value in order] or list(found.values())

    def build(self, employees=None):
        """
        The rotating shift and one assignment per member, not yet saved.

        Parameters:
            employees: the members in order; defaults to the chosen employees.

        Returns:
            tuple of (RotatingShift, list of RotatingShiftAssign).
        """
        cleaned = self.cleaned_data
        rotating = cleaned.get("saved_rotation")
        if rotating is None and self.revise is not None:
            rotating = self._unchanged_cycle()
        if rotating is None:
            rotating = self._new_rotating_shift()
        size = len(cycle_entries(rotating))
        rule = rotating.rule or {}
        cycle_days = (
            rule.get("work_days", 0) + rule.get("rest_days", 0)
            if rule.get("weekoff") == "work_rest"
            else 0
        )
        assigns = []
        for index, employee in enumerate(
            employees if employees is not None else self.members_in_order()
        ):
            offset = self.revise.weekoff_offset if self.revise is not None else 0
            if cycle_days and self.revise is None:
                offset = (
                    index * (cleaned.get("weekoff_stagger_days") or 0)
                ) % cycle_days
            assigns.append(
                RotatingShiftAssign(
                    employee_id=employee,
                    rotating_shift_id=rotating,
                    start_date=cleaned["start_date"],
                    valid_from=max(cleaned["start_date"], date.today()),
                    valid_to=cleaned.get("end_date"),
                    next_change_date=cleaned["start_date"],
                    based_on=UNIT_BASED_ON[cleaned["unit"]],
                    rotate_after_day=cleaned.get("rotate_after_day") or 7,
                    rotate_every_weekend=cleaned.get("rotate_every_weekend")
                    or "monday",
                    rotate_every=cleaned.get("rotate_every") or "1",
                    from_start=True,
                    start_position=self._position(index, size, rotating),
                    weekoff_offset=offset,
                )
            )
        return rotating, assigns

    def _new_rotating_shift(self):
        """
        The rotating shift the posted cycle describes, not saved.

        Returns:
            a RotatingShift.
        """
        cleaned = self.cleaned_data
        cycle = [value for value in cleaned["cycle"] if value != OFF]
        return RotatingShift(
            name=cleaned["name"],
            shift1_id=cycle[0],
            shift2_id=cycle[1] if len(cycle) > 1 else None,
            additional_data=(
                {"additional_shifts": [str(value) for value in cycle[2:]]}
                if cycle[2:]
                else {}
            ),
            rule=cleaned["rule"],
        )

    def _unchanged_cycle(self):
        """
        The edited rotation's own rotating shift, when the edit keeps its shift cycle and
        week-off rule, so an edit of the dates alone saves no copy.

        Returns:
            the RotatingShift or None.
        """
        if "cycle" not in self.cleaned_data or "rule" not in self.cleaned_data:
            return None
        current = self.revise.rotating_shift_id
        posted = self._new_rotating_shift()
        if cycle_entries(posted) != cycle_entries(current) or parse_rule(
            posted.rule
        ) != parse_rule(current.rule):
            return None
        return current

    def _name_edited_rotation(self, rotating):
        """
        Keep rotating shift names unique when an edit saves a new rotating shift.

        The edited rotation's old rotating shift still describes the days already
        worked, so it is kept. When nobody else is on it, it gives its name to the new
        one and is renamed "<name> (Until <date>)"; when any other rotation, past or
        present, uses it, or the person editing may not change rotating shifts, the new
        one gets the first free "<name> (2)", "<name> (3)"
        and so on, so an edit never renames what other people's rotations show.

        Parameters:
            rotating: the new, unsaved RotatingShift; its name may change.

        Returns:
            None.
        """
        name = rotating.name.strip()
        taken = RotatingShift.objects.filter(name__iexact=name)
        if not taken.exists():
            return
        old = self.revise.rotating_shift_id
        if self._may_rename(old) and list(taken.values_list("pk", flat=True)) == [
            old.pk
        ]:
            until = self.cleaned_data["start_date"] - timedelta(days=1)
            old.name = _unique_name(
                _("%(name)s (Until %(date)s)")
                % {"name": old.name, "date": date_format(until, "j M Y")}
            )
            old.save(update_fields=["name"])
            return
        rotating.name = _unique_name(name)

    def _rename_kept_rotation(self, rotating):
        """
        Give a kept rotating shift the name typed in the edit, when no other rotating
        shift has it and no other rotation, past or present, uses it.

        Parameters:
            rotating: the edited rotation's own RotatingShift.

        Returns:
            None.
        """
        wanted = (self.cleaned_data.get("name") or "").strip()
        if not wanted or wanted.lower() == rotating.name.lower():
            return
        if not self._may_rename(rotating):
            return
        if (
            RotatingShift.objects.filter(name__iexact=wanted)
            .exclude(pk=rotating.pk)
            .exists()
        ):
            return
        rotating.name = wanted
        rotating.save(update_fields=["name"])

    def _may_rename(self, rotating):
        """
        Whether this edit may change the name of an existing rotating shift: the person
        editing may change rotating shifts, and no other rotation, past or present, is
        on it.

        Parameters:
            rotating: a RotatingShift.

        Returns:
            bool.
        """
        allowed = self.user is not None and self.user.has_perm(
            "base.change_rotatingshift"
        )
        return allowed and self._only_this_rotation(rotating)

    def _only_this_rotation(self, rotating):
        """
        Whether the rotation being edited is the only one, active or not, on a rotating
        shift, so changing its name affects nobody else.

        Parameters:
            rotating: a RotatingShift.

        Returns:
            bool.
        """
        return (
            not RotatingShiftAssign.objects.entire()
            .filter(rotating_shift_id=rotating)
            .exclude(pk=self.revise.pk)
            .exists()
        )

    def _position(self, index, size, rotating):
        """
        The place in the cycle a member starts.

        Parameters:
            index: the member's order.
            size: shifts in the cycle.
            rotating: the RotatingShift.

        Returns:
            the position. An edited rotation carries on with the shift the person is on.
        """
        if not size:
            return 0
        if self.cleaned_data.get("stagger") == "step":
            return index % size
        if self.revise is None:
            return 0
        start = self.cleaned_data["start_date"]
        running = rotation_days(
            self.revise,
            start,
            start,
            {
                shift: set(days)
                for shift, days in _scheduled(
                    cycle_ids(self.revise.rotating_shift_id)
                ).items()
            },
        ).get(start)
        cycle = cycle_entries(rotating)
        return cycle.index(running) if running in cycle else 0

    @transaction.atomic
    def save(self):
        """
        Create the rotating shift, when it is new, and an assignment for every member.

        Returns:
            list of the saved RotatingShiftAssign.
        """
        employees = self.members_in_order()
        rotating, assigns = self.build(employees)
        if rotating.pk is None:
            if self.revise is not None:
                self._name_edited_rotation(rotating)
            rotating.save()
        elif (
            self.revise is not None and rotating.pk == self.revise.rotating_shift_id_id
        ):
            self._rename_kept_rotation(rotating)
        for old in self.moves:
            old.is_active = False
            old.valid_to = max(
                self.cleaned_data["start_date"], date.today()
            ) - timedelta(days=1)
            old.save()
        if self.revise is not None:
            old = RotatingShiftAssign.objects.entire().get(pk=self.revise.pk)
            old.is_active = False
            old.valid_to = self.cleaned_data["start_date"] - timedelta(days=1)
            old.save()
        for assign, employee in zip(assigns, employees):
            assign.rotating_shift_id = rotating
            assign.current_shift = getattr(
                getattr(employee, "employee_work_info", None), "shift_id", None
            )
            assign.next_shift_id = rotating.shift1_id
            assign.save()
        return assigns


def _unique_name(name):
    """
    A rotating shift name no other rotating shift has, within the name's 50 characters.

    Parameters:
        name: the wanted name.

    Returns:
        the name itself when free, else the name with " (2)", " (3)" and so on.
    """
    limit = RotatingShift._meta.get_field("name").max_length
    name = str(name)[:limit].strip()
    candidate, number = name, 1
    while RotatingShift.objects.filter(name__iexact=candidate).exists():
        number += 1
        suffix = f" ({number})"
        candidate = name[: limit - len(suffix)].rstrip() + suffix
    return candidate


def initial_from(assign):
    """
    The wizard's starting values for editing an existing rotation.

    Parameters:
        assign: a RotatingShiftAssign.

    Returns:
        dict of initial values.
    """
    from base.rotation import parse_rule

    rotating = assign.rotating_shift_id
    rule = parse_rule(rotating.rule)
    cycle = cycle_entries(rotating)
    lengths = list(rule.block_days) if len(rule.block_days) == len(cycle) else []
    return {
        "name": rotating.name,
        "employee_id": [assign.employee_id_id],
        "start_date": max(date.today(), assign.valid_from or date.today()),
        "end_date": assign.valid_to,
        "unit": BASED_ON_UNIT.get(assign.based_on, "days"),
        "rotate_after_day": assign.rotate_after_day,
        "rotate_every_weekend": assign.rotate_every_weekend,
        "rotate_every": assign.rotate_every,
        "rest_on_change": rule.rest_on_change,
        "weekoff": rule.weekoff,
        "weekoff_days": [str(value) for value in rule.weekoff_days],
        "weekoff_weeks": [str(value) for value in rule.weekoff_weeks],
        "work_days": rule.work_days,
        "rest_days": rule.rest_days,
        "shift_rows": [
            {"shift": str(shift_id), "days": lengths[index] if lengths else ""}
            for index, shift_id in enumerate(cycle)
        ],
    }


def _scheduled(shift_ids):
    """
    The weekdays and times each shift schedules.

    Parameters:
        shift_ids: ids of the shifts.

    Returns:
        dict of shift id to dict of weekday number to (start, end).
    """
    found = {}
    for shift_id, name, start, end in EmployeeShiftSchedule.objects.filter(
        shift_id__in=shift_ids
    ).values_list("shift_id", "day__day", "start_time", "end_time"):
        found.setdefault(shift_id, {})[WEEKDAY_NAMES.index(name)] = (start, end)
    return found


def _representative(times, shift_id, weekday):
    """
    The start and end of a shift on a weekday, or of its first scheduled weekday.

    Parameters:
        times: dict from ``_scheduled``.
        shift_id: id of the shift.
        weekday: weekday number.

    Returns:
        tuple of (start, end), or (None, None) when the shift schedules nothing.
    """
    schedule = times.get(shift_id) or {}
    if not schedule:
        return None, None
    return schedule.get(weekday) or schedule[min(schedule)]


def _gap_hours(previous, current):
    """
    Hours between the end of one shift and the start of the next day's.

    Parameters:
        previous: (day, start, end) of the earlier shift.
        current: (day, start, end) of the later shift.

    Returns:
        the hours, or None when a time is missing.
    """
    (first_day, first_start, first_end), (second_day, second_start, _end) = (
        previous,
        current,
    )
    if None in (first_start, first_end, second_start):
        return None
    ends = datetime.combine(first_day, first_end)
    if first_end <= first_start:
        ends += timedelta(days=1)
    begins = datetime.combine(second_day, second_start)
    return (begins - ends).total_seconds() / 3600


def forecast(assigns, employees, start, weeks, member=0, until=None):
    """
    The calendar a set of rotations gives, for the preview.

    Parameters:
        assigns: unsaved or saved RotatingShiftAssign, one per member.
        employees: the members in the same order.
        start: first date of the forecast.
        weeks: number of weeks to show.
        member: index of the member whose calendar is drawn.
        until: last date to show, capped at MAX_FORECAST_DAYS; overrides weeks.

    Returns:
        dict for the preview template: weeks, legend, coverage, stats and warnings.
    """
    end = start + timedelta(days=weeks * 7 - 1)
    if until and until >= start:
        end = min(until, start + timedelta(days=MAX_FORECAST_DAYS - 1))
    cycle = cycle_ids(assigns[0].rotating_shift_id) if assigns else []
    shift_names = dict(
        EmployeeShift.objects.filter(pk__in=cycle).values_list("pk", "employee_shift")
    )
    swatch = {
        shift_id: SWATCHES[position % len(SWATCHES)]
        for position, shift_id in enumerate(cycle)
    }
    scheduled = _scheduled(cycle)
    weekdays = {shift_id: set(days) for shift_id, days in scheduled.items()}
    days_by_member = [rotation_days(assign, start, end, weekdays) for assign in assigns]
    company_off = (
        set()
        if assigns and owns_weekoffs(assigns[0])
        else {
            day
            for year in range(start.year, end.year + 1)
            for day in get_company_leave_dates(year)
            if start <= day <= end
        }
    )
    days_by_member = [
        {
            day: (OFF if day in company_off else value)
            for day, value in member_days.items()
        }
        for member_days in days_by_member
    ]
    member = member if 0 <= member < len(assigns) else 0

    dates = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    coverage = {shift_id: [0] * len(dates) for shift_id in cycle}
    for member_days in days_by_member:
        for position, day in enumerate(dates):
            value = member_days.get(day)
            if value not in (None, OFF):
                coverage[value][position] += 1
    shown = days_by_member[member] if days_by_member else {}
    gaps = _schedule_gaps(days_by_member, dates, scheduled, shift_names)
    cells = []
    for day in dates:
        value = shown.get(day)
        unscheduled = value not in (None, OFF) and day.weekday() not in scheduled.get(
            value, {}
        )
        cells.append(
            {
                "date": day,
                "past": day < date.today(),
                "unscheduled": unscheduled,
                "code": "OFF" if value == OFF else shift_names.get(value, "·"),
                "kind": "off" if value == OFF else ("shift" if value else "none"),
                "background": swatch.get(value, ("", ""))[0],
                "color": swatch.get(value, ("", ""))[1],
            }
        )
    lead = [None] * start.weekday()
    padded = lead + cells
    padded += [None] * (-len(padded) % 7)
    return {
        "weeks": [padded[index : index + 7] for index in range(0, len(padded), 7)],
        "legend": [
            {
                "name": shift_names.get(shift_id, ""),
                "background": swatch[shift_id][0],
                "color": swatch[shift_id][1],
            }
            for shift_id in cycle
        ],
        "coverage": [
            {
                "name": shift_names.get(shift_id, ""),
                "counts": coverage[shift_id],
                "background": swatch[shift_id][0],
                "color": swatch[shift_id][1],
            }
            for shift_id in cycle
        ],
        "dates": dates,
        "people": len(assigns),
        "workdays": sum(1 for cell in cells if cell["kind"] == "shift"),
        "days_off": sum(1 for cell in cells if cell["kind"] == "off"),
        "members": [str(employee) for employee in employees],
        "member": member,
        "start": start,
        "end": end,
        "warnings": _warnings(
            days_by_member, dates, scheduled, shift_names, cycle, coverage
        ),
        "gaps": gaps,
    }


def _schedule_gaps(days_by_member, dates, scheduled, shift_names):
    """
    The shifts worked on a weekday they have no schedule for.

    Parameters:
        days_by_member: rotation days of each member.
        dates: the forecast dates.
        scheduled: dict from ``_scheduled``.
        shift_names: dict of shift id to name.

    Returns:
        list of messages, one per shift.
    """
    names = [
        _("Monday"),
        _("Tuesday"),
        _("Wednesday"),
        _("Thursday"),
        _("Friday"),
        _("Saturday"),
        _("Sunday"),
    ]
    missing = {}
    for member_days in days_by_member:
        for day in dates:
            value = member_days.get(day)
            if value in (None, OFF) or day.weekday() in scheduled.get(value, {}):
                continue
            missing.setdefault(value, set()).add(day.weekday())
    found = []
    for shift_id, weekdays in missing.items():
        name = shift_names.get(shift_id, "")
        if not scheduled.get(shift_id):
            found.append(
                _("%(shift)s Has No Schedule At All. Add One In Shifts And Schedules.")
                % {"shift": name}
            )
        else:
            found.append(
                _(
                    "%(shift)s Has No Schedule On %(days)s, So Those Days Use The Times Of Its First Scheduled Day."
                )
                % {
                    "shift": name,
                    "days": ", ".join(str(names[index]) for index in sorted(weekdays)),
                }
            )
    return found


def _warnings(days_by_member, dates, scheduled, shift_names, cycle, coverage):
    """
    The things worth a second look in a forecast.

    Parameters:
        days_by_member: rotation days of each member.
        dates: the forecast dates.
        scheduled: dict from ``_scheduled``.
        shift_names: dict of shift id to name.
        cycle: shift ids of the cycle.
        coverage: dict of shift id to people per date.

    Returns:
        list of messages, at most six.
    """
    found = []
    for index, member_days in enumerate(days_by_member):
        run = longest = 0
        run_start = longest_start = None
        previous = None
        quick = None
        for day in dates:
            value = member_days.get(day)
            working = value not in (None, OFF)
            if working:
                if run == 0:
                    run_start = day
                run += 1
                if run > longest:
                    longest, longest_start = run, run_start
                start, end = _representative(scheduled, value, day.weekday())
                if previous and previous[0] == day - timedelta(days=1):
                    gap = _gap_hours(previous, (day, start, end))
                    if gap is not None and gap < MIN_REST_HOURS and quick is None:
                        quick = (day, gap)
                previous = (day, start, end)
            else:
                run = 0
                previous = None
        if longest > MAX_RUN:
            found.append(
                _("Member %(number)s works %(days)s days in a row from %(date)s.")
                % {
                    "number": index + 1,
                    "days": longest,
                    "date": longest_start.strftime("%d %b"),
                }
            )
        if quick:
            found.append(
                _(
                    "Member %(number)s has only %(hours).0f hours between shifts on %(date)s."
                )
                % {
                    "number": index + 1,
                    "hours": max(quick[1], 0),
                    "date": quick[0].strftime("%d %b"),
                }
            )
    if len(days_by_member) > 1:
        for shift_id in cycle:
            empty = sum(1 for count in coverage[shift_id] if count == 0)
            if empty:
                found.append(
                    _("No one is on %(shift)s on %(days)s of %(total)s days.")
                    % {
                        "shift": shift_names.get(shift_id, ""),
                        "days": empty,
                        "total": len(dates),
                    }
                )
    return found[:6]


def initial_from_cycle(rotating):
    """
    The cycle form's starting values for editing a saved cycle.

    Parameters:
        rotating: a RotatingShift.

    Returns:
        dict of initial values.
    """
    rule = parse_rule(rotating.rule)
    entries = cycle_entries(rotating)
    lengths = list(rule.block_days) if len(rule.block_days) == len(entries) else []
    return {
        "name": rotating.name,
        "weekoff": rule.weekoff,
        "weekoff_days": [str(value) for value in rule.weekoff_days],
        "weekoff_weeks": [str(value) for value in rule.weekoff_weeks],
        "work_days": rule.work_days,
        "rest_days": rule.rest_days,
        "rest_on_change": rule.rest_on_change,
        "shift_rows": [
            {"shift": str(entry), "days": lengths[index] if lengths else ""}
            for index, entry in enumerate(entries)
        ],
    }


class RotationCycleForm(RotationWizardForm):
    """
    A shift cycle on its own, for the settings page: a name, the shifts and week offs in
    order with their days, and the week-off rule. No members and no dates.
    """

    def __init__(self, *args, cycle=None, **kwargs):
        self.cycle = cycle
        if cycle is not None:
            kwargs["initial"] = {
                **initial_from_cycle(cycle),
                **(kwargs.get("initial") or {}),
            }
        super().__init__(*args, employees=Employee.objects.none(), **kwargs)
        for name in (
            "start_date",
            "end_date",
            "saved_rotation",
            "employee_id",
            "stagger",
            "resolve",
        ):
            self.fields.pop(name, None)
        self.fields["forecast_weeks"].choices = FORECAST_WEEKS
        self.fields["unit"].required = False
        self.fields["unit"].widget = forms.HiddenInput()

    def clean(self):
        cleaned = forms.Form.clean(self)
        cleaned["unit"] = "days"
        cleaned["rotate_after_day"] = None
        self._clean_cycle(cleaned)
        if "cycle" in cleaned:
            self._clean_rule(cleaned)
        return cleaned

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        taken = RotatingShift.objects.filter(name__iexact=name)
        if self.cycle is not None:
            taken = taken.exclude(pk=self.cycle.pk)
        if taken.exists():
            raise forms.ValidationError(
                _("A rotating shift with this name already exists.")
            )
        return name

    def build_cycle(self):
        """
        The rotating shift this form describes, not yet saved.

        Returns:
            RotatingShift: the edited cycle updated in place, or a new one.
        """
        cleaned = self.cleaned_data
        real = [value for value in cleaned["cycle"] if value != OFF]
        rotating = self.cycle or RotatingShift()
        rotating.name = cleaned["name"]
        rotating.shift1_id = real[0]
        rotating.shift2_id = real[1] if len(real) > 1 else None
        rotating.additional_data = (
            {"additional_shifts": [str(value) for value in real[2:]]}
            if real[2:]
            else {}
        )
        rotating.rule = cleaned["rule"]
        return rotating

    def save(self):
        rotating = self.build_cycle()
        rotating.save()
        return rotating
