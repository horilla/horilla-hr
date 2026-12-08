"""
A carryforward-with-expiry leave type without a carryforward maximum carries
every unused day forward at each reset and loses all of it, and only it, on
the expiry date.
"""

from datetime import date

from django.test import TestCase


class CarryforwardExpiryNoMaxTests(TestCase):
    def setUp(self):
        from horilla.testkit import make_company, make_employee
        from leave.models import AvailableLeave, LeaveType

        company = make_company("Expiry No Max Co")
        self.employee = make_employee(company=company, email="expnomax@test.horilla")
        self.LeaveType = LeaveType
        self.AvailableLeave = AvailableLeave

    def _type(self, carryforward_max=None, carryforward_type="carryforward expire"):
        return self.LeaveType.objects.create(
            name=f"Exp {carryforward_max} {carryforward_type[-6:]}",
            total_days=10,
            reset=True,
            reset_based="monthly",
            reset_day="1",
            carryforward_type=carryforward_type,
            carryforward_max=carryforward_max,
            carryforward_expire_in=3,
            carryforward_expire_period="month",
            carryforward_expiry_method="assignment_date",
        )

    def _balance(self, lt, assigned=date(2026, 1, 1), available=10, carry=0):
        return self.AvailableLeave.objects.create(
            employee_id=self.employee,
            leave_type_id=lt,
            available_days=available,
            carryforward_days=carry,
            assigned_date=assigned,
        )

    def _run(self, lt, day):
        from leave.methods import run_missed_resets

        return run_missed_resets(lt, "Leave reset", "Carryforward expired", day)

    def test_expiry_date_is_set_from_assignment(self):
        bal = self._balance(self._type())
        self.assertEqual(bal.expired_date, date(2026, 4, 1))

    def test_no_max_carries_every_unused_day_until_expiry(self):
        lt = self._type(carryforward_max=None)
        bal = self._balance(lt, available=10)
        # 6 days used, 4 unused
        bal.available_days = 4
        bal.save()

        self._run(lt, date(2026, 2, 1))  # first monthly reset, before expiry
        bal.refresh_from_db()
        self.assertEqual(bal.carryforward_days, 4)
        self.assertEqual(bal.available_days, 10)
        self.assertEqual(bal.expired_date, date(2026, 4, 1))  # untouched

        # Month two: use 1 day of the 14 available, 13 unused carry on.
        bal.available_days = 9
        bal.save()
        self._run(lt, date(2026, 3, 1))
        bal.refresh_from_db()
        self.assertEqual(bal.carryforward_days, 13)
        self.assertEqual(bal.available_days, 10)
        self.assertEqual(bal.expired_date, date(2026, 4, 1))

    def test_max_still_caps_when_set(self):
        lt = self._type(carryforward_max=3)
        bal = self._balance(lt, available=10)
        bal.available_days = 4
        bal.save()
        self._run(lt, date(2026, 2, 1))
        bal.refresh_from_db()
        self.assertEqual(bal.carryforward_days, 3)

    def test_carryforward_expires_on_the_date_and_not_before(self):
        lt = self._type(carryforward_max=None)
        bal = self._balance(lt, available=4, carry=9)
        # Not yet expired the day before; the carried days survive the run.
        bal.expired_date = date(2026, 4, 1)
        bal.reset_date = date(2026, 6, 1)
        bal.save()

        self._run(lt, date(2026, 3, 31))
        bal.refresh_from_db()
        self.assertEqual(bal.carryforward_days, 9)

        # On the expiry date the carryforward is gone and the date rolls on.
        result = self._run(lt, date(2026, 4, 1))
        bal.refresh_from_db()
        self.assertEqual(bal.carryforward_days, 0)
        self.assertEqual(bal.available_days, 10)
        self.assertEqual(bal.expired_date, date(2026, 7, 1))
        self.assertEqual(len(result["reset"]), 1)

        # A second run the same day expires nothing more.
        self.assertEqual(self._run(lt, date(2026, 4, 1))["reset"], [])

    def test_no_expiry_type_keeps_carryforward_past_any_date(self):
        lt = self._type(carryforward_max=None, carryforward_type="carryforward")
        bal = self._balance(lt, available=4, carry=9)
        self.assertIsNone(bal.expired_date)
        self._run(lt, date(2027, 6, 15))
        bal.refresh_from_db()
        self.assertIsNone(bal.expired_date)
        # Reset carries the unused days (4 + 9) on; nothing expires them.
        self.assertEqual(bal.carryforward_days, 13)
