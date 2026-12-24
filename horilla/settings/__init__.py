"""
horilla/settings/__init__.py
Combines official base settings + client overrides.
"""

from .base import *

# Import client overrides (if file exists)
try:
    from .addons import *
    from .local_settings import *
except ImportError:
    pass

# ========================================
# PRODUCTION SECURITY GATES
# ========================================
# Fail closed when DEBUG=False or HORILLA_ENV=production. Runs after the client
# overrides, so it judges the values that are really in force.
from horilla.settings.security import (  # noqa: E402
    LOCAL_DB_INIT_PASSWORD,
    LOCAL_HOSTS,
    LOCAL_SECRET_KEY,
    apply_secure_defaults,
    clean_base_url,
    is_local_host,
    is_production_mode,
    validate_debug_secrets,
    validate_production_secrets,
)
from horilla.startup_secrets import stored_or  # noqa: E402

IS_PRODUCTION = is_production_mode(DEBUG, HORILLA_ENV)
HORILLA_BASE_URL = clean_base_url(HORILLA_BASE_URL)
SECRET_KEY = stored_or("SECRET_KEY", SECRET_KEY)

if IS_PRODUCTION:
    DB_INIT_PASSWORD = stored_or("DB_INIT_PASSWORD", DB_INIT_PASSWORD)
    validate_production_secrets(SECRET_KEY, ALLOWED_HOSTS, DB_INIT_PASSWORD)
    # Reached with an empty list only where the check above is switched off,
    # because the hostnames are filtered in front of Horilla.
    ALLOWED_HOSTS = ALLOWED_HOSTS or ["*"]
    for _name, _value in apply_secure_defaults(env, DEBUG).items():
        globals().setdefault(_name, _value)  # a client override wins
else:
    SECRET_KEY = SECRET_KEY or LOCAL_SECRET_KEY
    ALLOWED_HOSTS = ALLOWED_HOSTS or list(LOCAL_HOSTS)
    validate_debug_secrets(SECRET_KEY, ALLOWED_HOSTS)

# A development server that answers to local names only. The caller writes the Host
# header, so this does not say where a request comes from (see base/views.py,
# _is_same_computer).
IS_LOCAL_DEBUG = not IS_PRODUCTION and all(map(is_local_host, ALLOWED_HOSTS))
# Set by the development docker-compose.yml only, whose port is bound to this
# computer: there every browser arrives with the address of the Docker gateway.
HORILLA_DEV_COMPOSE = HORILLA_DEV_COMPOSE and not IS_PRODUCTION
if IS_LOCAL_DEBUG:
    DB_INIT_PASSWORD = DB_INIT_PASSWORD or LOCAL_DB_INIT_PASSWORD
