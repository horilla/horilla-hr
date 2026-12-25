"""A page request (GET) does not change stored data.

Every route outside the API is requested with GET by a superuser, once as a
browser opens a page and once with the ``HX-Request`` header, on synthetic rows.
The test fails when a row of any table is changed, removed or added by such a
request. A route that changes data accepts POST only.

Three lists below say what is left out:

* ``BOOKKEEPING_TABLES``: tables that a request may always write (session,
  logs, history).
* ``BOOKKEEPING_ROUTES``: routes that keep a harmless note on GET, each with
  the tables it may write and the reason.
* ``NOT_YET_CONVERTED``: routes, by app, that still change data on GET. A route
  in this list that no longer does so fails the test until its line is removed,
  so the list can only shrink. New routes are never added here.

There is one test method per app, made at the end of the file. The apps are
in three classes by their first letter (``PageRequestChangesNothingAToH``,
``...IToO`` and ``...PToZ``), so that each class can be run on its own in
under two minutes.
"""

import datetime
import re
import signal
import threading
from unittest import mock

from django.apps import apps
from django.conf import settings
from django.db import connection, models, transaction
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone

from horilla.tests.security.base import SecurityProofCase

# Tables a request may always write: the session, sign-in and audit logs,
# history rows, notifications and the scheduler's own tables.
BOOKKEEPING_TABLES = re.compile(
    r"^(django_session|axes_|auditlog_|django_admin_log|horilla_audit_"
    r"|django_apscheduler_|token_blacklist_|notifications_notification)"
    r"|historical",
    re.I,
)

# route name -> (tables it may write on GET, why this is harmless)
BOOKKEEPING_ROUTES = {
    "announcement-list": (
        ("base_announcement",),
        "an announcement without an expiry date gets the configured default",
    ),
    "announcement-single-view": (
        ("base_announcementview",),
        "the note that this user has seen the announcement",
    ),
    "system-preferences-view": (
        ("base_dynamicpagination",),
        "the first, default row of the user's own page size",
    ),
    "employee-chart-show": (
        ("base_dashboardemployeecharts",),
        "the first, empty row of the user's own dashboard choice",
    ),
    "reorder-dashboard-charts": (
        ("base_dashboardemployeecharts",),
        "the first, empty row of the user's own dashboard choice",
    ),
}

# app -> route names that still change data on GET. Emptied app by app as the
# routes are converted to POST.
NOT_YET_CONVERTED = {
    "asset": [
        "asset-allocate-return-request",
        "asset-batch-number-delete",
        "asset-request-reject",
    ],
    "attendance": [
        "approve-overtime",
        "attendance-monthly-summary-table",
        "attendance-request-delete-comment",
        "delete-batch",
        "delete-grace-time",
        "enable-timerunner",
        "revalidate-this-attendance",
        "validate-this-attendance",
    ],
    "helpdesk": [
        "comment-delete",
        "delete-ticket-document",
        "department-manager-delete",
        "faq-delete",
        "ticket-archive",
        "update-deadline",
        "update-priority",
    ],
    "leave": [
        "allocation-request-delete-comment",
        "assign-delete",
        "compensatory-leave-settings-view",
        "compensatory-request-delete-comment",
        "delete-compensatory-leave",
        "employee-past-leave-restriction",
        "leave-allocation-request-delete",
        "leave-request-delete-comment",
        "leave-rules-view",
        "leave-type-condition-delete",
        "request-delete",
        "restrict-delete",
    ],
    "offboarding": [
        "enable-resignation-request",
        "offboarding-note-delete",
        "resignation-request-delete-comment",
    ],
    "onboarding": [
        "assign-task-pipeline",
    ],
    "payroll": [
        "delete-auto-payslip",
        "filing-status-delete",
        "payroll-batch-generate",
        "payroll-request-delete-comment",
        "payslip-status-update",
        "tax-bracket-delete",
    ],
    "pms": [
        "archive-anonymous-feedback",
        "archive-key-result",
        "archive-meeting",
        "delete-anonymous-feedback",
        "delete-bonus-point-setting",
        "delete-employee-bonus-point",
        "delete-employee-objective",
        "employee-keyresult-update-status",
        "feedback-archive",
        "meeting-employee-remove",
        "meeting-manager-remove",
        "objective-archive",
        "objective-delete",
        "period-delete",
        "update-isactive-bonuspoint-setting",
    ],
    "project": [
        "delete-project",
        "delete-time-sheet",
        "project-archive",
        "task-all-archive",
    ],
    "recruitment": [
        "candidate-can-view-note",
        "candidate-conversion",
        "candidate-document-delete",
        "candidate-self-tracking",
        "candidate-self-tracking-rating-option",
        "delete-candidate-rejection",
        "delete-individual-note-file",
        "delete-interview",
        "delete-linkedin-account",
        "delete-stage-note-file",
        "interview-employee-remove",
        "note-delete",
        "note-delete-individual",
        "rec-candidate-archive",
        "recruitment-archive",
        "recruitment-close-pipeline",
        "recruitment-reopen-pipeline",
        "recruitment-survey-question-template-delete",
        "send-mail",
        "skill-zone-archive",
        "skill-zone-cand-archive",
        "skill-zone-cand-delete",
        "skill-zone-delete",
        "survey-template-delete",
    ],
}

