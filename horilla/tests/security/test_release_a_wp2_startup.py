"""How Horilla starts: the settings are imported in a fresh process for each case."""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import skipIf

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[3]

GOOD = {
    "DEBUG": "False",
    "SECRET_KEY": "unit-test-only-value-that-is-long-enough-0001",  # gitleaks:allow
    "ALLOWED_HOSTS": "hr.example.test,localhost",
    "CSRF_TRUSTED_ORIGINS": "https://hr.example.test",
    "DB_INIT_PASSWORD": "unit-test-only-setup-pass",  # gitleaks:allow
}
LOCAL = {
    "DEBUG": "True",
    "SECRET_KEY": "django-insecure-default-key",
    "ALLOWED_HOSTS": "localhost,127.0.0.1",
}


def start(env, show="settings.IS_PRODUCTION"):
    """Import the settings with only `env` set; returns (exit code, output)."""
    base = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "PYTHONPATH", "DYLD_FALLBACK_LIBRARY_PATH")
        if key in os.environ
    }
    base.update(DJANGO_SETTINGS_MODULE="horilla.settings", PYTHONDONTWRITEBYTECODE="1")
    base.update(env)
    code = f"from django.conf import settings; settings.DEBUG; print('OUT', {show})"
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=base,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.returncode, done.stdout + done.stderr


@skipIf((ROOT / ".env").exists(), "a local .env would fill in what the test leaves out")
class StartUp(SimpleTestCase):
    def assertRefused(self, env, *needles):
        code, out = start(env)
        self.assertNotEqual(code, 0, f"started with {sorted(env)}: {out[-300:]}")
        self.assertIn("ImproperlyConfigured", out)
        for needle in needles:
            self.assertIn(needle, out)

    def assertStarts(self, env, show="settings.IS_PRODUCTION"):
        code, out = start(env, show)
        self.assertEqual(code, 0, out[-1500:])
        return out.rsplit("OUT", 1)[1].strip()

    def test_a_correct_production_configuration_starts(self):
        self.assertEqual(self.assertStarts(GOOD), "True")

    def test_an_empty_environment_is_refused_and_says_what_to_do(self):
        self.assertRefused(
            {}, "production security check failed", "SECRET_KEY", ".env.dist"
        )

    def test_debug_is_off_when_it_is_not_set(self):
        env = {key: value for key, value in GOOD.items() if key != "DEBUG"}
        self.assertEqual(self.assertStarts(env, "settings.DEBUG"), "False")

    def test_a_wildcard_host_is_refused_in_production(self):
        for hosts in (
            "*",
            "hr.example.test,*",
            "hr.example.test, *",
            "*.example.test",
            ".",
            ".test",
            "",
        ):
            with self.subTest(hosts=hosts):
                self.assertRefused({**GOOD, "ALLOWED_HOSTS": hosts}, "ALLOWED_HOSTS")

    def test_a_subdomain_pattern_and_spaces_are_accepted_in_production(self):
        env = {**GOOD, "ALLOWED_HOSTS": ".example.test, hr.other.test"}
        self.assertEqual(
            self.assertStarts(env, "settings.ALLOWED_HOSTS"),
            "['.example.test', 'hr.other.test']",
        )

    def test_a_known_or_missing_setup_password_is_refused_in_production(self):
        for value in (
            "",
            "change-me",
            "change-me-db-init-password",
            "Change-Me-something-else",
            "replace-with-your-own-init-password",
            "dev-init-password-change-in-production",
            "d3f6a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d",
        ):
            with self.subTest(value=value):
                self.assertRefused(
                    {**GOOD, "DB_INIT_PASSWORD": value}, "DB_INIT_PASSWORD"
                )

    def test_a_short_setup_password_of_their_own_gives_a_warning(self):
        # Installations that finished their setup long ago must start after an upgrade.
        code, out = start({**GOOD, "DB_INIT_PASSWORD": "qz7-Kp"})
        self.assertEqual(code, 0, out[-1500:])
        self.assertIn("DB_INIT_PASSWORD is shorter than 12 characters", out)
        self.assertNotIn("qz7-Kp", out)
        self.assertNotIn("DB_INIT_PASSWORD is", start(GOOD)[1])

    def test_the_development_setup_switch_is_off_in_production(self):
        show = "settings.HORILLA_DEV_COMPOSE"
        switch = {"HORILLA_DEV_COMPOSE": "1"}
        self.assertEqual(self.assertStarts({**LOCAL, **switch}, show), "True")
        self.assertEqual(self.assertStarts(LOCAL, show), "False")
        for env in (
            {**GOOD, **switch},
            {**GOOD, **switch, "DEBUG": "True", "HORILLA_ENV": "production"},
        ):
            self.assertEqual(self.assertStarts(env, show), "False")

    def test_a_known_key_with_debug_is_for_local_use_only(self):
        self.assertEqual(self.assertStarts(LOCAL), "False")
        for hosts in ("*", "hr.example.test", "localhost,192.168.1.20"):
            with self.subTest(hosts=hosts):
                self.assertRefused({**LOCAL, "ALLOWED_HOSTS": hosts}, "SECRET_KEY")

    def test_debug_with_an_own_key_may_use_other_hosts(self):
        env = {**LOCAL, "SECRET_KEY": GOOD["SECRET_KEY"], "ALLOWED_HOSTS": "dev.test"}
        self.assertEqual(self.assertStarts(env), "False")

    def test_debug_without_hosts_listens_to_local_names_only(self):
        hosts = self.assertStarts({"DEBUG": "True"}, "settings.ALLOWED_HOSTS")
        self.assertNotIn("*", hosts)
        self.assertIn("localhost", hosts)

    def test_the_example_file_gives_a_local_start(self):
        env = dict(assignments(ROOT / ".env.dist"))
        env.pop("DATABASE_URL")
        self.assertEqual(self.assertStarts(env), "False")

    def test_the_example_file_does_not_start_in_production(self):
        env = dict(assignments(ROOT / ".env.dist"))
        env["DEBUG"] = "False"
        self.assertRefused(env, "SECRET_KEY")

    def test_the_mail_link_address_must_be_a_web_address(self):
        env = {**GOOD, "HORILLA_BASE_URL": "https://hr.example.test/"}
        self.assertEqual(
            self.assertStarts(env, "settings.HORILLA_BASE_URL"),
            "https://hr.example.test",
        )
        for value in ("hr.example.test", "ftp://hr.example.test", "https://a b"):
            with self.subTest(value=value):
                self.assertRefused(
                    {**GOOD, "HORILLA_BASE_URL": value}, "HORILLA_BASE_URL"
                )


