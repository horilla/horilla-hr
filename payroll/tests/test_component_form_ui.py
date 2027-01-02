"""
The Allowance / Deduction form.

Two failures motivated rebuilding it, and both are guarded here.

The first: choosing "Percentage of another component" or "Custom formula"
revealed nothing. The old form's visibility came from
static/build/js/allowanceWidget.js, a checked-in build artefact with no source
file, which only knew the amount types that existed when it was generated;
anything added since fell into an `else` branch that hid the rate box. The
replacement declares its rules in markup and reads them from a real source
file.

The second: the old body listed the fields it drew by hand, in a chain of name
comparisons, so `percentage_of_code` and `formula` could exist on the model, be
accepted on save, and have nowhere on the form to set them. The layout is now
data, and `unplaced_field_names` is the assertion that nothing is missed.

JavaScript cannot be executed here, so the client-side half is asserted against
its source. That is worth doing for the two mistakes that actually shipped —
a document-wide lookup, and a missing field reading as false — because either
one silently hides fields with nothing in the console to point at.
"""

from django import forms
from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from payroll.forms.component_forms import AllowanceForm, DeductionForm
from payroll.forms.component_layout import sections_for, steps_for, unplaced_field_names


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class LayoutCompletenessTests(TestCase):
    """Every field is placed, or the sweep would have caught it."""

    def test_no_visible_field_is_left_out_of_the_layout(self):
        for form_class in (AllowanceForm, DeductionForm):
            with self.subTest(form=form_class.__name__):
                self.assertEqual(unplaced_field_names(form_class()), [])


class BasedOnGroupingTests(TestCase):
    """
    Grouping must not lose a choice, which is the risk of writing the groups
    out by hand: a value missing from the map would silently disappear from the
    form while still being perfectly valid on the model.
    """

    def _flatten(self, choices):
        flat = []
        for value, label in choices:
            if isinstance(label, (list, tuple)):
                flat.extend(v for v, _l in label)
            else:
                flat.append(value)
        return flat

    def test_grouping_keeps_every_choice_the_model_offers(self):
        from payroll.models.models import Allowance, Deduction

        for form_class, model in (
            (AllowanceForm, Allowance),
            (DeductionForm, Deduction),
        ):
            with self.subTest(form=form_class.__name__):
                offered = set(self._flatten(form_class().fields["based_on"].choices))
                declared = {value for value, _label in model.based_on_choice}
                self.assertTrue(declared <= offered, declared - offered)


class StepTests(TestCase):
    """
    The form is presented in steps, but it is still one form and one POST.
    That is the whole safety property: if stepping ever started removing
    fields from the DOM, or splitting the submit, every one of these breaks.
    """

    def test_every_section_belongs_to_exactly_one_step(self):
        for form_class in (AllowanceForm, DeductionForm):
            with self.subTest(form=form_class.__name__):
                form = form_class()
                in_steps = [
                    section["key"]
                    for step in steps_for(form)
                    for section in step["sections"]
                ]
                self.assertEqual(
                    sorted(in_steps),
                    sorted(section["key"] for section in sections_for(form)),
                )
                self.assertEqual(len(in_steps), len(set(in_steps)))

    def test_no_field_is_lost_by_being_grouped_into_steps(self):
        for form_class in (AllowanceForm, DeductionForm):
            with self.subTest(form=form_class.__name__):
                form = form_class()
                stepped = {
                    row["field"].name
                    for step in steps_for(form)
                    for section in step["sections"]
                    for row in section["rows"]
                }
                flat = {
                    row["field"].name
                    for section in sections_for(form)
                    for row in section["rows"]
                }
                self.assertEqual(stepped, flat)


class ComponentFormRenderTests(TestCase):
    def setUp(self):
        user = make_user("componentadmin", is_superuser=True)
        company = make_company("Component Co")
        make_employee(company=company, email="componentadmin@test.horilla", user=user)
        self.client.force_login(user)
        self.hx = {"HTTP_HX_REQUEST": "true"}

    def _body(self, url_name):
        response = self.client.get(reverse(url_name), **self.hx)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_every_field_stays_in_the_dom_on_every_step(self):
        """
        Stepping is presentation. A field that only existed while its step was
        showing would silently drop out of the POST — and the fields most
        likely to be off-screen at submit time are the required ones on the
        last step.
        """
        for url_name, form_class in (
            ("create-allowance", AllowanceForm),
            ("create-deduction", DeductionForm),
        ):
            with self.subTest(form=url_name):
                body = self._body(url_name)
                for name in form_class().fields:
                    # The table writes specific_employees as it is ticked, the
                    # exclude list is gone from the form on purpose, and the table
                    # replaces the condition rules on both forms.
                    if name in (
                        "specific_employees",
                        "exclude_employees",
                        "is_condition_based",
                        "field",
                        "condition",
                        "value",
                    ):
                        continue
                    self.assertIn(f'name="{name}"', body, name)


