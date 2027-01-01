"""Computing a clean, fully paired day validates it on its own, unless an auto validate rule says the day is out of range."""

from datetime import timedelta

from attendance.methods.bulk_resolve import _why_waiting
from attendance.methods.punch_pairing import pair_employee
from attendance.models import Attendance, AttendanceValidationCondition, PunchLog
from attendance.tests.test_punch_fix import DAY, PunchFixBase, at


class AutoValidateTests(PunchFixBase):
    def computed(self):
        pair_employee(self.worker, attendance=True)
        return Attendance.objects.get(employee_id=self.worker, attendance_date=DAY)

    def test_a_clean_day_is_validated_when_no_rule_exists(self):
        AttendanceValidationCondition.objects.all().delete()
        self.assertTrue(self.computed().attendance_validated)

    def test_a_day_over_nine_hours_waits_when_no_rule_exists(self):
        AttendanceValidationCondition.objects.all().delete()
        PunchLog.objects.filter(pk=self.left.pk).update(punch_time=at(20))
        day = self.computed()
        self.assertFalse(day.attendance_validated)
        self.assertIn(
            "09:00", str(_why_waiting(day, timedelta(seconds=day.at_work_second), None))
        )

    def test_a_day_with_a_conflict_is_left_to_a_person(self):
        AttendanceValidationCondition.objects.all().delete()
        PunchLog.record(self.worker, at(12), PunchLog.IN, source="biometric")
        self.assertFalse(self.computed().attendance_validated)

    def test_a_rule_that_the_day_is_outside_keeps_it_waiting(self):
        AttendanceValidationCondition.objects.create(
            minimum_at_work_to_validate="00:00", validation_at_work="05:00"
        )
        self.assertFalse(self.computed().attendance_validated)

    def test_a_rule_that_the_day_meets_validates_it(self):
        AttendanceValidationCondition.objects.create(
            minimum_at_work_to_validate="06:00", validation_at_work="10:00"
        )
        self.assertTrue(self.computed().attendance_validated)