ASSIGNMENT = re.compile(
    r"""^[\s#>-]*(?:-e\s+)?(SECRET_KEY|DB_INIT_PASSWORD)\s*[=:]\s*["']?([^\s"'\\]+)"""
)
PLAIN = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")


def assignments(path):
    for line in path.read_text().splitlines():
        if match := PLAIN.match(line):
            yield match.groups()


def shipped_values():
    """(file, name, value) for each secret written in a shipped example or guide."""
    files = [ROOT / ".env.dist", *ROOT.glob("docker-compose*.yml"), *ROOT.glob("*.md")]
    files += [*(ROOT / "docker").rglob("*.md"), *(ROOT / "docs").rglob("*.md")]
    for path in files:
        for line in path.read_text().splitlines():
            match = ASSIGNMENT.match(line)
            if match and not match.group(2).startswith("$"):
                yield path.relative_to(ROOT), *match.groups()


class ShippedExamples(SimpleTestCase):
    """No value that anybody can read in this repository is accepted in production."""

    def test_each_value_is_refused(self):
        from horilla.settings.security import validate_production_secrets

        values = list(shipped_values())
        self.assertGreaterEqual(len(values), 4, "the examples were not found")
        for path, name, value in values:
            secrets = {
                "SECRET_KEY": GOOD["SECRET_KEY"],
                "DB_INIT_PASSWORD": GOOD["DB_INIT_PASSWORD"],
                name: value,
            }
            with self.subTest(file=str(path), name=name, value=value):
                with self.assertRaisesMessage(ImproperlyConfigured, name):
                    validate_production_secrets(
                        secrets["SECRET_KEY"],
                        ["hr.example.test"],
                        secrets["DB_INIT_PASSWORD"],
                    )

    def test_own_values_are_accepted(self):
        from horilla.settings.security import validate_production_secrets

        validate_production_secrets(
            GOOD["SECRET_KEY"], ["hr.example.test"], GOOD["DB_INIT_PASSWORD"]
        )

    def test_the_development_ports_are_for_this_computer_only(self):
        text = (ROOT / "docker-compose.yml").read_text()
        self.assertIn('"127.0.0.1:8000:8000"', text)
        self.assertNotIn('- "8000:8000"', text)

    def test_only_the_development_stack_sets_the_setup_switch(self):
        self.assertIn(
            "- HORILLA_DEV_COMPOSE=1", (ROOT / "docker-compose.yml").read_text()
        )
        production = (ROOT / "docker-compose.prod.yml").read_text()
        self.assertNotIn("HORILLA_DEV_COMPOSE", production)
        # Both services replace the development environment instead of adding to it.
        for service in ("web", "scheduler"):
            block = re.search(
                rf"^  {service}:\n((?:    .*\n|\s*\n|  +#.*\n)+)", production, re.M
            ).group(1)
            self.assertIn("    environment: !override\n", block)
        self.assertNotIn("HORILLA_DEV_COMPOSE", (ROOT / ".env.dist").read_text())