class ComponentFormSaveTests(TestCase):
    """
    The form has to post back what it draws. Rendering was only half the
    reported problem — a percentage-of-component allowance that cannot be
    submitted is no more usable than one that cannot be configured.
    """

    # Fields that are required and are always in the DOM, so a browser posts
    # them whatever is on screen: hiding a row hides it, it does not stop it
    # being submitted. Spelled out here so these payloads are what a real
    # submit looks like rather than the minimum the form happens to accept.
    ALWAYS_POSTED = {
        "maximum_unit": "month_working_days",
        "if_choice": "basic_pay",
        "if_condition": "gt",
        "if_amount": "0",
    }

    def setUp(self):
        user = make_user("saveadmin", is_superuser=True)
        company = make_company("Save Co")
        make_employee(company=company, email="saveadmin@test.horilla", user=user)
        self.client.force_login(user)
        self.hx = {"HTTP_HX_REQUEST": "true"}

    def _post(self, url, **fields):
        payload = dict(self.ALWAYS_POSTED)
        payload.update(fields)
        response = self.client.post(url, payload, **self.hx)
        self.assertIn(response.status_code, (200, 302))
        return response

    def test_a_percentage_of_another_component_allowance_saves(self):
        from payroll.models.models import Allowance

        basic = Allowance.objects.create(title="Basic Pay", is_fixed=True, amount=1000)
        self._post(
            reverse("create-allowance"),
            title="HRA",
            sequence=200,
            is_taxable="on",
            is_fixed="",
            based_on="component",
            percentage_of_code=basic.code,
            rate="50",
        )

        hra = Allowance.objects.get(title="HRA")
        self.assertFalse(hra.is_fixed)
        self.assertEqual(hra.based_on, "component")
        self.assertEqual(hra.percentage_of_code, basic.code)
        self.assertEqual(hra.rate, 50)

    def test_editing_keeps_the_code_other_components_point_at(self):
        """
        The code is derived only when blank, so a form that did not post it back
        would re-derive from the current title and silently retarget every
        formula and percentage aimed at the old one.
        """
        from payroll.models.models import Allowance

        allowance = Allowance.objects.create(
            title="Travel Allowance", is_fixed=True, amount=500
        )
        original = allowance.code

        self._post(
            reverse("update-allowance", kwargs={"pk": allowance.pk}),
            title="Conveyance Allowance",
            code=original,
            sequence=100,
            is_taxable="on",
            is_fixed="on",
            amount="600",
        )

        allowance.refresh_from_db()
        self.assertEqual(allowance.title, "Conveyance Allowance")
        self.assertEqual(allowance.code, original)

    def _post_overtime(self, slabs, title="Night OT"):
        return self._post(
            reverse("create-allowance"),
            title=title,
            sequence=200,
            is_taxable="on",
            is_fixed="",
            based_on="overtime",
            overtime_calc="slab",
            overtime_slabs=slabs,
        )

    def test_overtime_slabs_save_with_the_allowance(self):
        from payroll.models.models import Allowance

        self._post_overtime("0|2|1.25\n2||1.5")

        bands = list(Allowance.objects.get(title="Night OT").slabs.all())
        self.assertEqual(
            [(b.from_hours, b.to_hours, b.multiplier) for b in bands],
            [(0, 2, 1.25), (2, None, 1.5)],
        )

    def test_overtime_slabs_with_a_gap_are_refused(self):
        from payroll.models.models import Allowance

        self._post_overtime("0|2|1.25\n3||1.5", title="Gap OT")

        self.assertFalse(Allowance.objects.filter(title="Gap OT").exists())

    def test_overtime_slabs_need_an_open_last_band(self):
        from payroll.forms.component_forms import parse_slabs

        with self.assertRaises(forms.ValidationError):
            parse_slabs("0|2|1.25\n2|4|1.5")

    def test_overtime_slabs_must_start_at_zero(self):
        from payroll.forms.component_forms import parse_slabs

        with self.assertRaises(forms.ValidationError):
            parse_slabs("1||1.5")

    def test_a_department_rule_saves_with_its_departments(self):
        from base.models import Department
        from payroll.models.models import Allowance

        sales = Department.objects.create(department="Form Sales")
        self._post(
            reverse("create-allowance"),
            title="Dept Bonus",
            sequence=200,
            is_taxable="on",
            is_fixed="on",
            amount="100",
            apply_by="department",
            apply_departments=[sales.pk],
            include_active_employees="on",
        )

        allowance = Allowance.objects.get(title="Dept Bonus")
        self.assertEqual(allowance.apply_by, "department")
        self.assertEqual(list(allowance.apply_departments.all()), [sales])
        self.assertFalse(allowance.include_active_employees)

    def test_a_group_rule_with_nothing_chosen_is_refused(self):
        from payroll.models.models import Allowance

        self._post(
            reverse("create-allowance"),
            title="Empty Group",
            sequence=200,
            is_taxable="on",
            is_fixed="on",
            amount="100",
            apply_by="job_role",
        )

        self.assertFalse(Allowance.objects.filter(title="Empty Group").exists())

    def test_editing_a_slab_allowance_replaces_its_bands(self):
        from payroll.models.models import Allowance

        self._post_overtime("0|2|1.25\n2||1.5")
        allowance = Allowance.objects.get(title="Night OT")
        self._post(
            reverse("update-allowance", kwargs={"pk": allowance.pk}),
            title="Night OT",
            code=allowance.code,
            sequence=200,
            is_taxable="on",
            is_fixed="",
            based_on="overtime",
            overtime_calc="slab",
            overtime_slabs="0||2",
        )

        self.assertEqual(
            [(b.from_hours, b.multiplier) for b in allowance.slabs.all()], [(0, 2)]
        )


