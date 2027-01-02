"""
base.py — Main Django settings for Horilla
"""

import os
import sys
from datetime import timedelta
from os.path import join
from pathlib import Path

import environ
from django.contrib.messages import constants as messages
from django.core.exceptions import ImproperlyConfigured
from django.core.files.storage import FileSystemStorage

from horilla.upload_limits import DEFAULTS as UPLOAD_LIMITS

# ========================================
# BASE PATH & ENVIRONMENT CONFIGURATION
# ========================================
BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    SECRET_KEY=(str, ""),
    ALLOWED_HOSTS=(list, []),
    CSRF_TRUSTED_ORIGINS=(list, ["http://localhost:8000"]),
    SECURE_SSL_REDIRECT=(bool, False),
)

# Existing process environment (Compose, systemd, CI) wins over .env values.
env.read_env(os.path.join(BASE_DIR, ".env"), overwrite=False)

# ========================================
# CORE DJANGO SETTINGS
# ========================================
# Missing values are completed and checked at the end of settings/__init__.py.
SECRET_KEY = env("SECRET_KEY")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = [host.strip() for host in env("ALLOWED_HOSTS") if host.strip()]
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")
# The web address of Horilla, used for the links in mails. Without it the address
# is taken from ALLOWED_HOSTS / CSRF_TRUSTED_ORIGINS (see horilla/base_address.py).
HORILLA_BASE_URL = env("HORILLA_BASE_URL", default="")
HORILLA_ENV = env("HORILLA_ENV", default="")
# Whether a web, mobile or biometric punch is also paired into attendance activity and attendance.
# Off: a punch is only stored as an individual Punch Log.
PAIR_PUNCHES = env.bool("PAIR_PUNCHES", default=False)
REDIS_URL = env("REDIS_URL", default=None)

# Default site ID for django.contrib.sites framework.
SITE_ID = 1

THEME_APP = "horilla_theme"

INSTALLED_APPS = [
    # Default Django apps
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",
    # Third-party apps
    "notifications",
    "mathfilters",
    "corsheaders",
    "simple_history",
    "django_filters",
    "widget_tweaks",
    "auditlog",
    "django_apscheduler",
    "axes",
    "rest_framework",
    "rest_framework_simplejwt",
    # Backs /auth/logout/ and BLACKLIST_AFTER_ROTATION. Without it a
    # refresh token stays valid for its full lifetime after logout, and
    # rotation silently leaves every superseded token usable.
    "rest_framework_simplejwt.token_blacklist",
    "drf_yasg",
    # Core Horilla apps
    "horilla_auth",
    THEME_APP,
    "base",
    "employee",
    "recruitment",
    "leave",
    "pms",
    "onboarding",
    "asset",
    "attendance",
    "payroll",
    "accessibility",
    "horilla_audit",
    "horilla_widgets",
    "horilla_crumbs",
    "horilla_documents",
    "horilla_views",
    "horilla_automations",
    "horilla_api",
    "biometric",
    "helpdesk",
    "offboarding",
    "surveys",
    "horilla_backup",
    "project",
    "horilla_meet",
    "report",
    "whatsapp",
    "horilla_ldap",
    "additional_info",
    "horilla_sso",
    "horilla_dbtemplate",
    "horilla_tour",
    "master_import",
]

# ========================================
# REST FRAMEWORK CONFIGURATION
# ========================================