# Routes that are not requested at all.
SKIPPED_PREFIXES = ("api/", "^api/", "admin/", "static/", "media/", "__debug__")

SECONDS_PER_REQUEST = 12
WRITE = re.compile(
    r'^\s*(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM)\s+["`]?(\w+)', re.I
)


class _Rollback(Exception):
    pass


class _TooSlow(Exception):
    pass


def _alarm(*_args):
    raise _TooSlow()


def all_routes():
    """(app, pattern, name) of every route, the app being that of its URL file."""
    found = []

    def walk(patterns, prefix, app):
        for entry in patterns:
            if isinstance(entry, URLResolver):
                module = getattr(entry.urlconf_module, "__name__", None)
                walk(
                    entry.url_patterns,
                    prefix + str(entry.pattern),
                    module.split(".")[0] if module else app,
                )
            elif isinstance(entry, URLPattern):
                view = getattr(entry.callback, "view_class", entry.callback)
                view_app = (getattr(view, "__module__", "") or "").split(".")[0]
                found.append(
                    (
                        # routes that an app adds to the root list belong to the app
                        view_app if app == "horilla" and view_app else app,
                        prefix + str(entry.pattern),
                        entry.name or "",
                    )
                )

    walk(get_resolver().url_patterns, "", "horilla")
    return [
        route
        for route in found
        if not route[1].startswith(SKIPPED_PREFIXES)
        # routes made while the server runs (old per-session routes)
        and not re.search(r"[0-9a-f]{12,}", route[1])
    ]


def build_url(pattern, value):
    """The pattern with ``value`` for every argument, or None when it has a free regex."""
    if pattern.startswith("^") or "(" in pattern:
        url = pattern.lstrip("^").rstrip("$")
        url = re.sub(r"\(\?P<\w+>[^)]*\)", str(value), url)
        if re.search(r"[()\[\]\\*+?|]", url):
            return None
        return "/" + url
    if re.search(r"<(?!(?:int|str|slug|path):)\w+:", pattern):
        return None
    return "/" + re.sub(r"<(?:\w+:)?\w+>", str(value), pattern)


def table_rows(table):
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT * FROM {connection.ops.quote_name(table)} LIMIT 3000")
        columns = [column[0] for column in cursor.description]
        return columns, {row[0]: row for row in cursor.fetchall()}