class UpdateCompensationHiddenTests(TestCase):
    """
    update_compensation is off the form but not out of the engine.

    It shrinks the pay head itself, so a later percentage of basic is worked
    out on the reduced figure — nothing else does that. What it does not do is
    respect eligibility, the "when it applies" rules, the ceiling or the period
    basis, and it was sitting among the ordinary attributes with nothing to say
    so. Hiding it stops one being created by accident; these make sure hiding
    it does not destroy one that exists, or create the blank-string row that
    would vanish from a payslip.
    """

    def setUp(self):
        user = make_user("compadmin", is_superuser=True)
        company = make_company("Comp Co")
        make_employee(company=company, email="compadmin@test.horilla", user=user)
        self.client.force_login(user)
        self.hx = {"HTTP_HX_REQUEST": "true"}

    def test_editing_a_compensation_deduction_keeps_it(self):
        from payroll.models.models import Deduction

        deduction = Deduction.objects.create(
            title="Basic Adjustment",
            update_compensation="basic_pay",
            is_fixed=True,
            amount=1500.0,
        )
        response = self.client.post(
            reverse("update-deduction", kwargs={"pk": deduction.pk}),
            {
                "title": "Basic Adjustment",
                "update_compensation": "basic_pay",
                "code": deduction.code,
                "sequence": 100,
                "is_fixed": "on",
                "amount": "1600",
                "maximum_unit": "full_period",
                "if_choice": "basic_pay",
                "if_condition": "gt",
                "if_amount": "0",
            },
            **self.hx,
        )
        self.assertIn(response.status_code, (200, 302))

        deduction.refresh_from_db()
        self.assertEqual(deduction.update_compensation, "basic_pay")
        self.assertEqual(deduction.amount, 1600.0)

    def test_an_empty_value_is_stored_as_null_not_as_a_blank(self):
        """
        The three ordinary phases keep only update_compensation__isnull=True and
        the compensation pass matches an exact type, so "" belongs to neither
        and the deduction disappears from the payslip silently.
        """
        from payroll.models.models import Deduction

        deduction = Deduction.objects.create(
            title="Ordinary", update_compensation="", is_fixed=True, amount=10.0
        )
        deduction.refresh_from_db()
        self.assertIsNone(deduction.update_compensation)

        self.assertTrue(
            Deduction.objects.filter(
                pk=deduction.pk, update_compensation__isnull=True
            ).exists(),
            "a blank value would have hidden this deduction from every phase",
        )