REST_FRAMEWORK = {
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend"],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "DEFAULT_AUTHENTICATION_CLASSES": (
        # Subclasses JWTAuthentication to also set the company ContextVar that
        # HorillaCompanyManager scopes on. CompanyMiddleware cannot do it for
        # API calls: middleware runs before DRF resolves the token, so it sees
        # AnonymousUser and returns early, leaving queries unscoped. See
        # horilla_api/authentication.py.
        "horilla_api.authentication.TenantScopedJWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "PAGE_SIZE": 20,
    "DEFAULT_THROTTLE_CLASSES": [
        # The stock classes, with the caller's address from horilla.client_ip.
        "horilla_api.throttling.AnonRateThrottle",
        "horilla_api.throttling.UserRateThrottle",
        "horilla_api.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        # django-axes already locks an account after AXES_FAILURE_LIMIT bad
        # passwords, but it counts failures only: a caller can hammer the
        # login endpoint with valid credentials, or any authenticated
        # endpoint at any rate, without tripping it. These bound that.
        #
        # Deliberately generous. The point is to stop enumeration and
        # runaway clients, not to police normal use -- the HR UI itself is
        # a heavy API consumer, and a limit that fires during ordinary work
        # gets raised until it is meaningless.
        "anon": env("THROTTLE_ANON", default="60/min"),
        "user": env("THROTTLE_USER", default="600/min"),
        # Login is the one unauthenticated write path. Tighter, because a
        # successful-login flood is how you mint tokens in bulk.
        "login": env("THROTTLE_LOGIN", default="12/min"),
        # Export and import walk whole tables and build files; a handful a
        # minute is well past what a person does.
        "bulk": env("THROTTLE_BULK", default="6/min"),
    },
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=60),
    # Mobile clients cannot ask a person to sign in every hour, so login now
    # returns a refresh token and /auth/refresh/ exchanges it. 30 days is the
    # ordinary choice for a phone app; it is safe to make it this long only
    # because of the two settings below plus CHECK_REVOKE_TOKEN.
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),
    # Each refresh returns a *new* refresh token and blacklists the one just
    # used. A stolen refresh token is therefore good for one use, and the
    # moment the legitimate client refreshes again the theft breaks the chain
    # visibly instead of granting 30 days of silent access.
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    # Embeds a hash of the user's password in each token and rejects the
    # token once the stored hash no longer matches, so changing or resetting
    # a password revokes every token issued before it. Without this an
    # access token stays valid for its full hour after a password reset,
    # which is the one window a compromised account cannot be closed --
    # there is no blacklist for access tokens. /auth/logout/ blacklists the
    # refresh token, and the refresh endpoint re-checks this claim, so a
    # password change stops the chain at the next exchange as well.
    "CHECK_REVOKE_TOKEN": True,
}

SWAGGER_SETTINGS = {
    "SECURITY_DEFINITIONS": {
        "Bearer": {
            "type": "apiKey",
            "name": "Authorization",
            "in": "header",
            "description": "Enter your Bearer token here",
        },
        "Basic": {"type": "basic", "description": "Basic authentication."},
    },
    "SECURITY": [{"Bearer": []}, {"Basic": []}],
}

APSCHEDULER_DATETIME_FORMAT = "N j, Y, f:s a"

APSCHEDULER_RUN_NOW_TIMEOUT = 25  # Seconds

# ========================================
# MIDDLEWARE
# ========================================
MIDDLEWARE = [
    # First, so every log line emitted while handling the request -- including
    # ones from middleware below -- carries the correlation id.
    "horilla.observability.RequestIDMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Outside everything that can answer a request, so every HTML page gets them.
    "horilla.horilla_middlewares.PageHeadersMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "simple_history.middleware.HistoryRequestMiddleware",
    "horilla.horilla_middlewares.DefaultLanguageMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Horilla-specific middlewares
    "base.middleware.CompanyMiddleware",
    "base.middleware.ForcePasswordChangeMiddleware",
    "base.middleware.TwoFactorAuthMiddleware",
    "base.registration.middleware.RegistrationRequiredMiddleware",
    "accessibility.middlewares.AccessibilityMiddleware",
    "horilla.horilla_middlewares.MethodNotAllowedMiddleware",
    "horilla.horilla_middlewares.SVGSecurityMiddleware",
    "horilla.horilla_middlewares.MissingParameterMiddleware",
    "horilla.horilla_middlewares.BulkDeleteSummaryMiddleware",
    "horilla.horilla_middlewares.ExportDownloadCookieMiddleware",
    "horilla.horilla_middlewares.ExportOptionsMiddleware",
    "auditlog.middleware.AuditlogMiddleware",
    # Last: needs request.user from AuthenticationMiddleware, and
    # converts a PermissionDenied from the Axes backend into the
    # lockout response.
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "horilla.urls"

# ========================================
# DATABASE CONFIGURATION
# ========================================
if env("DATABASE_URL", default=None):
    DATABASES = {"default": env.db()}
else:
    DATABASES = {
        "default": {
            "ENGINE": env("DB_ENGINE", default="django.db.backends.sqlite3"),
            "NAME": env("DB_NAME", default=os.path.join(BASE_DIR, "TestDB.sqlite3")),
            "USER": env("DB_USER", default=""),
            "PASSWORD": env("DB_PASSWORD", default=""),
            "HOST": env("DB_HOST", default=""),
            "PORT": env("DB_PORT", default=""),
            "OPTIONS": {
                "timeout": 30,  # seconds to wait on a locked DB before raising OperationalError
            },
        }
    }

# SQLite: enable WAL so reads (list/search) don't block session writes from
# concurrent requests like notification polling.
from django.db.backends.signals import connection_created


def _configure_sqlite_connection(sender, connection, **kwargs):
    if connection.vendor != "sqlite":
        return
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=30000;")


connection_created.connect(_configure_sqlite_connection)

# ========================================
# CACHE (optional Redis when REDIS_URL is set)
# ========================================
# Fresh clones / runserver keep Django's default LocMem cache.
# Docker Compose sets REDIS_URL so the Redis service is actually used
# (requires django-redis in requirements.txt).
if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": REDIS_URL,
            "OPTIONS": {
                "CLIENT_CLASS": "django_redis.client.DefaultClient",
            },
            "KEY_PREFIX": "horilla",
        }
    }

