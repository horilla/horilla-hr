"""
The settings read by the context processors are cached across requests with
Redis. A cached value must never outlive a change or reach another company.
"""

from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import transaction
from django.test import RequestFactory, TestCase, override_settings

from attendance.models import AttendanceGeneralSetting
from base.context_processors import (
    get_companies,
    get_initial_prefix,
    timerunner_enabled,
)
from base.models import Company
from horilla.horilla_middlewares import _thread_locals, set_selected_company

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(REDIS_URL="redis://shared", CACHES=LOCMEM)
class SettingsCacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.addCleanup(set_selected_company, None)
        self.addCleanup(setattr, _thread_locals, "request", None)
        self.one = Company.objects.create(company="One", address="1")
        self.two = Company.objects.create(company="Two", address="2")
        self.set_timer(self.one, True)
        self.set_timer(self.two, False)

    def set_timer(self, company, enabled):
        AttendanceGeneralSetting.objects.entire().filter(company_id=company).update(
            time_runner=enabled
        )

    def request(self, company):
        """A new request, as the middleware leaves it."""
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        request.session = {"selected_company": str(company.id)}
        set_selected_company(str(company.id))
        _thread_locals.request = request
        return request

    def timer(self, company):
        return timerunner_enabled(self.request(company))["enabled_timerunner"]

    def test_second_request_reads_no_database(self):
        self.assertTrue(self.timer(self.one))
        with self.assertNumQueries(0):
            self.assertTrue(self.timer(self.one))

    def test_companies_do_not_share_values(self):
        self.assertTrue(self.timer(self.one))
        self.assertFalse(self.timer(self.two))
        self.assertTrue(self.timer(self.one))

    def test_queryset_update_shows_on_the_next_request(self):
        self.assertTrue(self.timer(self.one))
        with self.captureOnCommitCallbacks(execute=True):
            self.set_timer(self.one, False)
        self.assertFalse(self.timer(self.one))

    def test_save_shows_on_the_next_request(self):
        self.assertTrue(self.timer(self.one))
        with self.captureOnCommitCallbacks(execute=True):
            row = AttendanceGeneralSetting.objects.entire().get(company_id=self.one)
            row.time_runner = False
            row.save()
        self.assertFalse(self.timer(self.one))

    def test_rolled_back_change_is_seen_by_its_request_only(self):
        self.assertTrue(self.timer(self.one))
        request = self.request(self.one)
        with transaction.atomic():
            self.set_timer(self.one, False)
            self.assertFalse(timerunner_enabled(request)["enabled_timerunner"])
            transaction.set_rollback(True)
        self.assertTrue(self.timer(self.one))

    def test_selected_company_mark_does_not_stick_to_the_cached_list(self):
        for company in (self.one, self.two):
            request = self.request(company)
            marked = [c[0] for c in get_companies(request)["all_companies"] if c[3]]
            self.assertEqual(marked, [company.id])

    def test_a_request_without_a_session_skips_the_cache(self):
        request = RequestFactory().get("/")
        self.assertEqual(get_initial_prefix(request), get_initial_prefix(None))

    @override_settings(REDIS_URL=None)
    def test_without_redis_every_request_reads_the_database(self):
        self.assertTrue(self.timer(self.one))
        self.set_timer(self.one, False)
        self.assertFalse(self.timer(self.one))