class GeneratedSecrets(SimpleTestCase):
    """What the container start-up script does when a secret is not set."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.media = self.root / "media"
        self.secrets = self.root / "secrets"
        self.secrets.mkdir()

    def resolve(self, name, mounted=True, **env):
        from unittest import mock

        from horilla import startup_secrets

        env.setdefault("HORILLA_SECRETS_DIR", str(self.secrets))
        with mock.patch.object(
            startup_secrets, "MEDIA_DIR", self.media
        ), mock.patch.object(
            startup_secrets.os.path, "ismount", return_value=mounted
        ), mock.patch.object(
            startup_secrets.sys, "stderr"
        ) as stderr:
            value = startup_secrets.ensure(name, env)
        self.log = "".join(str(call.args[0]) for call in stderr.write.call_args_list)
        return value

    def files(self):
        return sorted(
            str(path.relative_to(self.root))
            for path in self.root.rglob("*")
            if path.is_file()
        )

    def test_a_key_is_made_once_outside_the_media_folder(self):
        first = self.resolve("SECRET_KEY")
        self.assertGreaterEqual(len(first), 50)
        self.assertEqual(self.files(), ["secrets/.generated_secret_key"])
        self.assertEqual(self.resolve("SECRET_KEY"), first)
        mode = (self.secrets / ".generated_secret_key").stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_the_media_folder_is_used_when_the_secrets_folder_is_not_kept(self):
        self.resolve("SECRET_KEY", mounted=False)
        self.assertEqual(self.files(), ["media/.generated_secret_key"])

    def test_the_key_of_an_existing_installation_stays(self):
        self.media.mkdir()
        (self.media / ".generated_secret_key").write_text("the-key-in-use")
        self.assertEqual(self.resolve("SECRET_KEY"), "the-key-in-use")
        self.assertEqual(self.files(), ["media/.generated_secret_key"])

    def test_an_own_value_is_left_alone(self):
        for name in ("SECRET_KEY", "DB_INIT_PASSWORD"):
            self.assertEqual(self.resolve(name, **{name: "own"}), "own")
        self.assertEqual(self.files(), [])

    def test_a_key_in_use_is_never_replaced_silently(self):
        # Published in the Docker Hub guide, so installations may run on it. The start-up
        # check stops with an explanation; a silent change would make saved secrets unreadable.
        value = "replace-with-50-plus-random-characters"
        self.assertEqual(self.resolve("SECRET_KEY", SECRET_KEY=value), value)

    def test_a_setup_password_is_made_in_production_and_not_logged(self):
        from horilla.startup_secrets import setup_password_problem

        value = self.resolve("DB_INIT_PASSWORD", DEBUG="0")
        self.assertIsNone(setup_password_problem(value))
        self.assertNotIn(value, self.log)
        self.assertIn(".generated_db_init_password", self.log)
        for published in ("change-me-db-init-password", "replace-with-your-own"):
            self.assertEqual(
                self.resolve("DB_INIT_PASSWORD", DB_INIT_PASSWORD=published), value
            )

    def test_development_keeps_the_documented_setup_password(self):
        value = "dev-init-password-change-in-production"
        self.assertEqual(
            self.resolve("DB_INIT_PASSWORD", DEBUG="1", DB_INIT_PASSWORD=value), value
        )
        self.assertEqual(self.files(), [])

    @skipIf((ROOT / ".env").exists(), "a local .env would fill in the missing values")
    def test_other_commands_in_the_container_use_the_generated_values(self):
        # `docker compose exec web python manage.py ...` does not pass the start-up script.
        key = self.resolve("SECRET_KEY")
        password = self.resolve("DB_INIT_PASSWORD")
        env = {k: v for k, v in GOOD.items() if k not in ("SECRET_KEY",)}
        env.update(DB_INIT_PASSWORD="", HORILLA_SECRETS_DIR=str(self.secrets))
        code, out = start(env, "settings.SECRET_KEY, settings.DB_INIT_PASSWORD")
        self.assertEqual(code, 0, out[-1500:])
        self.assertIn(f"OUT {key} {password}", out)