# ========================================
# STATIC & MEDIA FILES
# ========================================
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
# STATICFILES_STORAGE = "whitenoise.storage.CompressedStaticFilesStorage"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}

MEDIA_URL = "/media/"
MEDIA_ROOT = os.path.join(BASE_DIR, "media/")

# ========================================
# AUTHENTICATION & SECURITY
# ========================================
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

AUTH_USER_MODEL = "horilla_auth.HorillaUser"

X_FRAME_OPTIONS = "SAMEORIGIN"

# What the pages load, sent as Content-Security-Policy-Report-Only: the browser lists anything
# else in its console and blocks nothing. The host of S3 uploads is added by itself. Empty the
# setting to leave the header out.
CONTENT_SECURITY_POLICY_REPORT_ONLY = {
    "default-src": ["'self'"],
    # The pages use inline scripts and handlers; htmx, Alpine and hyperscript build functions
    # from text.
    "script-src": [
        "'self'",
        "'unsafe-inline'",
        "'unsafe-eval'",
        "https://unpkg.com",
    ],
    "style-src": [
        "'self'",
        "'unsafe-inline'",
        "https://fonts.googleapis.com",
    ],
    "font-src": [
        "'self'",
        "data:",
        "https://fonts.gstatic.com",
    ],
    "img-src": ["'self'", "data:", "blob:", "https://ui-avatars.com"],
    "media-src": ["'self'", "blob:"],
    "frame-src": ["'self'", "blob:", "https://www.openstreetmap.org"],
    "connect-src": [
        "'self'",
        "https://cdn.jsdelivr.net",
        "https://lottie.host",
        "https://unpkg.com",
    ],
    "worker-src": ["'self'", "blob:"],
    "object-src": ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'self'"],
}
# Face check-in needs the camera and located punches need the position, on this site only.
PERMISSIONS_POLICY = (
    "camera=(self), geolocation=(self), microphone=(), payment=(), usb=(), "
    "serial=(), bluetooth=(), midi=(), display-capture=()"
)

# ========================================
# TEMPLATES
# ========================================
_TEMPLATE_LOADERS = [
    "horilla_dbtemplate.loaders.Loader",
    ("django.template.loaders.filesystem.Loader", [BASE_DIR / THEME_APP / "templates"]),
    "django.template.loaders.app_directories.Loader",
    ("django.template.loaders.filesystem.Loader", [BASE_DIR / "templates"]),
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": False,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                # Horilla dynamic context processors
                "horilla.config.get_MENUS",
                "base.context_processors.horilla_version",
                "base.context_processors.get_companies",
                "base.context_processors.white_labelling_company",
                "base.context_processors.doc_base_url",
                "base.context_processors.resignation_request_enabled",
                "base.context_processors.timerunner_enabled",
                "base.context_processors.intial_notice_period",
                "base.context_processors.check_candidate_self_tracking",
                "base.context_processors.check_candidate_self_tracking_rating",
                "base.context_processors.get_default_probation_period",
                "base.context_processors.get_initial_prefix",
                "base.context_processors.biometric_app_exists",
                "base.context_processors.enable_late_come_early_out_tracking",
                "base.context_processors.enable_profile_edit",
                "base.context_processors.export_access_enabled",
                "base.context_processors.navbar_languages",
                "base.context_processors.first_day_of_week",
                "horilla_tour.context_processors.pending_tours_flag",
                "horilla_crumbs.context_processors.breadcrumbs",
                "base.telemetry.context_processors.telemetry_banners",
                "base.registration.context_processors.registration_banner",
            ],
            "loaders": [("django.template.loaders.cached.Loader", _TEMPLATE_LOADERS)],
        },
    },
]

