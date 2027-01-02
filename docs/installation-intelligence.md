# Installation intelligence (Horilla client)

Horilla sends three small, separate reports to `telemetry.horilla.com`. None of them
contains who your employees are, or any payroll, leave, attendance or other HR record.

| | Anonymous usage statistics | Trend report | Version and security notices |
|---|---|---|---|
| Default | **On**, after a superuser accepts the terms screen. Off to start with if the time zone looks European | **On** in the same way (replaces the anonymous report while on) | **On** |
| Sent | Once a week | Once a week (replaces the anonymous report) | Once a week |
| Identifier | **None** | A random installation ID | None |
| Employees | A size range, such as `51-200` | The exact number of active employees | Not sent |
| Switch off | Settings → Privacy & Product Insights, or `HORILLA_TELEMETRY=0` | Same page, or `HORILLA_TELEMETRY=0` | Same page, or `HORILLA_VERSION_CHECK=0` |

## Who receives it, where it is kept, and for how long

- **Controller:** Horilla, contact support@horilla.com.
- **Where:** `telemetry.horilla.com`, a server run by Horilla on Amazon Web Services in
  Mumbai, India. Horilla staff in India have access to it. No analytics vendor or
  other third party receives the data.
- **How long:** an installation's trend record (the one with the random ID) is kept for
  three years after its last report. It is then reduced to one anonymous row (the month it
  went quiet, its technical shape, how long it ran) and the ID is deleted. Counts without an
  ID (version checks, anonymous reports, daily totals) are kept without a time limit.
  **Delete history** on the settings page removes a trend record at once and nothing
  is kept of it; it cannot take that installation back out of totals that were already counted
  (for example a daily count of installations), which hold no ID. Anonymous reports carry no ID, so they cannot be looked up or deleted
  individually. *Counsel to confirm the three-year period and the indefinite anonymous counts.*
- **IP addresses and country:** a report reaches the server over an ordinary HTTPS
  connection, so the server sees the sending IP address. The address is **not stored or
  logged**. It is used in memory for rate limiting (for up to one hour) and, when a
  country database is configured, to work out the **country** (a two-letter code such as
  `IN`), which is kept with the report. The country is the only location detail kept.
- **Why:** to know which versions, databases, deployment types, sizes and countries
  Horilla runs in, to plan support and upgrades, and to show security notices. The basis
  for the anonymous report and the version notice is Horilla's legitimate interest, with
  the notice below given before anything is sent and a switch to turn each off. The trend
  report, which carries an ID, is sent only if an administrator turns it on.

## The terms screen

Until a superuser accepts it, every superuser sees a dialog titled "Terms And Privacy
Notice" on every page. It lists what is and is not shared, and has two switches:

- **Share Anonymous Usage Statistics**: on to start with (off if the time zone suggests
  Europe, where rules on reading information from a user's system are strictest and a
  pre-ticked box is not valid consent).
- **Let Horilla Follow This Installation Over Time**: set the same way. While on, it adds an
  installation ID and the exact employee count, and replaces the anonymous report.

It has one button, "Accept And Continue". There is no "later", and Escape does not
close it. Other users never see it. Nothing is sent before it is accepted.

Who accepted, when, which version of the text, and the switches chosen are stored in the
database and shown on the settings page. When the text changes in a way that matters, the
screen version changes and every superuser is asked to accept again.

## What is sent

Anonymous usage statistics, once a week, only these JSON keys:

schema_version, horilla_version, python_version, django_version, database_engine,
deployment, os, architecture, enabled_modules, edition, employee_band, terms_version

`employee_band` is one of `0`, `1-10`, `11-50`, `51-200`, `201-1000`, `1001+`, worked out
from a `COUNT(*)` of active employees, so no name, id or field of any employee is loaded.
The country is added by the server from the connection; it is never taken from the report.

The trend report (while switched on) sends the same facts plus `installation_id`,
`employee_count` (the exact number) instead of `employee_band`, and `terms_accepted_on`
(the day the terms were accepted, with no time of day).

The settings page shows the exact report before it is sent ("Send Test Report" sends one
immediately so you can check it in your own logs).

## Record of acceptance

Horilla can show that the terms were accepted before any report was sent, without learning
who accepted:

- **On your installation:** the username that accepted, when, which version, and the switches
  chosen. This never leaves your installation.
- **On Horilla's server:** every report carries `terms_version`, the version of the text it
  was sent under, and nothing is sent before the terms are accepted. A trend report also
  carries `terms_accepted_on`, so the record of that installation shows the day it accepted.
  The username is never sent.
- **The text itself:** the exact wording of every version is kept in `docs/terms/` (one file
  per version, never edited afterwards), so what was agreed can be reproduced.

## What is never sent

Who the employees are, and any payroll, leave, attendance or document data;
company name, email, hostname, IP address, database name/host/password, `SECRET_KEY`, or
any other HR record. The only figure taken from HR data is the number of active
employees, as a range (or exact, if the trend report is on).

## Version notices (on by default)

