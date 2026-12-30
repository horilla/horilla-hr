# AGENTS.md

Instructions for AI coding agents working on Horilla HR, an open-source HRMS built
with Django, Django templates and HTMX. See also [CONTRIBUTING.md](CONTRIBUTING.md).

## Setup

CI uses Python 3.12 and PostgreSQL 16.

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.dist .env
```

Or run the Docker stack (web, database and Redis) with `make dev`.

Before running outside Docker, edit `.env`:

- Comment out `DATABASE_URL` to use SQLite. The template value points to the Docker
  host `db`.
- Set `HORILLA_REGISTRATION=False`, `HORILLA_TELEMETRY=0` and
  `HORILLA_VERSION_CHECK=0` so development installs send nothing.

Redis is used only when `REDIS_URL` is set. PDF and spaCy dependencies may need system
libraries; see `.github/workflows/quality.yml`.

## Checks to run before finishing

```bash
ruff check .
python manage.py check
python manage.py check --fail-level WARNING --tag horilla.tenancy
python manage.py makemigrations --check --dry-run
```

## Tests

```bash
python manage.py test <app>      # one app
make test-smoke                  # all first-party apps
make test-cov                    # what CI runs, with the coverage floor
```

Tests live in `<app>/tests/`. Add or update tests with any behaviour change. Never
lower the coverage floor in the `Makefile` to make a build pass.

## Formatting

- Format changed Python files with Black, and sort imports with
  `isort --profile black`. `pre-commit install` runs both, plus Ruff.
- Do not use `ruff format`, and do not reformat files you are not otherwise changing.
- Do not widen or loosen the Ruff rule set in `pyproject.toml` as part of another change.

## Layout

| Path | Contents |
|---|---|
| `horilla/` | Project settings, root URLs, middleware, decorators, base model |
| `base/` | Companies, departments, job positions, shared settings |
| `employee/`, `attendance/`, `leave/`, `payroll/`, `recruitment/`, `onboarding/`, `offboarding/`, `pms/`, `asset/`, `helpdesk/`, `project/` | Feature apps |
| `horilla_views/`, `horilla_widgets/` | Reusable class-based views and widgets |
| `horilla_theme/` | The active UI theme |
| `horilla_api/` | REST API |
| `load_data/` | Demo data loaded by the application; do not delete |
| `static/build/` | Built and vendored assets; do not read or edit |

Installed apps are listed in `horilla/settings/base.py`.

## Conventions

- **Models** extend `HorillaModel`. A model with a `company_id` field must use
  `objects = HorillaCompanyManager()`, or be listed with a reason in `base/checks.py`.
- **Multi-company:** querysets are scoped to the selected company. `objects.entire()`
  bypasses that, so use it only when cross-company access is intended.
- **Permissions** can differ per company. Use `user.has_perm()` and the decorators in
  `horilla/decorators.py` (`login_required`, `permission_required`,
  `manager_can_enter`, `hx_request_required`).
- **Views** usually build on `horilla_views` and live in each app's `views.py` or `cbv/`.
- **Templates:** a file in `horilla_theme/templates/` overrides the app template with the
  same path. Check there before editing an app template.
- **Translations:** wrap user-facing text in `gettext` or `{% trans %}`.
- **Migrations:** commit them together with the model change.

## Commits and pull requests

- Message format: `[FIX] APP: what changed and why`. Tags include `[ADD]`, `[FIX]`,
  `[IMP]`, `[UPDT]` and `[REMOVE]`.
- Pull requests to `horilla/horilla-hr` target `dev/v2.0`.
- Never commit secrets, `.env` files, database dumps or SQLite files.
- Report security issues privately, as described in [SECURITY.md](SECURITY.md).