WSGI_APPLICATION = "horilla.wsgi.application"

# ========================================
# INTERNATIONALIZATION
# ========================================
LANGUAGE_CODE = "en-us"
TIME_ZONE = env("TIME_ZONE", default="Asia/Kolkata")
# First day of the week for calendar-week ranges such as the Quick Date
# "This Week" / "Last Week": 0 = Sunday, 1 = Monday ... 6 = Saturday.
# Monday matches the attendance dashboard and the other week filters.
# Read as text: an empty or invalid value falls back to Monday (see week_start).
HORILLA_FIRST_DAY_OF_WEEK = env("HORILLA_FIRST_DAY_OF_WEEK", default="1")
USE_I18N = True
USE_TZ = True

LANGUAGES = (
    ("en", "English (US)"),
    ("de", "Deutsch"),
    ("es", "Español"),
    ("fr", "Français"),
    ("ar", "العربية"),
    ("pt-br", "Português (Brasil)"),
    ("zh-hans", "简体中文"),
    ("zh-hant", "繁體中文"),
    ("it", "Italian"),
    ("tr", "Turkish"),
    ("uk", "Українська"),
    ("ro", "Română"),
    ("ru", "Русский"),
)

LOCALE_PATHS = [join(BASE_DIR, "horilla", "locale")]

# ========================================
# LOGGING, MESSAGES, OTHER GLOBALS
# ========================================
# There are ~79 getLogger() call sites and, until now, no LOGGING config, so all
# of them fell through to Django's defaults: unstructured, uncorrelated, and in
# production nothing but gunicorn's access log. JSON when DEBUG is off so log
# aggregators can parse it; human-readable locally.
from horilla.observability import build_logging_config  # noqa: E402

LOGGING = build_logging_config(
    debug=DEBUG, level=env("DJANGO_LOG_LEVEL", default="INFO")
)

# Error tracking. Does nothing unless SENTRY_DSN is set, so an open-source
# install sends nothing anywhere by default. PII is scrubbed in before_send
# rather than trusting the receiving project's config -- a stack trace here can
# hold salaries, bank details and reset tokens.
from horilla.__version__ import __version__ as _horilla_version  # noqa: E402
from horilla.observability import init_sentry  # noqa: E402

SENTRY_DSN = env("SENTRY_DSN", default="")
init_sentry(
    dsn=SENTRY_DSN,
    environment=HORILLA_ENV or ("development" if DEBUG else "production"),
    release=_horilla_version,
    traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.0),
)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

MESSAGE_TAGS = {
    messages.DEBUG: "oh-alert--warning",
    messages.INFO: "oh-alert--info",
    messages.SUCCESS: "oh-alert--success",
    messages.WARNING: "oh-alert--warning",
    messages.ERROR: "oh-alert--danger",
}

LOGIN_URL = "/login"
SIMPLE_HISTORY_REVERT_DISABLED = True

DJANGO_NOTIFICATIONS_CONFIG = {
    "USE_JSONFIELD": True,
    "SOFT_DELETE": True,
    "USE_WATCHED": True,
    "NOTIFICATIONS_STORAGE": "notifications.storage.DatabaseStorage",
    "TEMPLATE": "notifications.html",
}

# ========================================
# HORILLA-SPECIFIC SETTINGS
# ========================================
# Show the company's name and icon instead of Horilla's in the page title,
# favicon, login screens and emails. Read from the environment so a deployment
# from the published image can turn it on without a local_settings.py.
WHITE_LABELLING = env.bool("WHITE_LABELLING", default=False)
NESTED_SUBORDINATE_VISIBILITY = False
TWO_FACTORS_AUTHENTICATION = False
# When True, /ready/ returns 503 until run_scheduler has registered jobs.
# Off by default so Docker CI (web without the scheduler service) still passes.
HORILLA_REQUIRE_SCHEDULER = env.bool("HORILLA_REQUIRE_SCHEDULER", default=False)
# Days of scheduler job-run history (django_apscheduler's DjangoJobExecution)
# kept by the daily trim_scheduler_history job; older rows are deleted.
HORILLA_SCHEDULER_HISTORY_DAYS = env.int("HORILLA_SCHEDULER_HISTORY_DAYS", default=7)

