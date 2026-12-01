"""The attendance setting that belongs to no company is a valid row: a new Company creates one on a fresh database."""

from django.test import TestCase

from attendance.models import AttendanceGeneralSetting


class GeneralSettingWithoutCompanyTests(TestCase):
    def test_a_setting_with_no_company_saves(self):
        AttendanceGeneralSetting.objects.entire().delete()
        AttendanceGeneralSetting(company_id=None).save()
        self.assertEqual(
            AttendanceGeneralSetting.objects.entire()
            .filter(company_id__isnull=True)
            .count(),
            1,
        )
