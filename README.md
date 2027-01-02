<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/logo-dark.png">
  <img src="docs/images/readme/logo.png" alt="Horilla" width="300">
</picture>

### Free, open-source HR software for the whole employee lifecycle

Hiring, onboarding, attendance, leave, payroll, performance and more, in one self-hosted system.

[![License: LGPL v2.1](https://img.shields.io/badge/license-LGPL--2.1-blue.svg?style=flat-square)](LICENSE) [![Release](https://img.shields.io/github/v/release/horilla/horilla-hr?style=flat-square&color=E54F38)](https://github.com/horilla/horilla-hr/releases) [![Python](https://img.shields.io/badge/python-3.12%20%7C%203.13%20%7C%203.14-blue.svg?style=flat-square)](https://www.python.org/downloads/) [![Django](https://img.shields.io/badge/django-5.2-0C4B33.svg?style=flat-square)](https://www.djangoproject.com/) [![Docker pulls](https://img.shields.io/docker/pulls/horilla/horilla-hr?style=flat-square)](https://hub.docker.com/r/horilla/horilla-hr) [![Stars](https://img.shields.io/github/stars/horilla/horilla-hr?style=flat-square)](https://github.com/horilla/horilla-hr)

[**Live demo**](https://hr.demo.horilla.com) · [**Documentation**](https://docs.horilla.com) · [**Quick start**](#quick-start) · [**Community**](https://github.com/horilla/horilla-hr/discussions)

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/readme/performance-dark.webp">
  <img src="docs/images/readme/performance.webp" alt="The Horilla performance dashboard: objectives, key results and top performers" width="900">
</picture>

</div>

## Why Horilla

- **Free and open source.** Licensed under LGPL-2.1: read it, run it, change it.
- **The whole employee lifecycle in one place.** From the first job posting to the exit interview, without stitching tools together.
- **Self-hosted.** Run it with Docker or from source, on your own servers, so your people data stays with you.
- **Open to integration.** A token-based REST API (the one the Horilla mobile app uses), email and in-app automations, LDAP sign-in, Google Meet and WhatsApp.

## See it in action

<table>
  <tr>
    <td width="50%"><img src="docs/images/readme/employees.webp" alt="Employee list with department, shift and reporting manager"><br><sub><b>Employees</b> — one record per person, with work details and reporting lines</sub></td>
    <td width="50%"><img src="docs/images/readme/attendance.webp" alt="Attendance list with check-in, check-out and hours at work"><br><sub><b>Attendance</b> — daily check-ins, validation and overtime</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/readme/leave.webp" alt="Leave requests with type, dates and approval actions"><br><sub><b>Leave</b> — requests, approvals and balances</sub></td>
    <td width="50%"><img src="docs/images/readme/payroll.webp" alt="Payslips with gross pay, deductions and net pay"><br><sub><b>Payroll</b> — payslips with gross, deductions and net pay</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/readme/recruitment.webp" alt="Recruitment pipeline board with candidates in each stage"><br><sub><b>Recruitment</b> — a pipeline board from application to offer</sub></td>
    <td width="50%"><img src="docs/images/readme/reports.webp" alt="Standard reports grouped by category"><br><sub><b>Reports</b> — ready-made reports you can export or schedule by email</sub></td>
  </tr>
</table>

<details>
<summary>More screenshots</summary>
<br>
<table>
  <tr>
    <td width="50%"><img src="docs/images/readme/projects.webp" alt="Project list with status, managers and dates"><br><sub><b>Projects</b> — projects, tasks and timesheets</sub></td>
    <td width="50%"><img src="docs/images/readme/assets.webp" alt="Assets grouped by category with status and batch"><br><sub><b>Assets</b> — company equipment, status and batches</sub></td>
  </tr>
</table>
</details>

> The screenshots show a fictional sample company. No real employee data is pictured.

## What is inside

| Area | What it covers |
|---|---|
| **Employee management** | Centralised workforce data, with LDAP integration |
| **Recruitment** | The hiring process from job posting to onboarding |
| **Onboarding and offboarding** | Structured workflows for joining and leaving |
| **Attendance and time tracking** | Biometric integration and automated check-in and check-out |
| **Leave** | Policy enforcement, approvals and balance tracking |
| **Payroll** | Automated salary processing, tax calculations and compliance |
| **Performance** | Goal setting, reviews and continuous feedback |
| **Assets** | Track and manage company resources |
| **Helpdesk** | Centralised HR support and ticketing |
| **Projects** | Projects, tasks and timesheets |
| **Documents** | Employee document requests and approvals |
| **Dashboards and reports** | Role-based dashboards, and reports you can export or schedule by email |
| **Master data import** | Bring in employees, leave balances, assets and salary structures from spreadsheets |
| **Platform** | REST API, automations (email and in-app notifications when records change), LDAP, Google Meet and WhatsApp |

Geofencing, Face Detection and Outlook (Microsoft 365) mail ship in the repository as **optional add-on apps** and are not enabled by default.

## Quick start

### Try it with Docker Compose

```bash
git clone https://github.com/horilla/horilla-hr.git
cd horilla-hr
docker compose up -d
```

Then open <http://localhost:8000>. The first boot applies every migration before the web server starts, which takes a few minutes on an empty database.

On a new database the sign-in page shows an **Initialize Database** button. It asks for `DB_INIT_PASSWORD` (in this development Compose file it is `dev-init-password-change-in-production`), then lets you create the first administrator. The development stack and this password work on this computer only. Full Docker guide, including production deployment: [docker/README.md](docker/README.md).

### Run it in production with the official image

Published for `linux/amd64` and `linux/arm64` as [`horilla/horilla-hr`](https://hub.docker.com/r/horilla/horilla-hr):

```bash
docker pull horilla/horilla-hr:2.5.0
```

Pin an exact version in production rather than `latest`, so a deploy cannot pick up a new release unattended; see [all tags](https://hub.docker.com/r/horilla/horilla-hr/tags) for the current one. The [repository overview](https://hub.docker.com/r/horilla/horilla-hr) documents every environment variable, the volumes to back up, and a working Compose file.

<details>
<summary><b>Install from source</b></summary>

Requires **Python 3.12, 3.13 or 3.14**, and pip 21.3 or newer. Python 3.15 is not usable yet: `spacy` declares `Requires-Python <3.15` and is imported at module scope, so the app cannot start on it.

```bash
# Clone and set up (defaults to the stable 2.0 branch)
git clone https://github.com/horilla/horilla-hr.git
cd horilla-hr

# Create a virtual environment
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Upgrade pip FIRST. A venv inherits the system pip, and an older one does not
# recognise current manylinux wheel tags -- it then tries to compile packages
# like cryptography and PyMuPDF from source, which needs a C toolchain most
# machines do not have. The Docker build already does this; do the same here.
python -m pip install --upgrade pip

# Install dependencies
pip install -r requirements.txt

# Set up the environment
cp .env.dist .env
# Edit .env with your configuration. As shipped it starts for local use only:
# DEBUG=True with localhost names. Without a .env file DEBUG is off and Horilla
# does not start until SECRET_KEY, ALLOWED_HOSTS and DB_INIT_PASSWORD are set.

# Initialise the database
python manage.py migrate
python manage.py compilemessages
python manage.py collectstatic

# Run the development server
python manage.py runserver

# In a second terminal: run the background scheduler
python manage.py run_scheduler
```

On a new database the sign-in page shows an **Initialize Database** button. It asks for the `DB_INIT_PASSWORD` from your `.env`, then lets you create the first administrator.

> **Run the scheduler.** Scheduled jobs (for example automatic payslips, leave resets, work records, shift rotation, contract expiry, document and asset reminders, clearing expired sessions, trimming old job-run history) only run while `run_scheduler` is running. The Docker Compose file starts it for you as the `scheduler` service.

</details>

### Installation and deployment guides

- 📖 [Complete installation guide](https://docs.horilla.com/technical/v2.0/): platform-specific setup, database and environment configuration, troubleshooting
- 🚀 [Deployment guide](https://docs.horilla.com/technical/v2.0/doc/deployment/nginx-gunicorn): production deployment with Nginx and Gunicorn

You can also deploy it on your own server with Appdonia:

[![Deploy on Appdonia](https://appdonia.com/images/badges/deploy-on-appdonia.svg)](https://appdonia.com/self-host/horilla-hrms)

## Which branch do I want?

- **`2.0`** (default): the latest stable v2 snapshot. This is what a plain `git clone` gives you. Use it to run or deploy Horilla.
- **`dev/v2.0`**: the active integration branch. If you want to contribute code, branch from and open PRs against this, not `2.0`.
- **`1.0` / `master`**: v1, now deprioritised (fixes considered case by case, no guaranteed schedule). Not deleted, but no longer where active development happens.

See [Discussion #1127](https://github.com/horilla/horilla-hr/discussions/1127) for the full background on this transition.

## Upgrading

1. Read [CHANGELOG.md](CHANGELOG.md) and the [GitHub releases](https://github.com/horilla/horilla-hr/releases) for the versions you are skipping.
2. Back up the database and the media volume.
3. **Docker image:** change the pinned tag in your Compose file, then `docker compose pull && docker compose up -d`. Migrations are applied automatically when the container starts. With the nginx container from this repository, run `docker compose restart nginx` afterwards: it keeps the old address of the web container and can answer 502.
4. **Docker Compose from this repository** (it builds the image locally): `git pull`, then `docker compose up -d --build`.
5. **From source:** `git pull`, `pip install -r requirements.txt`, `python manage.py migrate`, `python manage.py compilemessages`, `python manage.py collectstatic`, then restart the web server and the scheduler.

## Contributing

Contributions are welcome. Please read the [Contributing Guide](CONTRIBUTING.md) first.

```bash
# Fork and clone your fork
git clone -b dev/v2.0 https://github.com/YOUR_USERNAME/horilla-hr.git
cd horilla-hr

# Add the upstream remote
git remote add upstream https://github.com/horilla/horilla-hr.git

# Create a feature branch
git checkout -b feature/your-feature-name

# Install dependencies
pip install -r requirements.txt

# Enable the formatting and lint hooks (Black, isort, ruff)
pip install pre-commit
pre-commit install

# Run the tests for the app you changed
python manage.py test employee
```

> **Note:** `2.0` is the repository default, so GitHub pre-selects it as your PR base. Before submitting, change the base branch to `dev/v2.0`. That is where active development and reviews happen, not `2.0`.

**Code standards**

- Follow [PEP 8](https://pep8.org/) for Python code
- Format with [Black](https://black.readthedocs.io/) and sort imports with isort (`--profile black`); the pre-commit hooks above also run [ruff](https://docs.astral.sh/ruff/)
- Write tests for new features, and run the tests of the apps you changed (`make test-smoke` runs the full CI smoke set)
- New user-visible strings go through Django's translation functions
- Update documentation for user-facing changes

## Usage statistics and privacy

Horilla never sends employee, payroll or other HR records. It does send two small reports to `telemetry.horilla.com`, and an administrator sees exactly what they contain before anything leaves the server:

- **Anonymous usage statistics (on by default):** at the first administrator login a "Terms And Privacy Notice" screen is shown. Once it is accepted, a weekly report of versions, database and deployment type, official module names and a size range for active employees (such as `51-200`) is sent, with **no installation ID**. The country is worked out from the connection and the IP address is not kept.
- **Trend report (on by default):** a second switch on the same screen adds a random installation ID and the exact employee count, so the team can follow setups across versions. While it is on it replaces the anonymous report.

On installations whose time zone looks European, both switches start off and an administrator turns them on.
- **Version and security notices (on by default):** a weekly check that sends only version numbers and shows a notice when an update is out.

Change any of them under Settings → Privacy & Product Insights, or forbid them in the environment with `HORILLA_TELEMETRY=0` and `HORILLA_VERSION_CHECK=0`. Details, including where the data is kept and for how long: [docs/installation-intelligence.md](docs/installation-intelligence.md).

## Security

- **Authentication and authorisation:** permission-based access control
- **Two-factor login:** optional one-time code sent by email
- **Brute-force protection:** account lockout after repeated failed logins, and rate limiting on the API
- **Audit trails:** change history on records across the modules
- **Input validation:** XSS checks on saved text

Please report security vulnerabilities through [GitHub Private Vulnerability Reporting](https://github.com/horilla/horilla-hr/security/advisories/new), not by email, and do not open public issues for them. See [SECURITY.md](SECURITY.md) for details.

Good practice for your own deployment: always use HTTPS in production, keep dependencies up to date, use strong passwords and enable the optional two-factor login, and monitor the logs for suspicious activity.

## Support

- 📖 **Documentation:** [docs.horilla.com](https://docs.horilla.com)
- 💬 **Questions and ideas:** [GitHub Discussions](https://github.com/horilla/horilla-hr/discussions), including the [ideas category](https://github.com/horilla/horilla-hr/discussions/categories/ideas)
- 🐛 **Bugs and feature requests:** [GitHub Issues](https://github.com/horilla/horilla-hr/issues)
- 🏢 **Enterprise support, custom development and consulting:** [support@horilla.com](mailto:support@horilla.com) or [www.horilla.com](https://www.horilla.com)

## License

Horilla HR is licensed under the [LGPL-2.1 License](LICENSE).

<div align="center">

**Made with ❤️ by the Horilla team**

[⭐ Star us on GitHub](https://github.com/horilla/horilla-hr) · [🐛 Report a bug](https://github.com/horilla/horilla-hr/issues) · [💡 Request a feature](https://github.com/horilla/horilla-hr/issues)

</div>