SIDEBARS = [
    "employee",
    "attendance",
    "leave",
    "payroll",
    "recruitment",
    "onboarding",
    "offboarding",
    "surveys",
    "pms",
    "project",
    "asset",
    "helpdesk",
    "report",
]

# Audit logging is opt-in: the horilla_audit app registers models explicitly
# through its registry, driven by AuditModelConfig and a default whitelist
# (Employee, EmployeeWorkInformation, EmployeeBankDetails).
AUDITLOG_INCLUDE_ALL_MODELS = False
AUDITLOG_EXCLUDE_TRACKING_MODELS = (
    # "<app_name>",
    # "<app_name>.<model>"
)

EMAIL_BACKEND = "base.backends.ConfiguredEmailBackend"
# Optional app dynamic_fields: a field may be added to the records of these apps.
DYNAMIC_FIELD_APPS = env.list(
    "DYNAMIC_FIELD_APPS",
    default=[
        "asset",
        "attendance",
        "base",
        "employee",
        "helpdesk",
        "leave",
        "offboarding",
        "onboarding",
        "payroll",
        "pms",
        "project",
        "recruitment",
    ],
)
# A WhatsApp message that arrives later than this after it was sent is not handled.
WHATSAPP_MESSAGE_MAX_HOURS = env.int("WHATSAPP_MESSAGE_MAX_HOURS", default=24)
# Only for horilla.backends.ZimbraBackend: check the certificate of the mail server.
ZIMBRA_VERIFY_TLS = env.bool("ZIMBRA_VERIFY_TLS", default=True)

# Opens the first-run setup in the browser. Production has no default; the Docker
# container makes one when it is not set (see horilla/startup_secrets.py).
DB_INIT_PASSWORD = env("DB_INIT_PASSWORD", default="")
# Accept the documented development setup password from the Docker gateway. Only for
# the development docker-compose.yml; never in effect in production.
HORILLA_DEV_COMPOSE = env.bool("HORILLA_DEV_COMPOSE", default=False)

# ========================================
# PERMISSIONS / CUSTOM LOGIC
# ========================================
# When True, group permissions are scoped per company via
# base.models.CompanyGroupAssignment (resolved by CompanyScopedBackend).
# When False, legacy behavior: user.groups grant permissions globally.
# Instant rollback switch: set the COMPANY_SCOPED_PERMISSIONS env var to False.
COMPANY_SCOPED_PERMISSIONS = env.bool("COMPANY_SCOPED_PERMISSIONS", default=True)

# Whether new Python tax formulas can be created, saved or test-run. Off by
# default: a formula is code that runs on the server for every payslip, so it is
# opt-in. Formulas already stored keep being evaluated either way, so turning
# this off never stops a payroll run; it only stops new code going in.
HORILLA_ALLOW_PYTHON_TAX_FORMULAS = env.bool(
    "HORILLA_ALLOW_PYTHON_TAX_FORMULAS", default=False
)

# Attendance devices (biometric/connections.py, biometric/punches.py).
# Names, addresses or networks that are always accepted as a device, for example
# a tunnel that ends on this server (127.0.0.1).
BIOMETRIC_ALLOWED_HOSTS = env.list("BIOMETRIC_ALLOWED_HOSTS", default=[])
# Accept devices on public addresses only. Off: a device in the office network
# (10.x, 192.168.x) is normal.
BIOMETRIC_BLOCK_PRIVATE_ADDRESSES = env.bool(
    "BIOMETRIC_BLOCK_PRIVATE_ADDRESSES", default=False
)
# Devices reached over https:// whose certificate is not checked (self-signed).
BIOMETRIC_UNVERIFIED_TLS_HOSTS = env.list("BIOMETRIC_UNVERIFIED_TLS_HOSTS", default=[])
# A punch may be this many minutes ahead of the server's clock, and at most this
# many days old. Any other punch is written to the log and not saved.
BIOMETRIC_PUNCH_FUTURE_MINUTES = env.int("BIOMETRIC_PUNCH_FUTURE_MINUTES", default=10)
BIOMETRIC_PUNCH_MAX_DAYS = env.int("BIOMETRIC_PUNCH_MAX_DAYS", default=366)