def seed_rows(case):
    """At least two rows of every model, so that the ids 1 and 2 exist."""
    from horilla.testkit import factories

    def attempt(maker, **kwargs):
        try:
            with transaction.atomic():
                return maker(**kwargs)
        except Exception:
            return None

    people = (case.colleague, case.report)
    leave_type = attempt(factories.make_leave_type, name="Annual S")
    for employee in people + (case.employee,):
        if leave_type is None:
            break
        attempt(
            factories.make_available_leave, employee=employee, leave_type=leave_type
        )
        attempt(
            factories.make_leave_request,
            employee=employee,
            leave_type=leave_type,
            start_date=datetime.date(2027, 1, 11),
            end_date=datetime.date(2027, 1, 12),
            status="requested",
        )
    recruitment = attempt(
        factories.make_recruitment, company=case.company_a, title="Opening S"
    )
    stage = recruitment and attempt(factories.make_stage, recruitment=recruitment)
    for number in range(3):
        if stage is None:
            break
        attempt(
            factories.make_candidate,
            recruitment=recruitment,
            stage=stage,
            email=f"s{number}@x.test",
        )
    for employee in people:
        attempt(
            factories.make_resignation,
            employee=employee,
            planned_to_leave_on=datetime.date(2027, 3, 1),
            status="requested",
        )
        attempt(
            factories.make_attendance,
            employee=employee,
            attendance_date=datetime.date(2026, 12, 21),
        )
        attempt(
            factories.make_contract,
            employee=employee,
            start_date=datetime.date(2026, 1, 1),
        )
        attempt(
            factories.make_payslip,
            employee=employee,
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2026, 11, 30),
        )

    left_out = (
        "auth",
        "contenttypes",
        "sessions",
        "admin",
        "axes",
        "auditlog",
        "token_blacklist",
        "django_apscheduler",
        "horilla_auth",
    )
    wanted_relations = (
        "employee_id",
        "candidate_id",
        "company_id",
        "leave_request_id",
        "request_id",
        "ticket",
        "asset_id",
        "project",
        "task",
        "stage_id",
        "recruitment_id",
    )
    for round_number in range(4):
        for model in apps.get_models():
            meta = model._meta
            if meta.proxy or meta.auto_created or not meta.managed:
                continue
            if model.__name__.startswith("Historical") or meta.app_label in left_out:
                continue
            have = model._base_manager.count()
            if have >= 2:
                continue
            values = {}
            for field in meta.concrete_fields:
                if field.primary_key and not field.is_relation:
                    continue
                if field.is_relation:
                    if (
                        field.null
                        and not field.one_to_one
                        and field.name not in wanted_relations
                    ):
                        continue
                    related = field.related_model._base_manager
                    choices = list(related.order_by("pk")[:8])
                    if field.related_model._meta.label == "employee.Employee":
                        choices = list(people)
                    if field.one_to_one or field.unique:
                        used = set(
                            model._base_manager.values_list(field.attname, flat=True)
                        )
                        choices = [
                            row
                            for row in related.order_by("pk")[:50]
                            if row.pk not in used
                        ][:1]
                    if not choices:
                        values = None
                        break
                    values[field.attname] = choices[have % len(choices)].pk
                elif field.null or field.has_default():
                    continue
                elif isinstance(field, models.DateTimeField):
                    values[field.name] = timezone.now()
                elif isinstance(field, models.DateField):
                    values[field.name] = datetime.date(2027, 1, 11)
                elif isinstance(field, models.TimeField):
                    values[field.name] = "10:00"
                elif isinstance(field, models.BooleanField):
                    values[field.name] = False
                elif isinstance(
                    field,
                    (models.IntegerField, models.FloatField, models.DecimalField),
                ):
                    values[field.name] = 1 + have
                elif field.choices:
                    values[field.name] = list(field.flatchoices)[0][0]
                elif isinstance(field, models.JSONField):
                    values[field.name] = {}
                elif isinstance(field, (models.CharField, models.TextField)):
                    text = f"t{have}{round_number}"
                    values[field.name] = text[: (field.max_length or 20)]
            if values is None:
                continue
            try:
                with transaction.atomic():
                    # the plain save: no signal handler or model rule may refuse
                    # or change the synthetic row
                    models.Model.save(model(**values))
            except Exception:
                continue