Once a week Horilla GETs `/v1/advisories?horilla_version=…&python_version=…` from
`telemetry.horilla.com`, **without** an installation ID. Like the usage reports, it starts
only after the terms screen has been accepted. (If an operator sets `HORILLA_TELEMETRY=0`,
which removes that screen, the check runs on its own switch, `HORILLA_VERSION_CHECK`.) The server keeps only a
count of requests per day and version. Horilla reads at most 16 KB, within 8 seconds, and shows a notice only if its version looks
like a version number and its link is https on `horilla.com`, `docs.horilla.com` or
`github.com/horilla/`. A notice cannot switch anything off or run anything on your server.

## Disable / air-gap

- Settings → Privacy & Product Insights: all three switches
- `HORILLA_TELEMETRY=0` forbids both usage reports even if the switches are on, and hides the terms screen
- `HORILLA_VERSION_CHECK=0` forbids version notices
- `DEBUG=True` does not stop the reports (most self-hosted installs keep it); developers who do not want them set `HORILLA_TELEMETRY=0` and `HORILLA_VERSION_CHECK=0`
- One in-process scheduler per machine (file lock). Set `HORILLA_TELEMETRY_SCHEDULER=0` and cron `manage.py telemetry send` / `telemetry advisories` instead if you prefer.
- If `telemetry.horilla.com` is unreachable, HR keeps working (fail-open)

## Registration (the last setup step)

A new installation created through the setup wizard asks its administrator to register
(name, work email, company) as the fifth and last step. Two settings control it:

| Setting (environment) | Default | Effect |
| --- | --- | --- |
| `HORILLA_REGISTRATION` | `True` | `False` or `0` switches the whole feature off: the wizard has four steps, nothing is required, there is no reminder and no Support page. The registration page, opened by its address, only says that registration is not active; it has no form and saves nothing. |
| `HORILLA_REGISTRATION_ALLOW_DELETE` | `False` | `True` shows administrators a "Delete my registration" button. Off, the button is hidden and the request is refused; ask the Horilla team through Support (profile menu) to delete the registration. |

Registration never applies in test runs, CI, or any edition other than community. `DEBUG=True` does not switch it off, because most self-hosted installations keep the `DEBUG=True` of the example settings; a developer who does not want the step sets `HORILLA_REGISTRATION=False`.

### What registration stores, where, for how long

- **Controller:** Horilla (Cybrosys Technologies Pvt. Ltd.), privacy contact support@horilla.com. The full policy is at https://www.horilla.com/privacy-policy/.
- **Sent:** the administrator's name, work email, optional phone, company name, country, size range, intended use, the Horilla version and edition, and a random installation ID. Never: employee, payroll or leave data, passwords, keys or settings, and the IP address is not stored.
- **Where:** `telemetry.horilla.com` (AWS Mumbai), then Horilla's own CRM and helpdesk for follow-up. No advertising or analytics vendor receives it.
- **How long:** a registration is kept until the person asks for deletion, whether or not the email address was confirmed. `telemetry.horilla.com` deletes its own copy of an unconfirmed registration after 30 days; the record in Horilla's CRM stays. Messages sent through Support and chat are kept for up to a year.
- **Deletion:** the team deletes on request (support@horilla.com or Support in the profile menu); the self-service button is off unless the operator sets `HORILLA_REGISTRATION_ALLOW_DELETE=1`.

## Process model

The scheduler runs in one process per machine, chosen by a file lock in the temp directory
(one lock per installation and per user, created with owner-only permission). Each weekly job
starts at a random time within two hours of its slot.

- **`gunicorn --preload`** is handled: the master defers instead of starting a
  scheduler thread that would never fire, and the first worker to serve a
  request starts it. (Horilla's own `docker/gunicorn.conf.py` sets
  `preload_app = False`, so this only matters for custom invocations.)
- **Containers and Kubernetes pods** do not share a temp directory, so the lock
  cannot coordinate across them: an N-pod deployment sends N heartbeats a week.
  Trend-report install counts stay correct regardless — every pod reports the same
  database-held `installation_id` and ingest upserts on it — only the ping rate
  is multiplied. Anonymous reports have no ID to merge on, so each pod's report is counted:
  the dashboard counts reports, not installations. Set `HORILLA_TELEMETRY_SCHEDULER=0` on all but one replica, or
  on all of them plus a single CronJob, if that matters to you.
- **Platforms without file locking** start no scheduler at all rather than one
  per worker; use the cron route there.

## Firewall

Allow outbound HTTPS to `telemetry.horilla.com` for version notices (on by
default) and usage reports. Blocking it is safe: every call fails silently.
The Community client does not let you set a custom telemetry URL.

## Backup / restore

The installation ID lives in the database. Restoring a production dump to
staging copies the ID — use **Regenerate ID** on the staging copy.

**Regenerate ID erases the previous record** on the telemetry service before
minting the new ID, so the copy does not leave an orphaned record behind. If
the service is unreachable at that moment you get a warning telling you the
old record survived; mail support@horilla.com to have it removed.

**Delete history** erases everything reported for this installation and then
discards the local ID, so a later heartbeat cannot recreate it. Both usage
reports are switched off at the same time, so sharing does not carry on anonymously. If the service cannot be reached,
nothing is deleted and your ID is left intact so you can retry — the page
always tells you which of the two happened.

Production endpoint: `https://telemetry.horilla.com` (hardcoded).