# The answers of an anonymous survey are shown in groups of at least this many, in the
# results and in the export. 1 shows each answer at once.
HORILLA_SURVEY_MIN_ANONYMOUS_ANSWERS = env.int(
    "HORILLA_SURVEY_MIN_ANONYMOUS_ANSWERS", default=3
)

# The API documentation (/api/swagger/, /api/redoc/) is for signed-in administrators.
# True opens it to everybody, for a development server.
HORILLA_API_DOCS_PUBLIC = env.bool("HORILLA_API_DOCS_PUBLIC", default=False)

# Calendar days from approval. Zero leaves new awards undated.
HORILLA_COMP_OFF_EXPIRY_DAYS = env.int("HORILLA_COMP_OFF_EXPIRY_DAYS", default=0)
if HORILLA_COMP_OFF_EXPIRY_DAYS < 0:
    raise ImproperlyConfigured("HORILLA_COMP_OFF_EXPIRY_DAYS cannot be negative.")

# What one tax formula may use before it is stopped.
HORILLA_TAX_FORMULA_SECONDS = env.float("HORILLA_TAX_FORMULA_SECONDS", default=2.0)
HORILLA_TAX_FORMULA_MEMORY_MB = env.int("HORILLA_TAX_FORMULA_MEMORY_MB", default=256)

# ========================================
# LIMITS FOR FILES, SHEETS AND PERIODS
# ========================================
# The names, the numbers and what each one is for: horilla/upload_limits.py.
# Every one can be set as an environment variable of the same name.
for _name, _default in UPLOAD_LIMITS.items():
    globals()[_name] = env.int(_name, default=_default)
# Face checks of one person in a minute (registration, punches): 0 is no limit.
HORILLA_FACE_CHECKS_PER_MINUTE = env.int("HORILLA_FACE_CHECKS_PER_MINUTE", default=20)
# Frames for the on-screen guidance of one person in a minute: 0 is no limit.
HORILLA_FACE_GUIDES_PER_MINUTE = env.int("HORILLA_FACE_GUIDES_PER_MINUTE", default=300)
# How many resumes one person may have read for the application form in a minute.
HORILLA_RESUME_READS_PER_MINUTE = env.int("HORILLA_RESUME_READS_PER_MINUTE", default=20)
# The text of a resume is read in a process of its own that ends after so many seconds
# or at so much memory (Linux). The second time is for a whole list of resumes.
HORILLA_RESUME_SECONDS = env.float("HORILLA_RESUME_SECONDS", default=5.0)
HORILLA_RESUME_LIST_SECONDS = env.float("HORILLA_RESUME_LIST_SECONDS", default=15.0)
HORILLA_RESUME_MEMORY_MB = env.int("HORILLA_RESUME_MEMORY_MB", default=512)
# A data import that was not finished: after this many hours the uploaded sheet
# and the corrections made to it are deleted.
HORILLA_IMPORT_KEEP_HOURS = env.int("HORILLA_IMPORT_KEEP_HOURS", default=24)

# Installation intelligence (docs/installation-intelligence.md).
# Usage reports: sent only after a superuser accepts the terms and privacy screen at first
# login. HORILLA_TELEMETRY=False forbids them and hides that screen.
HORILLA_TELEMETRY = env.bool("HORILLA_TELEMETRY", default=True)
# Version notices: on by default, identifier-free. False forbids them.
HORILLA_VERSION_CHECK = env.bool("HORILLA_VERSION_CHECK", default=True)
HORILLA_TELEMETRY_LOCAL = env.bool("HORILLA_TELEMETRY_LOCAL", default=False)
# Optional web address of the full privacy notice. When set (https only), the "full privacy
# notice" and "What is sent" links go there; empty serves docs/installation-intelligence.md.
HORILLA_TELEMETRY_NOTICE_URL = env("HORILLA_TELEMETRY_NOTICE_URL", default="")
HORILLA_INSTALLATION_ID = env("HORILLA_INSTALLATION_ID", default="")
HORILLA_EDITION = env("HORILLA_EDITION", default="community")
# Installation registration (base/registration): a new installation asks its administrator
# for contact details at the end of setup. False switches the step off entirely: the wizard has
# four steps, nothing is required, no reminder, no Support page. It never applies in test
# runs, CI, or any edition other than community. DEBUG does not switch it off (most installations
# keep DEBUG=True from the example settings): a developer sets HORILLA_REGISTRATION=False.
HORILLA_REGISTRATION = env.bool("HORILLA_REGISTRATION", default=True)
# False (the default) hides the self-service "Delete my registration" button and refuses the request.
# Deletion is then done by the Horilla team on request. True gives administrators the button.
HORILLA_REGISTRATION_ALLOW_DELETE = env.bool(
    "HORILLA_REGISTRATION_ALLOW_DELETE", default=False
)
# Optional https address of the registration endpoint (staging); empty uses the default host.
HORILLA_REGISTRATION_URL = env("HORILLA_REGISTRATION_URL", default="")
# Optional https address of the full privacy notice shown on the registration form.
HORILLA_REGISTRATION_NOTICE_URL = env("HORILLA_REGISTRATION_NOTICE_URL", default="")

