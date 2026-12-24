"""
SECRET_KEY and DB_INIT_PASSWORD: which values are only examples, and the ones
the Docker container makes for itself when none is set.

The container start-up script runs ``python -m horilla.startup_secrets NAME``.
A generated value is kept in a file, so it stays the same after a restart, and
the settings read the same file, so ``docker compose exec web python manage.py
...`` works too. The log names the file and never shows the value.

This module must not import the settings: the settings import it.
"""

import os
import secrets
import sys
import tempfile
from pathlib import Path

MEDIA_DIR = Path(__file__).resolve().parent.parent / "media"

GENERATED_FILES = {
    "SECRET_KEY": ".generated_secret_key",
    "DB_INIT_PASSWORD": ".generated_db_init_password",
}

# Values that were or are published in this repository.
INSECURE_SECRET_KEYS = frozenset(
    {
        "django-insecure-default-key",
        "dev-secret-key-change-in-production",
        "change-me",
        "django-insecure-j8op9)1q8$1&0^s&p*_0%d#pr@w9qj@1o=3#@d=a(^@9@zd@%j",
    }
)
INSECURE_DB_INIT_PASSWORDS = frozenset(
    {
        "d3f6a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d",
        "dev-init-password-change-in-production",
    }
)
# How the examples and guides write "put your own value here".
PLACEHOLDER_PREFIXES = ("change-me", "changeme", "replace-with", "replace-me")
DB_INIT_PASSWORD_MIN_LENGTH = 12


def _is_placeholder(value):
    return value.strip().lower().startswith(PLACEHOLDER_PREFIXES)


def is_published_key(value):
    """Whether this SECRET_KEY is an example that anybody can read."""
    return (
        value in INSECURE_SECRET_KEYS
        or value.startswith("django-insecure-")
        or _is_placeholder(value)
    )


def is_published_password(value):
    """Whether this DB_INIT_PASSWORD is an example that anybody can read."""
    return value in INSECURE_DB_INIT_PASSWORDS or _is_placeholder(value)


def setup_password_problem(value):
    """Why this DB_INIT_PASSWORD protects nothing, or None when it is fine."""
    if not value:
        return "is not set"
    if is_published_password(value):
        return "is an example value that anybody can read"
    if len(value) < DB_INIT_PASSWORD_MIN_LENGTH:
        return f"is shorter than {DB_INIT_PASSWORD_MIN_LENGTH} characters"
    return None


def _is_replaceable(name, value):
    """
    Whether the container uses its own value instead of this one.

    A SECRET_KEY starting with "replace-with" is not replaced although it is
    published: an installation may be running on it, and a new key makes its
    saved encrypted values unreadable. The production check stops instead and
    leaves the decision to the administrator.
    """
    if not value:
        return True
    if name == "SECRET_KEY":
        return (
            value in INSECURE_SECRET_KEYS
            or value.startswith("django-insecure-")
            or value.startswith("change-me")
        )
    return is_published_password(value)


def _kept_file(name, env):
    """The file that already holds a generated value, or None."""
    for folder in (env.get("HORILLA_SECRETS_DIR"), MEDIA_DIR):
        if folder and (path := Path(folder) / GENERATED_FILES[name]).is_file():
            return path
    return None


def stored_or(name, value, env=os.environ):
    """`value`, or the generated one when `value` is missing or an example."""
    if _is_replaceable(name, value) and (path := _kept_file(name, env)):
        return path.read_text().strip()
    return value


def _new_file(name, env):
    """
    Create the file with a new random value and return its path.

    HORILLA_SECRETS_DIR is used only when it is a mounted volume, because a
    value written into the container itself is lost with the container. Without
    that volume the media folder is used, which every setup keeps.
    """
    folder = env.get("HORILLA_SECRETS_DIR")
    if not (folder and os.path.ismount(folder) and os.access(folder, os.W_OK)):
        folder = MEDIA_DIR
    path = Path(folder) / GENERATED_FILES[name]
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written aside (mode 0600) and linked: when the web and the scheduler
    # container start together, both end up with the one that was first.
    handle, aside = tempfile.mkstemp(prefix=".generated_", dir=path.parent)
    try:
        with os.fdopen(handle, "w") as file:
            file.write(secrets.token_urlsafe(48))
        try:
            os.link(aside, path)
        except FileExistsError:
            pass
        except OSError:  # a volume without hard links
            if not path.exists():
                os.replace(aside, path)
    finally:
        Path(aside).unlink(missing_ok=True)
    return path


def _is_production(env):
    debug = env.get("DEBUG", "").strip().lower()
    return (
        debug not in ("true", "on", "ok", "y", "yes", "1")
        or env.get("HORILLA_ENV", "").strip().lower() == "production"
    )


def ensure(name, env=os.environ):
    """The value to start with; makes and keeps one when none is set."""
    value = env.get(name, "")
    if not _is_replaceable(name, value):
        return value
    if name == "DB_INIT_PASSWORD" and not _is_production(env):
        # Development keeps the password written in the guide.
        return value
    path = _kept_file(name, env)
    if path is None:
        path = _new_file(name, env)
        sys.stderr.write(f"Generated a {name} and saved it to {path}\n")
    else:
        sys.stderr.write(f"Using the generated {name} from {path}\n")
    return path.read_text().strip()


if __name__ == "__main__":
    sys.stdout.write(ensure(sys.argv[1]))