class SeededRoutesCase(SecurityProofCase):
    """Synthetic rows, a superuser session and a watch on what a request writes."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        seed_rows(cls)
        cls.routes = {}
        for app, pattern, name in all_routes():
            cls.routes.setdefault(app, []).append((pattern, name))
        session_client = Client()
        session_client.force_login(cls.super_user)
        cls.session_key = session_client.cookies[settings.SESSION_COOKIE_NAME].value

    def request(self, url, htmx, method="get"):
        """Request ``url``; returns the tables it wrote to and the status."""
        written = set()
        status = None

        def watch(execute, sql, params, many, context):
            match = WRITE.match(sql)
            if match and not BOOKKEEPING_TABLES.search(match.group(1)):
                written.add(match.group(1))
            return execute(sql, params, many, context)

        client = Client(raise_request_exception=False)
        client.cookies[settings.SESSION_COOKIE_NAME] = self.session_key
        headers = {"HTTP_HX_REQUEST": "true"} if htmx else {}
        with connection.execute_wrapper(watch):
            signal.setitimer(signal.ITIMER_REAL, SECONDS_PER_REQUEST)
            try:
                status = getattr(client, method)(url, **headers).status_code
            except _TooSlow:
                pass
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
        if connection.needs_rollback:
            # A view caught a database error and went on. Outside a test each
            # statement before it is already stored, so the rows are still read.
            connection.set_rollback(False)
        return written, status

    def probe(self, url, htmx, method="get"):
        """What a request of ``url`` changed, and the status of the answer.

        The first is {table: {"changed": columns, "deleted": n, "inserted": n}}.
        """
        written, status = set(), None
        try:
            with transaction.atomic():
                written, status = self.request(url, htmx, method)
                raise _Rollback()
        except _Rollback:
            pass
        if not written:
            return {}, status
        # The request ran a write: do it again and compare the rows themselves,
        # because an UPDATE that sets the same values changes nothing.
        difference = {}
        try:
            with transaction.atomic():
                before = {table: table_rows(table) for table in written}
                written |= self.request(url, htmx, method)[0]
                for table in sorted(written):
                    if table not in before:
                        difference[table] = {"written": 1}
                        continue
                    columns, old = before[table]
                    _columns, new = table_rows(table)
                    result = {}
                    deleted = [key for key in old if key not in new]
                    inserted = [key for key in new if key not in old]
                    changed = sorted(
                        {
                            columns[index]
                            for key in old
                            if key in new and new[key] != old[key]
                            for index in range(len(columns))
                            if new[key][index] != old[key][index]
                        }
                    )
                    if deleted:
                        result["deleted"] = len(deleted)
                    if inserted:
                        result["inserted"] = len(inserted)
                    if changed:
                        result["changed"] = changed
                    if result:
                        difference[table] = result
                raise _Rollback()
        except _Rollback:
            pass
        return difference, status


class PageRequestChangesNothing(SeededRoutesCase):
    """See the module text. The tests are in the three classes after this one."""

    def check_app(self, app):
        pending = set(NOT_YET_CONVERTED.get(app, ()))
        still_writing = set()
        failures = []
        previous_handler = signal.signal(signal.SIGALRM, _alarm)
        try:
            # mail and other background threads are not started
            with mock.patch.object(threading.Thread, "start", lambda thread: None):
                for pattern, name in self.routes.get(app, ()):
                    for htmx in (False, True):
                        difference = {}
                        for value in (1, 2):
                            url = build_url(pattern, value)
                            if url is None:
                                break
                            difference, status = self.probe(url, htmx)
                            # the second row is tried when there is no first one
                            if difference or status != 404:
                                break
                        allowed = BOOKKEEPING_ROUTES.get(name, ((), ""))[0]
                        difference = {
                            table: what
                            for table, what in difference.items()
                            if table not in allowed
                        }
                        if not difference:
                            continue
                        if name in pending:
                            still_writing.add(name)
                            continue
                        failures.append(
                            f"GET {url}{' (HX-Request)' if htmx else ''}"
                            f" [{name}] changed {difference}"
                        )
        finally:
            signal.signal(signal.SIGALRM, previous_handler)
        self.assertEqual(
            failures,
            [],
            "these routes change data on a GET request; make them POST only:\n"
            + "\n".join(failures),
        )
        self.assertEqual(
            sorted(pending - still_writing),
            [],
            "these routes no longer change data on GET: take them out of "
            "NOT_YET_CONVERTED",
        )


class PageRequestChangesNothingAToH(PageRequestChangesNothing):
    """The apps from a to h."""


class PageRequestChangesNothingIToO(PageRequestChangesNothing):
    """The apps from i to o."""


class PageRequestChangesNothingPToZ(PageRequestChangesNothing):
    """The apps from p to z."""


class ConvertedRoutesTakePost(SeededRoutesCase):
    """The routes that used to act on GET refuse it, and still do the job on POST."""

    # route name -> (address, sent by htmx)
    ROUTES = {
        "announcement-delete-comment": ("/announcement-delete-comment/1/", True),
        "company-leave-delete": ("/company-leave-delete/1/", True),
        "delete-actions": ("/employee/delete-actions/1/", True),
        "delete-announcement": ("/delete-announcement/1/", True),
        "delete-employee-note-file": ("/employee/delete-employee-note-file/1/", True),
        "delete-penalties": ("/delete-penalties/1/", False),
        "document-delete": ("/employee/document-delete/1/", True),
        "employee-account-block-unblock": (
            "/employee/employee-account-block-unblock/1/",
            False,
        ),
        "employee-archive": ("/employee/employee-archive/1/", True),
        "employee-note-delete": ("/employee/employee-note-delete/1/", False),
        "employee-send-invitation": ("/employee/employee-send-invitation/1/", False),
        "gdrive_delete": ("/backup/gdrive-delete/", False),
        "holiday-delete": ("/holiday-delete/1/", True),
        "multiple-level-approval-delete": ("/multiple-level-approval-delete/1/", False),
        "notification-sound": ("/notification-sound", True),
        "remove-employee-disciplinary-action": (
            "/employee/remove-employee-disciplinary-action/1/1/",
            True,
        ),
        "rotating-shift-assign-archive": ("/rotating-shift-assign-archive/1/", True),
        "rotating-work-type-assign-archive": (
            "/rotating-work-type-assign-archive/1/",
            True,
        ),
        "shift-allocation-request-approve": (
            "/shift-allocation-request-approve/1/",
            False,
        ),
        "shift-allocation-request-cancel": (
            "/shift-allocation-request-cancel/1/",
            False,
        ),
        "shift-request-approve": ("/shift-request-approve/1/", False),
        "shift-request-cancel": ("/shift-request-cancel/1/", False),
        "shift-request-delete-comment": ("/shift-request-delete-comment/1/", True),
        "toggle-encashment-apply-to-all": (
            "/employee/toggle-encashment-apply-to-all/",
            True,
        ),
        "toggle-leave-encashment": ("/employee/toggle-leave-encashment/", True),
        "work-type-request-approve": ("/work-type-request-approve/1/", False),
        "work-type-request-cancel": ("/work-type-request-cancel/1/", False),
        "worktype-request-delete-comment": (
            "/worktype-request-delete-comment/1/",
            True,
        ),
    }

    def test_get_is_refused_and_post_does_the_job(self):
        previous_handler = signal.signal(signal.SIGALRM, _alarm)
        try:
            with mock.patch.object(threading.Thread, "start", lambda thread: None):
                for name, (url, htmx) in self.ROUTES.items():
                    with self.subTest(route=name):
                        for with_header in (False, True):
                            changed, status = self.probe(url, with_header)
                            self.assertEqual(changed, {})
                            self.assertEqual(status, 405)
                        changed, status = self.probe(url, htmx, "post")
                        self.assertNotEqual(changed, {}, "POST changed nothing")
                        self.assertNotIn(status, (403, 404, 405, 500))
        finally:
            signal.signal(signal.SIGALRM, previous_handler)

    def test_saved_filter_is_deleted_by_post_only(self):
        from horilla_views.models import SavedFilter

        saved = SavedFilter.objects.create(
            title="Mine", path="/x/", created_by=self.super_user
        )
        url = f"/delete-saved-filter/{saved.pk}/"
        client = self.client_as("superuser")
        self.assertEqual(client.get(url, **self.HTMX).status_code, 405)
        self.assertTrue(SavedFilter.objects.filter(pk=saved.pk).exists())
        self.assertEqual(client.post(url, **self.HTMX).status_code, 200)
        self.assertFalse(SavedFilter.objects.filter(pk=saved.pk).exists())


def _add_app_tests():
    def make(app):
        def test(self):
            self.check_app(app)

        test.__doc__ = f"No GET route of {app} changes stored data."
        return test

    for app in sorted({route[0] for route in all_routes()}):
        name = "test_get_changes_nothing_" + re.sub(r"\W", "_", app)
        if app[:1] < "i":
            part = PageRequestChangesNothingAToH
        elif app[:1] < "p":
            part = PageRequestChangesNothingIToO
        else:
            part = PageRequestChangesNothingPToZ
        setattr(part, name, make(app))


_add_app_tests()