NO_PERMISSION_MODALS = [
    "companygroupassignment",
    "historicalbonuspoint",
    "assetreport",
    "assetdocuments",
    "returnimages",
    "holiday",
    "companyleave",
    "historicalavailableleave",
    "historicalleaverequest",
    "historicalleaveallocationrequest",
    "leaverequestconditionapproval",
    "historicalcompensatoryleaverequest",
    "employeepastleaverestrict",
    "overrideleaverequests",
    "historicalrotatingworktypeassign",
    "employeeshiftday",
    "historicalrotatingshiftassign",
    "historicalworktyperequest",
    "historicalshiftrequest",
    "multipleapprovalmanagers",
    "attachment",
    "announcementview",
    "emaillog",
    "driverviewed",
    "dashboardemployeecharts",
    "attendanceallowedip",
    "tracklatecomeearlyout",
    "historicalcontract",
    "overrideattendance",
    "overrideleaverequest",
    "overrideworkinfo",
    "multiplecondition",
    "historicalpayslip",
    "reimbursementmultipleattachment",
    "workrecord",
    "historicalticket",
    "skill",
    "historicalcandidate",
    "rejectreason",
    "historicalrejectedcandidate",
    "rejectedcandidate",
    "stagefiles",
    "stagenote",
    "questionordering",
    "recruitmentsurveyordering",
    "recruitmentsurveyanswer",
    "recruitmentgeneralsetting",
    "resume",
    "recruitmentmailtemplate",
    "profileeditfeature",
]

FILE_STORAGE = FileSystemStorage(location="csv_tmp/")

HORILLA_DATE_FORMATS = {
    "DD/MM/YY": "%d/%m/%y",
    "DD-MM-YYYY": "%d-%m-%Y",
    "DD.MM.YYYY": "%d.%m.%Y",
    "DD/MM/YYYY": "%d/%m/%Y",
    "MM/DD/YYYY": "%m/%d/%Y",
    "YYYY-MM-DD": "%Y-%m-%d",
    "YYYY/MM/DD": "%Y/%m/%d",
    "MMMM D, YYYY": "%B %d, %Y",
    "DD MMMM, YYYY": "%d %B, %Y",
    "MMM. D, YYYY": "%b. %d, %Y",
    "D MMM. YYYY": "%d %b. %Y",
    "dddd, MMMM D, YYYY": "%A, %B %d, %Y",
}

HORILLA_TIME_FORMATS = {
    "hh:mm A": "%I:%M %p",  # 12-hour format
    "HH:mm": "%H:%M",  # 24-hour format
    "HH:mm:ss.SSSSSS": "%H:%M:%S.%f",  # 24-hour format with seconds and microseconds
}


APP_URLS = [
    "base.urls",
    "employee.urls",
]

APPS = [
    "auth",
    "base",
    "employee",
    "horilla_documents",
    "horilla_automations",
]

# ========================================
# LDAP CONFIGURATION (Default)
# ========================================
AUTH_LDAP_SERVER_URI = env("AUTH_LDAP_SERVER_URI", default="ldap://127.0.0.1:389")
AUTH_LDAP_BIND_DN = env("AUTH_LDAP_BIND_DN", default="cn=admin,dc=horilla,dc=com")
AUTH_LDAP_BIND_PASSWORD = env("AUTH_LDAP_BIND_PASSWORD", default="")
# The certificate of an ldaps:// server is checked by the import commands. Name
# the authority of an own certificate here, or switch the check off on purpose.
LDAP_VERIFY_TLS = env.bool("LDAP_VERIFY_TLS", default=True)
LDAP_CA_CERT_FILE = env("LDAP_CA_CERT_FILE", default="")

AUTH_LDAP_USER_ATTR_MAP = {
    "first_name": "givenName",
    "last_name": "sn",
    "email": "mail",
}

# Default LDAP settings
DEFAULT_LDAP_CONFIG = {
    "LDAP_SERVER": env("LDAP_SERVER", default="ldap://127.0.0.1:389"),
    "BIND_DN": env("BIND_DN", default="cn=admin,dc=horilla,dc=com"),
    "BIND_PASSWORD": env("BIND_PASSWORD", default=""),
    "BASE_DN": env("BASE_DN", default="ou=users,dc=horilla,dc=com"),
}

# CompanyScopedBackend subclasses ModelBackend; it behaves identically while
# COMPANY_SCOPED_PERMISSIONS is False. It must REPLACE ModelBackend (Django
# unions grants across backends, so listing both would keep global perms).
AUTHENTICATION_BACKENDS = [
    # MUST be first: AxesStandaloneBackend short-circuits authenticate() for a
    # locked-out user, so any backend listed ahead of it would still verify the
    # password and let an attacker keep testing credentials.
    "axes.backends.AxesStandaloneBackend",
    "base.auth_backends.CompanyScopedBackend",
    # "django_auth_ldap.backend.LDAPBackend",
]

AUTH_LDAP_ALWAYS_UPDATE_USER = True

# ========================================
# BRUTE-FORCE PROTECTION (django-axes)
# ========================================
# The login view previously accepted unlimited attempts: no counter, no
# lockout, no delay, and no rate limiting at the proxy either.
#
# Lock on the (username, IP) pair rather than IP alone -- IP-only locks out
# everyone behind a shared NAT when one account is attacked, and username-only
# lets an attacker lock a known user out on purpose (a denial-of-service).
AXES_FAILURE_LIMIT = env.int("AXES_FAILURE_LIMIT", default=5)
AXES_COOLOFF_TIME = timedelta(minutes=env.int("AXES_COOLOFF_MINUTES", default=30))
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True
# Count only real failures; a lockout response is not itself a new attempt.
AXES_LOCKOUT_TEMPLATE = None
AXES_ENABLE_ADMIN = True
# Behind nginx the client IP is in X-Forwarded-For, but a client can write
# that header too. horilla/client_ip.py believes it only for a connection from
# one of these reverse proxies (IPs, CIDR ranges or hostnames; the Docker setup
# uses "nginx"), reading the entry the proxy itself appended. Empty: no proxy,
# the header is ignored, and behind a proxy that is not listed every visitor
# has the proxy's address: one person's wrong passwords then lock that account
# for everybody, and the rate limits count all visitors together. The log says
# so when it sees it. Also used for the API rate limits and the attendance
# office-IP restriction.
HORILLA_TRUSTED_PROXIES = env.list("HORILLA_TRUSTED_PROXIES", default=[])
AXES_CLIENT_IP_CALLABLE = "horilla.client_ip.client_ip"

# Idle-session timeout. Django's default is a fixed two weeks from login;
# saving the session on every request turns SESSION_COOKIE_AGE into an
# inactivity window instead, which is what access-control audits ask for.
SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=12 * 60 * 60)
SESSION_SAVE_EVERY_REQUEST = True

# Rate limiting is production protection, not behaviour the rest of the suite
# should have to work around. Throttle counters live in the cache keyed by
# client IP, and the test client always presents the same one, so every login
# the suite makes accumulates into a single bucket: with six API test modules
# logging in, later tests fail with 429 for reasons unrelated to what they
# assert.
#
# Disabling the rates here rather than clearing the cache per test keeps the
# mechanism in one place. horilla_api/tests/test_throttling.py still proves
# the throttles work, because it sets its own rate on
# SimpleRateThrottle.THROTTLE_RATES -- the class attribute the throttle
# actually reads -- rather than relying on these settings.
if "test" in sys.argv:
    REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] = {
        scope: None for scope in REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    }
    HORILLA_FACE_CHECKS_PER_MINUTE = HORILLA_FACE_GUIDES_PER_MINUTE = 0
