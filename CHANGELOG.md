# Changelog

All notable changes to Horilla HR are recorded here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

This file starts at **2.1.1**, the first release maintained in this format. Releases
before it are documented on the
[releases page](https://github.com/horilla/horilla-hr/releases) and are not reproduced
here — they predate this convention and back-filling them would misrepresent how they
were recorded at the time.

Each released version corresponds to a git tag of the same name (bare semver, no `v`
prefix) and to the Docker tag `horilla/horilla-hr:<version>`. `horilla/__version__.py`
is the single source of truth; the release workflow refuses to publish an image whose
tag disagrees with it.

## [Unreleased]

<!--
Add entries here as you merge, under the headings below. Drop any heading you
do not use. At release time, rename this section to the new version with its
date and open a fresh Unreleased above it.

### Breaking      — requires action from an existing installation before or on upgrade
### Added         — new features
### Changed       — changes to existing behaviour
### Deprecated    — soon-to-be-removed features
### Removed        — features removed in this release
### Fixed         — bug fixes
### Security      — vulnerabilities fixed; link the advisory and credit the reporter
-->

### Changed

- **The notice on the registration page says how long your details are kept.** They are kept until you ask us
  to delete them, even if the email address is never confirmed. The earlier text said that an unconfirmed
  address was deleted after 30 days. Nobody has to register again.

### Fixed

- **The employee import closes its database connection when it is done.** The first passwords of imported
  employees are set in the background over a connection of its own, which was left open.

## [2.7.1] — 2027-01-02

Small release with four fixes: notifications for face registrations, amounts in the payslip editor, leave
mails, and translated texts that contain quotes.

**Upgrading from 2.7.0:** no migrations and no new settings. Coming from an earlier version, read "Before you
upgrade" and "Breaking" of 2.7.0 below first.

### Fixed

- **Managers and admins are now notified when a face registration waits for approval.** The notice was
  never sent; the request only showed on the Face Registrations page. It goes to the reporting manager and
  to the admins who can decide the request.
- **A line removed from a payslip no longer counts in the lines worked out from it.** Removing an
  allowance or deduction in the payslip editor took the line off the total, but an amount calculated
  from that line (for example, a deduction that is 50% of an allowance) kept using the old figure.
- **The leave mail sender closes its database connection when it is done.** Each leave mail is sent in
  the background over a connection of its own, which was left open.
- **A translation that contains a quote no longer stops a page.** 44 texts in the shift and rotation wizards,
  the roster, face registrations, the registration page and the first sign-up page were put into the page's
  script as they are. None of the translations shipped today was affected; your own translations may be.

## [2.7.0] — 2027-01-02

**This release includes important security improvements. Please upgrade soon.** It tightens who may see,
change and approve what, how an installation starts, and how files, imports and passwords are handled.
Many of these changes are noticeable in daily work, so read "Before you upgrade" and "Breaking" first and
tell your HR team what changes for them. It also works out attendance from single punches, with tools to
correct them, and brings optional GPS positions for check-in and check-out and a number of fixes.

### Before you upgrade

1. **Back up the database and the media files.** The upgrade encrypts stored passwords and keys, so an
   older version cannot read them any more. To go back you need this backup.
2. **Keep your `SECRET_KEY`.** The encryption uses it. With another key, saved passwords have to be
   entered again.
3. **Check your `.env` file.** Production needs its own `SECRET_KEY`, your host names in `ALLOWED_HOSTS`
   (not `*`) and an own `DB_INIT_PASSWORD`. The Docker files create a key and a setup password
   themselves when you leave them empty.
4. **Behind a proxy or load balancer**, set `HORILLA_TRUSTED_PROXIES` to its address.
5. **Own certificates:** a directory server (`ldaps`), a Zimbra mail server or an attendance device with a
   self-signed certificate needs a setting, see "Connections and devices" below.

### After the upgrade

22 migrations run by themselves. Then:

1. With the Docker files of this repository, run `docker compose restart nginx`. Ask people to reload
   Horilla pages that were open. Installations that let the container create the `SECRET_KEY` may sign
   everybody out once.
2. Run `python manage.py list_login_address_conflicts`. It lists accounts without a login address,
   addresses used by several accounts, and accounts with extra rights, so that you can check them.
3. Run `python manage.py check_mail_placeholders`. It lists saved mail texts with a placeholder that is no
   longer filled in.
4. Look at your roles. Reports, imports, exports and approvals now ask for the permission that belongs to
   them, so a role may need one more.
5. Open the archived stages of your offboardings and check for people whose login still works.
6. Look for rejected claims that still have a payout, and delete them. Earlier versions kept the payout.
7. If you relied on the scheduled backup to Google Drive, set up another backup (see "Backups").
8. Check the date of joining of new employees before the first payroll run: days before it are no longer
   paid.
9. If others could read your old database backups or the change log, change the passwords and keys that
   are stored in Horilla.

### Breaking

- **Debug mode is off unless you switch it on.** Set `DEBUG=True` for local development. An installation
  without a `.env` file stops at the start and says what is missing.
- **A production start is refused with unsafe settings:** `*` in `ALLOWED_HOSTS`, an example value as
  `SECRET_KEY`, or a missing or published `DB_INIT_PASSWORD`.
- **Installations that still use the example key from the Docker instructions must set a new
  `SECRET_KEY`.** Everybody is signed out once. Saved passwords and registered faces have to be entered
  again.
- **Password links, invitations and sign-in codes go to the login address only**, the email address on
  the account. The upgrade copies the address used until now.
- **Single sign-on finds a person by the login address only.** Where it differs from the address at your
  identity provider, change it.
- **Nobody approves an own request**, in any area. A superuser can, and the log records it. A company
  whose only HR person is not a superuser needs a second person for that person's own requests.
- **Attendance is worked out from the punches, by shift window.** Activity, worked hours, late come and
  early out are updated after each punch. Attendance recorded before the upgrade stays, and an open
  check-in from before it can still be checked out. Set `PAIR_PUNCHES=True` in the environment to keep the
  earlier way of recording a check-in and check-out.
- **A validated or approved attendance is locked.** Corrections to it go through a request. An attendance
  without a check-out, or with conflicting punches, is not validated until it is corrected. The upgrade
  locks the past days that were validated, or whose overtime was approved, so that a later punch does not
  change them.
- **Fetching punches from a device needs the change permission of biometric devices**, no longer only the
  view permission. Give it to the roles that fetch.
- **Days before the date of joining are no longer counted or paid** in the monthly attendance summary, the
  payroll batch run, the payslip form and the contract periods.
- **An import follows the permissions of each record.** Work information, pay, bank and login columns need
  the add or change permission of that record. The page says which columns are left out. People are
  imported into one selected company.
- **A role counts in the company it was given for**, also with "All my companies" selected.
- **Uploaded files need a rule.** A file that belongs to no record opens for superusers only. Add-on apps
  that store files register a rule with `register_media_rule` (`base/media_access.py`).
- **Actions such as approve, delete, archive and send work from their buttons only**, no longer from a
  typed address or a bookmark.
- **Mail texts fill in a fixed list of placeholders**, also in automations.
- **Old `.xls` files are refused.** Save them as `.xlsx`.
- **wkhtmltopdf and pdfkit are no longer used.** Payslips, letters and mail attachments are made without
  them and now also work in the official Docker image. Letters support simple page styles only: no
  flexbox, no outside style sheets, no pictures from other addresses.
- **People who must verify their face check in with the mobile app only**, in new setups. Saved settings
  keep their value.

### Added

- **Punch Logs.** Every check-in and check-out from the web, the mobile app or a biometric device is
  kept as its own punch, with its source, device and place. Attendance > Logs & Activity lists them.
- **Punch editor.** A day's punches are shown on a timeline, where conflicts and missed punches can
  be corrected with a live preview, undo and a history of manual changes. Whoever may approve fix
  requests can also save the changes there straight away. An attendance without any stored punch says so.
- **Punch fix requests.** Employees can ask for a correction of one day or of many days; managers
  approve or reject them from Requested Attendances. The mobile app has the same through the API. A
  request changes the punches of its own day only, and it waits while an attendance request for that day
  is open.
- **Bulk Resolve** corrects the conflicts and missed punches of many days in one run, with a preview
  and undo.
- **Biometric devices:** Fetch Logs from a chosen date, a device location, an online or offline badge,
  the health of live capture and scheduled fetches, and a redesigned ZKTeco employee list with groups
  and the employee filter.
- **Link Users** connects the users of ZKTeco devices to employees in one table for all devices, with
  suggestions by badge ID, user ID and name and a review before anything is saved. An Excel sheet with
  the badge IDs works too. Nothing is changed on the devices.
- **Require Side Face Check For Punch** in the Face Detection settings, on by default. When it is off,
  one straight photo is enough to punch.
- **API:** the signed-in employee's monthly attendance summary.
- **GPS positions for check-in and check-out**, off by default. Switch it on under Attendance settings.
  When it is on, the server sends the position to the OpenStreetMap service (Nominatim) to look up the
  address: tell your employees. When it is off, no coordinates are kept with a punch. See also "Known
  limits".
- **Login Email** on the Personal Info tab of the employee edit page, for those who may change it. The old
  address is told about a change.
- The commands `list_login_address_conflicts` and `check_mail_placeholders`.
- `HORILLA_BASE_URL` sets the address used in the links of mails.
- Limits for uploads, sheets and periods, each with a setting (`HORILLA_MAX_...` in `.env.dist`).
- An access switch for the organisation chart.
- "Add to recruitment" for people in a talent pool, and a switch that makes a candidate note visible to
  the candidate.
- A content security policy in report-only mode and a permissions policy. Nothing is blocked yet.

### Changed

**Signing in**

- "Forgot password" gives the same answer for every address and has limits.
- A new employee chooses a password before anything else opens. The password rules apply there as well.
- Signing out in the app ends its access at once. A token of an archived employee stops working.
- The first setup closes as soon as an administrator exists. Demo data cannot be loaded in production.
- Without Redis (`REDIS_URL`) each server process counts wrong sign-ins and API calls on its own. Horilla
  writes a warning at the start.

**Several companies**

- Only superusers create and delete companies. "All companies" shows the companies in which a person holds
  the permission.
- A record that other companies use as well (a job role, a leave type, a shift, a template and so on) is
  changed for the own company only, and is deleted only by somebody with the permission in each of them.
- Settings that apply to all companies are changed by people who may write for every company. A superuser
  selects "All companies" first.

**Employees and documents**

- Colleagues no longer open each other's profile page. The setting "Default Employee Detailed View" opens
  it again, without contact data.
- Bank details need the bank permission. Dashboards and document lists show managers their team and
  employees their own data.
- **A document that an employee uploads without a request waits for approval.** Reporting managers can open
  and approve the documents of their team. Stored documents keep their status.
- Shift swaps: the other person's yes counts for that person, shift and days only. After a no the request
  cannot be approved.
- Former employees are left out of the directory, except for people with the view permission and their
  managers.

**Payroll**

- Claims and encashments are approved with the payroll permission only. Reporting managers without it no
  longer approve them.
- Only waiting claims are edited. A claim that is rejected after its approval loses its payout, and the
  days or points go back.
- Leave is encashed in whole or half days.
- A paid payslip is not deleted, edited or generated again. New payslips are drafts.
- A Python tax formula is stopped after 2 seconds or 256 MB. Normal formulas give the same results.

**Leave**

- In an approval chain each approver waits for the earlier ones. A change of person, type or dates starts
  the chain again.
- Employees and managers edit a leave while it waits. An own approved leave is given back through a
  cancellation request.

**Attendance**

- **An active IP restriction now applies to the mobile app too**, and so does switching check-in off. Check
  Attendance settings > IP Restriction for each company.
- An attendance that somebody enters for themselves waits for validation. A waiting or rejected request
  gives no hours.
- Punches of a device more than 10 minutes in the future or older than 366 days are written to the log and
  not saved. Fetch Logs from a chosen date also takes older ones.
- Live capture and scheduled fetches of attendance devices run in processes of their own, started by the
  server, instead of inside the web workers.
- Only device users that were added from Horilla can be deleted from a ZKTeco device.
- A device user that somebody unlinked is not linked again by its badge ID.
- An open check-in from an earlier day no longer blocks a new one.
- A device that does not say in or out (Dahua, eTimeOffice, and Anviz set to alternate) starts each shift
  with a check-in. A forgotten check-out no longer turns the punches of the following days around, and a
  check-out after midnight of a night shift is recognised on Anviz too.
- Own punches are corrected through a fix request that somebody else answers, also by people who may edit
  punches. A superuser can edit them, and the log records it.

**Recruitment, onboarding and offboarding**

- Recruitment managers and stage managers see their own recruitments and candidates. Rating a candidate,
  asking for documents and planning interviews is for people who work on that candidate.
- An onboarding link serves one address and one account.
- Applications are taken for open, published jobs only, with a limit for each network address.
- Offboarding managers see their own offboardings. Entering an archived stage ends the login, leaving it
  gives the login back.

**Performance, projects and helpdesk**

- Reading all anonymous feedback has its own permission. A question template that a review uses is locked.
- Exports and charts of projects cover the projects a person may see.
- The person who opened a ticket can resolve or cancel it. Everything else is for the people who work on it.
- Answers of an anonymous survey are shown in groups of three or more. The upgrade removes names and times
  from old anonymous answers. This cannot be undone.

**Reports, exports and lists**

- Each report asks for the view permission of the data it shows. Built-in roles that only see employees lose
  some standard reports.
- When exports are switched off by default, all exports follow that setting.
- Lists are sorted, grouped and searched by the columns that the page offers.

**Files and imports**

- Largest file 50 MB, picture 10 MB, resume 20 MB and 100 pages, sheet 20 MB. A new SVG picture is refused,
  stored ones stay.
- An import that is not finished is deleted after 24 hours. This needs `python manage.py run_scheduler`.
- With S3 storage the application reads the files and decides who may open them. The bucket must refuse
  public access.

**Connections and devices**

- Saved passwords and keys are encrypted or hidden and are not shown again. An empty field keeps the saved
  one. A new server address asks for the password again.
- Certificates of `ldaps` directory servers and of Zimbra mail servers are checked. For an own certificate
  set `LDAP_CA_CERT_FILE`, or switch the check off with `LDAP_VERIFY_TLS=0` or `ZIMBRA_VERIFY_TLS=0`.
- Attendance devices over `https` with a self-signed certificate are listed in
  `BIOMETRIC_UNVERIFIED_TLS_HOSTS`. A device address on the server itself is listed in
  `BIOMETRIC_ALLOWED_HOSTS`. Office addresses such as 192.168.x.x need nothing.
- WhatsApp: a number serves the employees of its companies. A phone number that several active employees
  share is refused.

**Backups**

- **The scheduled backup to Google Drive is no longer offered.** It had not been able to run for some time.
- The optional app `pg_backup` writes to `<project>_backups`, deletes its own copies after 30 days, always
  keeps the newest three, and encrypts them when `BACKUP_PASSPHRASE` is set. Older `.sql` files are not
  touched: store them safely or delete them.

**API and administration site**

- Exports, imports and bulk actions are limited to 6 in a minute for each person (`THROTTLE_BULK`).
- The API documentation is for signed-in administrators (`HORILLA_API_DOCS_PUBLIC`).
- The state of requests is only read on the administration site, and only a superuser changes roles,
  permissions and account rights there.

**Packages**

- Django 5.2.20 or later and svglib 2.5.0 or later.

### Removed

- The second set of password reset pages under `/accounts/`.

### Fixed

- **Rotating shifts:** a new rotation keeps the days off of each shift, and editing one no longer makes a
  copy with the same name.
- **A new hour account gets the current year.** After New Year it got the old year until the server was
  restarted.
- **Registration page when registration is off.** With `HORILLA_REGISTRATION=False` the page still
  showed its form and stored what was entered, although nothing was ever sent. It now only says that
  registration is not active, and a submitted form is refused.
- **The new-employee form, the payslip form and the dashboard's incomplete work information list
  load faster.** Each ran extra queries for every employee, so they slowed down as the company grew.
- The six-month cost trend of the payroll dashboard shows February.
- Dashboards keep Sunday as the first day of the week where it is set.
- The acceptance rate in recruitment counts accepted offers out of the offers made.
- The list of leave balances is up to date after a change.
- Browsers no longer show old styles and scripts after a Docker upgrade.
- **Notifications in the mobile app** show the day, date and names instead of placeholders.
- **The hours shown on the clock button, the dashboard and the mobile home** belong to the shift that is
  running now, so a day that has not begun no longer shows yesterday's hours.
- **Invalid IDs and values** in asset, onboarding, recruitment, payroll, project and feedback requests
  are answered with a message instead of a server error.
- **Attendance dashboard charts are no longer drawn twice**, and long recruitment names are readable on
  the recruitment dashboard.

### Known limits

- **GPS positions:** the switch for all companies has no effect, so set it for each company. A saved
  position can be changed by people who may edit the attendance, so do not use it as proof. In languages
  with a decimal comma the small map can show the wrong place.
- The nginx of the Docker files refuses files over 50 MB with its own error page.
- The Docker image has no `pg_dump`, which the optional app `pg_backup` needs.

### Security

- This release includes important security improvements from an internal review. No setting in an earlier
  version replaces the upgrade.

`docker pull horilla/horilla-hr:2.7.0`

## [2.6.4] — 2026-12-22

Small release: Settings no longer offers "Register This Installation" and "Contact support" where
registration is switched off, and two face detection screens are tidied.

**Upgrading from 2.6.3:** no migrations and no new settings.

### Fixed

- **Registration and support entries are hidden where registration does not apply.** With
  `HORILLA_REGISTRATION=False`, on Horilla Cloud and on other hosted editions, an administrator no
  longer sees Settings > Privacy > Register This Installation or Settings > Support > Contact
  support, and neither appears in the settings search. Before, they opened a page that only said
  registration was not active. Where registration is on, nothing changes. The settings search now
  also leaves out any page the person cannot see in the menu.
- **Remove Face stays available while a request waits**, and Recent Decisions lists every
  registration.
- **The Face Detection, Face Registrations and Grace Time pages have proper names in the
  breadcrumb**, and any raw URL word is shown as Title Case words.

## [2.6.3] — 2026-12-21

Small release: the optional "Contact me about support, Horilla Cloud and services" checkbox of the
registration step is removed, and face detection gets bulk approval, a safer start-up and a settings
page that saves as you change it.

**Upgrading from 2.6.2:** one migration (`facedetection.0004`, a help text only; it changes no data).
Installs that registered under the earlier notice stay registered; nobody is asked to register again.

### Added

- **Bulk approve and reject for face registrations.** The Face Registrations page has an Actions
  menu to approve or reject every selected waiting registration and scan at once. Each one is still
  checked against what the person doing it may handle. "Decline" is now called "reject" everywhere
  on that page and in the messages.
- **A requirements list on the Face Detection settings page** that says what face matching still
  needs on the server (OpenCV, NumPy, Cryptography, the two model files) and how to fix each.

### Changed

- **Face models are downloaded when the Docker container starts**, if they are missing (the image
  already carries them; this covers a development stack that mounts the source over `/app`). The
  download uses the same pinned upstream commit and SHA-256 checks as the image, and the
  `download_face_models` command now checks those checksums too.
- **The Face Detection settings save each switch as you change it**, without reloading the page.
- **The face engine starts with the server** when face detection is switched on, so the first face
  check does not wait for the models to load. A missing OpenCV or missing model files are reported
  clearly instead of failing quietly.
- **The registration form no longer has the optional contact checkbox**, and the app no longer sends
  that value. The notice now says that Horilla may also email the administrator about support and
  services, and that writing to support@horilla.com stops it. Registrations made with 2.6.0 to 2.6.2
  keep the answer they gave. The unused `contact_ok` column stays in the database so an image that
  is rolled back still finds it.

## [2.6.2] — 2026-12-21

Small release: a Documentation link for every user, a chat button for administrators and a clearer name for the support page.

**Upgrading from 2.6.1:** no migrations, nothing to do.

### Added

- **A chat button for administrators.** A round button at the bottom right of every page opens the
  "Chat with Horilla" window, so administrators no longer have to open the profile menu each time.
  The menu entry stays. Only administrators see it, and not when registration is off.
- **Documentation link in the profile menu.** Every user now sees "Documentation" in the dropdown
  under their name (top right). It opens https://docs.horilla.com in a new tab, whatever the user's
  role and whether or not registration is on.

### Changed

- **"Talk to Horilla" is now "Support"** in the profile menu and on its page (and "Contact support"
  in the Settings menu). Nothing else about it changes: messages still become tickets answered by
  email.

### Upgrading

- Pull the new image or code; there is nothing to migrate.

`docker pull horilla/horilla-hr:2.6.2`

## [2.6.1] — 2026-12-21

Patch release for installation registration. It makes registration reach the installations it was
meant for, and fixes the step count shown in the setup wizard.

**Upgrading from 2.6.0:** no migrations. Read *Changed* below if you run a development install.

### Changed

- **Registration is no longer skipped when `DEBUG=True`.** Most self-hosted installations keep the
  `DEBUG=True` of the example settings, so in 2.6.0 they were never asked to register. A new
  installation now ends its setup wizard with the registration step whatever `DEBUG` says, and an
  existing one sees the reminder. It is still skipped in test runs and CI, outside the community
  edition, and when `HORILLA_REGISTRATION=False`. **If you run Horilla for development, set
  `HORILLA_REGISTRATION=False` in your `.env`** so the wizard does not ask and nothing is sent.
- **Anonymous usage and version reports are no longer skipped when `DEBUG=True` either.** They still
  wait for a superuser to accept the terms screen (the version notice is identifier-free and on by
  default) and are still off with `HORILLA_TELEMETRY=0` / `HORILLA_VERSION_CHECK=0`. The
  `HORILLA_TELEMETRY_FORCE` setting is removed because nothing needs it any more.

### Fixed

- **Setup wizard step count.** The footers of the account and company pages said "of 5" even when
  registration did not apply and the progress bar showed four steps. They now say four or five to
  match.

### Upgrading

- Pull the new image or code; there is nothing to migrate.
- Development installs: set `HORILLA_REGISTRATION=False` (see above).

`docker pull horilla/horilla-hr:2.6.1`

## [2.6.0] — 2026-12-20

Registration, security and shifts release. It adds an installation registration step and a way
to contact Horilla from inside the application, a redesigned setup wizard, rotating shifts
that follow a rule, server-side face matching, and mobile roster and ticketing APIs. It also
fixes a large set of security issues: every critical and high finding of an internal review,
about a hundred of medium severity, and reports made privately by outside researchers.

**Upgrading from 2.5.0:** run `python manage.py migrate` (new migrations in `base`,
`facedetection` and `leave`), then read *Breaking* and *Upgrading* below, in particular the
notes on rotating shifts, face detection and installation registration.

### Breaking

- **Installation registration.** A new installation finishes setup with a fifth step,
  *Register this installation*, and has to complete it. Existing installations see a
  reminder and nothing is blocked. Set `HORILLA_REGISTRATION=False` to switch the whole
  feature off. See *Added* for what is sent.
- **Rotating shifts follow a rule.** The daily job that wrote rotation rows ahead of time is
  gone: the roster works a rotation out from its rule. Rows the old job already stored keep
  winning over the rule until their dates pass, so **run
  `python manage.py cutover_rotation_rows` after upgrading** (it only prints what it would do
  until you add `--apply`). A day on which a rotation's shift has no weekly schedule is now a
  week off, the same rule the default shift has followed since 2.5.0; before, such a day
  showed as a working day without times.
- **Face detection needs the matching mobile app.** For a company that has Face Detection
  switched on, the server now checks the face itself. Enrolment takes a straight and a turned
  photo and a challenge, and a punch from the mobile app sends the face check with it, so an
  older mobile app cannot enrol or punch. Face Detection is off by default. The Docker image
  includes the face models; source installs run `python manage.py download_face_models`.
- **Managers act only on their own reports.** Approving, editing, deleting, penalising or
  assigning on another team's records is refused, and nobody can approve their own request.
- **Onboarding links expire** 14 days after they are issued (`ONBOARDING_PORTAL_TOKEN_DAYS`
  changes it), a used link stops working, and links are stored hashed. Links issued more than
  14 days before the upgrade stop working at once; HR can send the person a new one.
- **REST API and mobile app.** Login enforces two-factor authentication and the forced
  password change when they are on, archived employees can no longer sign in through the API,
  and some responses no longer include certain fields.

### Added

- **Install registration and contacting Horilla.** The registration step asks for a name,
  email address, phone number, company name, country, company size, how you use Horilla and
  whether Horilla may contact you about services; with the Horilla version and edition, the
  date and version of the privacy notice you accepted and a random installation ID, that is
  everything it sends. Nothing about your employees or data leaves the installation. The
  address is confirmed by an email, and an unsent registration is kept and retried. Existing
  installations get a reminder. **Talk to Horilla** (Settings > Support) sends a question or
  a problem to the team as a ticket, and **Chat with Horilla** gives administrators a chat
  window; a help assistant that matches words against the documentation (no AI model, nothing
  sent to third parties) answers first and hands over to a person when it is unsure. The
  feature never applies in development mode, in tests or CI, or outside the community
  edition. `HORILLA_REGISTRATION_ALLOW_DELETE=True` gives administrators a *Delete my
  registration* button; by default the team deletes a registration on request. Optional
  `HORILLA_REGISTRATION_URL` and `HORILLA_REGISTRATION_NOTICE_URL` replace the registration
  server and the privacy notice link for private deployments. The policy is at
  https://www.horilla.com/privacy-policy/ ; to have a registration erased write to
  support@horilla.com.
- **Setup wizard.** One layout for all steps with Back buttons, the Horilla logo and
  progress; the company step edits the existing company.
- **Rotating shifts.** A rule sets the week-off pattern, the order and length of the shifts, a
  start position and an applies-from and applies-until period; a wizard sets it up and shows a
  forecast, and a rotation can be counted in working days. Existing rotations keep their
  shifts day for day.
- **Face matching on the server.** Registration can require a manager's authorization (the
  scan waits for a manager to verify it), there is a settings page, and a punch treatment can
  set a face mode for the employees it covers.
- **Mobile APIs.** A roster endpoint returns the published shifts for the calendar, and a
  ticketing API raises, reads and comments on helpdesk tickets with notifications and
  attachment upload.
- **Roster and shifts.** A three-step shift and schedule form, work information shifts on the
  roster, shifts shown with schedule pills, cross-day shifts handled automatically, and
  attendance requests that follow the roster.

### Changed

- **Leave types.** The carry-forward types are called *Carry Forward (No Expiry)* and *Carry
  Forward with Expiry*, a blank maximum carries forward without a limit, and a new leave type
  starts as unpaid.
- **Payroll.** A contract with no filing status is allowed and leaves Income Tax off its
  payslip.
- **Accounts.** Only a superuser can change a superuser, staff or more privileged account
  (password reset, archive, delete, block); changing your own still works. Resetting a
  password is a button (a POST request), and replacing an employee needs the delete
  permission.
- **Employee data.** A read-only permission no longer lets someone edit employee data, managers
  cannot change a report's login email, bank detail changes need the bank detail permission
  for an employee in your scope, work information edited from the dashboard needs the change
  permission, salary filters need the matching permission and anonymous feedback history is
  hidden from the person it is about.
- **Lists and exports.** Group-by, sort and export accept only fields the list declares, an
  export contains only rows the user can see, and a cell that starts with `=`, `+`, `-`, `@`,
  a tab or a line break gets a leading apostrophe so spreadsheets do not run it.
- **Mail templates** can no longer reach credential, bank or payroll fields through
  placeholders; such placeholders are removed when a template is saved or previewed. **The
  mail log keeps 180 days** (`EMAIL_LOG_RETENTION_DAYS`, 0 keeps everything) and a daily job
  deletes older rows.
- **Saved secrets** (mail server, LDAP bind, Google Meet and similar) are masked in settings
  forms; leaving the field unchanged keeps the saved value.
- **Some state-changing links** are now buttons (POST requests). An old bookmark to such a
  URL returns "method not allowed".

### Fixed

- **Google Meet.** Creating a meeting link for an interview or a PMS meeting no longer fails
  on PostgreSQL.
- **Docker.** The face models are in the image.
- **Leave.** The Assign Leave form is validated before leave types are assigned and takes
  decimal days, the ledger's current balance tile keeps its decimals, and a multiple-approval
  chain is read in sequence order.
- **Setup.** The Job Position step of the wizard no longer fails validation every time.
- **Errors instead of 500 pages.** A malformed or non-numeric id or date in a form, export or
  picker (bulk contract status, generate payslip, asset export, group permissions, meeting
  and action forms, document requests, the employee picker, mail sending) gives a clear error.
- **Other.** Exports work when the company logo has no local path, the Reporting Manager step
  shows when an approval rule is edited, and demo data skips a holiday that falls on an
  existing company holiday.

### Security

This release fixes a large number of vulnerabilities found in an internal review and reported
by outside researchers: every finding rated critical or high and about a hundred rated medium,
in record-level authorization, exports, mail templates and input handling. The behaviour
changes they bring are listed under *Breaking* and *Changed*. With thanks to **@stilwel**,
**@TianMaXingK**, **@GPLaider** and **@abyilmaz-BatuhanYILMAZ** for the reports below, made
privately.

- **Payroll endpoints without a permission check** —
  [GHSA-9v3c-cfj2-pwr7](https://github.com/horilla/horilla-hr/security/advisories/GHSA-9v3c-cfj2-pwr7)
  (High). Creating a loan, changing a payslip status and the asset fine form now need the
  matching permission.
- **Google Meet** —
  [GHSA-fxp4-2wj5-jc89](https://github.com/horilla/horilla-hr/security/advisories/GHSA-fxp4-2wj5-jc89) (High),
  [GHSA-mr37-4xgm-xj8r](https://github.com/horilla/horilla-hr/security/advisories/GHSA-mr37-4xgm-xj8r) and
  [GHSA-543h-qqg3-5539](https://github.com/horilla/horilla-hr/security/advisories/GHSA-543h-qqg3-5539).
  Changing a meeting or credentials needs the change permission, a meeting made from an
  interview or a PMS meeting needs access to that record, and deleting a meeting is a POST
  request only.
- **Helpdesk tickets** —
  [GHSA-323f-cwg4-cq64](https://github.com/horilla/horilla-hr/security/advisories/GHSA-323f-cwg4-cq64) (High) and
  [GHSA-vghx-xp74-x557](https://github.com/horilla/horilla-hr/security/advisories/GHSA-vghx-xp74-x557). Claiming a ticket is limited to the people it
  was raised on, and the attachment list and a single attachment need access to the ticket.
- **Credential fields in exports** —
  [GHSA-phhh-mv2q-4jq5](https://github.com/horilla/horilla-hr/security/advisories/GHSA-phhh-mv2q-4jq5).
  Credential fields (such as a candidate's portal password and the telemetry deletion token)
  can no longer be exported.
- The reports fixed in 2.5.0 and not yet published when it was released are published with
  this release, among them
  [GHSA-5m4j-9xg5-4cv3](https://github.com/horilla/horilla-hr/security/advisories/GHSA-5m4j-9xg5-4cv3)
  (contract wage fields in exports, patched in 2.5.0).

### Upgrading

- Run `python manage.py migrate`.
- Source installs run `pip install -r requirements.txt` again (`opencv-python-headless` is
  new) and, if they use face detection, `python manage.py download_face_models`.
- If you use rotating shifts, run `python manage.py cutover_rotation_rows` and then
  `python manage.py cutover_rotation_rows --apply` (see *Breaking*).
- If you use face detection on the mobile app, update the app (see *Breaking*).
- If you do not want installation registration, set `HORILLA_REGISTRATION=False` before the
  first start after upgrading.

`docker pull horilla/horilla-hr:2.6.0`

## [2.5.0] — 2026-12-08

Attendance, leave and installation release. It adds Surveys, admin-defined Additional Info
fields on the employee profile, a roster that is the source of shift information, Geofencing
extras (more locations, allowed networks and punch treatments), forecasted leave requests, the
Allowance and Deduction report, Google Workspace sign in, and an opt-out usage and version
notice. It also fixes twelve vulnerabilities reported privately, five of them rated critical
or high.

**Upgrading from 2.4.0:** run `python manage.py migrate` (new migrations in `additional_info`,
`asset`, `attendance`, `base`, `employee`, `geofencing`, `horilla_sso`, `leave`, `payroll`,
`report` and `surveys`), then read *Upgrading* below, in particular the notes on the roster,
the usage and version notice, and the optional employee fields.

### Breaking

- **Week offs now follow the roster.** A day counts as a week off when the roster says so,
  when it is a company leave, or when the employee's default shift has no schedule for that
  weekday. An employee whose shift has no schedule on any day is therefore off every day.
  Give each shift a schedule for the days it is worked before you upgrade.
- **A usage and version notice appears at first login.** A superuser has to accept a terms
  and privacy screen before anything is sent. It has one switch for anonymous usage
  statistics and one for an ID-carrying trend report; both start on, except in European time
  zones, where they start off. A weekly, identifier-free version check is on by default.
  `HORILLA_TELEMETRY=0` and `HORILLA_VERSION_CHECK=0` turn them off. See
  `docs/installation-intelligence.md` for exactly what is sent.

### Added

- **Surveys.** Employee surveys with a constructor, token links, autosave, results and a
  dashboard, a library of questionnaires to start a survey from, and a 0-10 scale with the
  NPS score. Thanks to **@yuri-val**.
- **Additional Info.** Admins define extra fields that appear on the employee profile and
  forms. They are offered as columns in the employee export and the master import, and in the
  Advanced filter.
- **Roster.** A new roster model is the source of shift information; the API, the shift
  lookup on the employee and the attendance views read from it.
- **Geofencing, IP restriction and punch treatments.** Extra locations and allowed networks,
  with a treatment per employee and a scope for the default location. New settings pages for
  Geofencing, IP Restriction and Punch Treatments. Web and mobile punches are decided in one
  place, and the mobile app receives every place an employee may punch from.
- **Check-in.** An info tooltip inside the check-in button shows the treatment, network and
  location status. Duplicate check-ins are stopped and a spinner shows while a punch is
  checked.
- **Leave forecast.** Forecasted leave requests are judged by the end date, with a summary
  before approving and a forecast dialog for HR and managers. A forecast endpoint serves the
  mobile leave request form. Unlimited balances read "No Limit".
- **Attendance.** An Attendance Status column and filter on the Attendances lists; Frequent
  Late Arrivals and Frequent Early Departures on the dashboard; the day-wise view loads in a
  handful of queries and pulses a cell after a manual regularisation; monthly summary hours
  read as HH:MM.
- **Payroll.** An Allowance and Deduction report with a filter panel and a page per
  component, in the main menu, and the component's lines highlighted on the payslip opened
  from it.
- **Asset.** A lifecycle view with a table, a timeline and a unit summary.
- **Sign in.** Google Workspace sign in on a shared provider layer next to Microsoft.
- **Settings.** A switch that forces a password change; `WHITE_LABELLING` is read from the
  environment (thanks to **@Kamidu**).
- **Recruitment.** A light/dark switch on the public careers pages and a confirmation before
  shortlisting into a filled vacancy.
- **Interface.** Every file upload field is a dashed drop zone, and the help menu links to the
  user guide.

### Changed

- **Employee fields.** Email is optional, phone and gender are optional, and gender has no
  default. Badge ID is called Badge ID everywhere. Imported employees get a random initial
  password.
- **Export.** The employee export uses the standard styled layout and gives file fields as
  full media URLs.
- **Validation.** Saving a record runs only the field validators.
- **Settings pages** use separate add and change permissions, and the Always Applied tab is
  called System Defaults.
- **Interface.** Reports, helpdesk, assets, surveys, audit tracking and the biometric filter
  panel have been restyled, and dark mode is fixed across payslips, contracts, documents,
  dashboards and modals. The employee dashboard loads faster and ApexCharts is served from
  the application.
- **Dependencies.** `reportlab` 4.4.10 and `svglib` 2.3.1 (see *Security*).

### Fixed

- **Leave.** A self-service request for a leave type that needs no approval deducts the
  balance (#1417), and on PostgreSQL it saves instead of returning a 404 page. A carry
  forward leave type saves without a maximum (#1384), and unused carry forward figures are
  hidden (#1385).
- **Attendance.** Attendance % and the Daily Attendance Rate count only people expected in
  (#1418, #1419); the monthly summary leaves out employees without a shift who never attended
  and decides in one place whether a day has happened and how much was worked
  (#1431, #1436, #1437); a worked week off or holiday no longer shows as overtime (#1433).
- **Payroll.** Tax brackets without a maximum income, the employer share of a failing
  deduction, the ESI ceiling in CTC Down, and a crash on leave encashment saved without a
  leave amount; the loan repayment schedule is ordered by due date.
- **Employee.** The mail log matches the whole recipient address, and the login page opens on
  an empty database.
- **Lists.** Saved filters show only on their own page and apply by default (#1424, #1426);
  bulk update and import no longer return a 404 when several workers run; bulk update of
  leave balances skips `save()`.
- **Biometric.** Adding a device no longer fails with a 500 on the default interval.
- **Recruitment.** Closed, unpublished and inactive recruitments are not shown on the public
  details page.
- **Other.** Dynamic fields work under any web server and on PostgreSQL; the English
  translations compile; translations inside JavaScript strings are escaped; Test Mail tests
  the chosen server and reports a silent failure (#1422).

### Security

Twelve reports, all made privately, are fixed in this release. With thanks to **@adamsthws**,
**@TianMaXingK**, **@adityasunny06help-coder** and **@superbot-helper** for reporting them
responsibly.

- **Default password from a phone number.** Employee import and the LDAP commands set a new
  login's password from the employee's phone number —
  [GHSA-9cfj-4w3f-5rwc](https://github.com/horilla/horilla-hr/security/advisories/GHSA-9cfj-4w3f-5rwc)
  and [GHSA-5xj5-4w3f-vxgg](https://github.com/horilla/horilla-hr/security/advisories/GHSA-5xj5-4w3f-vxgg)
  (Critical). An imported employee now gets a random initial password, and the LDAP commands
  no longer set passwords at all.
- **Code injection through reload fields** —
  [GHSA-gjx6-33ff-jhgf](https://github.com/horilla/horilla-hr/security/advisories/GHSA-gjx6-33ff-jhgf)
  (High). A request could name a module to import. It can no longer.
- **Mail log disclosure** —
  [GHSA-j37r-7x2h-fvwq](https://github.com/horilla/horilla-hr/security/advisories/GHSA-j37r-7x2h-fvwq)
  (High). A reporting manager could read anyone's mail log by ID, and recipients were matched
  by substring. Access is checked and the whole address is matched.
- **Employee document access** —
  [GHSA-95q2-x9px-73h8](https://github.com/horilla/horilla-hr/security/advisories/GHSA-95q2-x9px-73h8)
  (High) and
  [GHSA-fcr6-6ghv-99vx](https://github.com/horilla/horilla-hr/security/advisories/GHSA-fcr6-6ghv-99vx).
  Replacing a document or changing its title now needs to be the owner, the owner's reporting
  manager, or hold the change permission.
- **Payroll and salary data** —
  [GHSA-x5g3-2vq7-rh8r](https://github.com/horilla/horilla-hr/security/advisories/GHSA-x5g3-2vq7-rh8r)
  and
  [GHSA-v58v-j92f-qxx5](https://github.com/horilla/horilla-hr/security/advisories/GHSA-v58v-j92f-qxx5).
  The allowance and deduction tab needs the payroll permissions, and the quick export no
  longer discloses salary and loan fields.
- **Missing authorization** —
  [GHSA-fv27-fvrg-xhr4](https://github.com/horilla/horilla-hr/security/advisories/GHSA-fv27-fvrg-xhr4)
  (helpdesk comments),
  [GHSA-2f65-9qcm-7p5g](https://github.com/horilla/horilla-hr/security/advisories/GHSA-2f65-9qcm-7p5g)
  (performance objectives and feedback) and
  [GHSA-q332-7c49-3hgv](https://github.com/horilla/horilla-hr/security/advisories/GHSA-q332-7c49-3hgv)
  (unpublished recruitments). Each now checks the record, not only the role.
- **Resume file type** —
  [GHSA-2r46-p2c8-x9pr](https://github.com/horilla/horilla-hr/security/advisories/GHSA-2r46-p2c8-x9pr).
  Field validators were skipped on save, so the public application form accepted any file as
  a resume.
- **`svglib` denial of service.** CVE-2026-132275: unbounded `<use>` expansion in `svg2rlg()`.
  `svglib` is pinned to 2.3.1 and `reportlab` to 4.4.10.

### Upgrading

- Run `python manage.py migrate`.
- Source installs run `pip install -r requirements.txt` again: `reportlab` and `svglib` change.
- Check that every shift has a schedule for the days it is worked (see *Breaking*).
- The first superuser to sign in sees the usage and version notice. Set `HORILLA_TELEMETRY=0`
  and `HORILLA_VERSION_CHECK=0` to opt out before first login.
- `horilla_firma` (Firma e-signature) is not in the installed apps in this release.

`docker pull horilla/horilla-hr:2.5.0`

## [2.4.0] — 2026-11-10

Payroll and recruitment release. It adds Arrears & Recovery entries, a much faster payslip
run, a reworked payroll batch page and a Vacancy step in the recruitment wizard, and it
fixes four vulnerabilities reported privately by people outside the team. It also carries the recruitment, offboarding, asset and
interface work merged since 2.3.1.

**Upgrading from 2.3.1:** run `python manage.py migrate` (new migrations in `base`,
`payroll` and `recruitment`), then read *Upgrading* below.

### Added

- Payroll: **Arrears & Recovery** entries. An entry belongs to an employee, has a pay
  date and a taxable setting, and turns into a pay line on that month's payslip once it
  is confirmed. The list has an advanced filter builder and Taxable / Pre-Tax and
  Confirmed By filters.
- Payroll: an Excel import for Arrears & Recovery. The file is previewed and checked
  before any entry is saved, and every imported entry starts as a draft.
- Payroll: a Badge ID column on the payslip review list.
- Offboarding: task management components for assigning tasks and updating their status.
- Recruitment: a Vacancy step in the pipeline wizard with one line per job position, a
  headcount on each job position that limits its vacancies, and a count of filled places
  beside the pipeline title with a popover of figures per job position. Positions that
  are over-selected are flagged on the pipeline.
- Asset: an available count on asset categories, and a Service Request tab that regular
  users can see. Admins change a request's status from a dropdown.
- Asset: multi-level grouping on the asset history.

### Changed

- Payroll: payslip generation is faster. It uses per-employee caches, matches salary
  components from a per-slice catalog and runs the work in parallel slices, with a
  progress dialog.
- Payroll: the batch page refreshes in place when a payslip is deleted or a status
  changes. Cancelled runs can be reopened, payments can be undone, and a batch can be
  marked paid from any open status.
- Payroll: review problems show as an alert icon with a popover, the rows are tighter and
  the button labels use Title Case. The payslip page fills the width with the CTC
  breakdown and the tax working, and keeps taxable gross open on CTC payslips.
- Recruitment: the pipeline wizard has new steps and validation.
- Offboarding: when a resignation is cancelled after approval, the employee is removed
  from the offboarding pipeline.
- Leave: the leave type card in My Leave Requests is restyled.
- Asset: disabled approve, reject and delete buttons are no longer shown.
- Asset: deleting an asset gives a clearer response, and the Actions column and detail
  actions were reworked.
- Offboarding: the resignation list filters were fixed, and the reject dialog and the
  actions follow the request status.
- Base: group-by views, the master import section, the export dialog and the pagination
  of grouped lists were polished, and report templates share their script libraries.
- Onboarding: the task assignment button is restyled.
- Notifications: translations were updated.
- Docker: in production the web container's port 8000 is published on `127.0.0.1` only,
  so the only way in from another machine is through nginx and its login rate limit and
  security headers
  ([#1354](https://github.com/horilla/horilla-hr/pull/1354), by **@adamsthws**).
  Anything that scraped or monitored port 8000 from another machine should go through
  nginx, or publish the port again in a compose override file.

### Fixed

- Payroll: when deleting a payslip removes its batch, the page goes to the batch list
  instead of showing an error.
- Interface: the export dialog stays in step with the selected fields and cannot be
  submitted with none selected, and the tick and back buttons in group-by views work.
- Sign-in: a failed sign-in keeps the username and shows the error on the field it
  belongs to.
- Interface: form error messages clear when the field is changed, the page title shows
  00:00:00 instead of NaN:NaN:NaN when there is no worked time, and the delete
  confirmation dialog in the core templates gets the same fix and faster load as in the
  theme.
- Onboarding: the Bulk Mail form on a stage pre-fills the selected candidates.
- Dark mode: the Monthly Attendance Summary calendar modal and its panels, the dashboard
  and the attendance, payroll, performance and theme pages that still showed light
  backgrounds, borders or text now follow the theme
  ([#1368](https://github.com/horilla/horilla-hr/issues/1368), reported by **@ft-mammoo**,
  who also sent [#1370](https://github.com/horilla/horilla-hr/pull/1370)).
- Base: an invalid time format is rejected when saving the time format setting.
- Dashboards: the first day of the week setting (`HORILLA_FIRST_DAY_OF_WEEK`) is now used
  by the dashboards, reports, filters and the roster
  ([#1362](https://github.com/horilla/horilla-hr/issues/1362), reported by **@egwan**).
- Attendance: the department rows on the attendance dashboard link to the right
  department, and a bulk delete, the allowed IP edit and similar requests with a missing
  or invalid id report the problem instead of failing with a server error. Reported in
  [#1369](https://github.com/horilla/horilla-hr/issues/1369).
- Interface: select boxes have a clear button and work with required fields, mail
  automation conditions keep their Boolean values when saved, and tooltips no longer
  stay behind when their element is redrawn.
- Helpdesk: the department selection loads employees and validates correctly.
- Recruitment: the candidate rating buttons return to the right page.
- Project, offboarding and performance: the permission checks no longer fail for a user
  without an employee record, for example a signed-out visitor.
- Tests: `python manage.py test` with no labels runs through, also with `--parallel`
  (`tblib` is added for the parallel run, test tooling only)
  ([#1355](https://github.com/horilla/horilla-hr/pull/1355), by **@adamsthws**).

### Security

Four reports from outside the team, all made privately, are fixed in this release.
With thanks to **@wict0rious**, **@bryteh** and **@Vikram-Singh-Gill** for reporting
them responsibly.

- **Bank and payroll data readable through the generic export** — [GHSA-m5xf-rwqv-5q3x](https://github.com/horilla/horilla-hr/security/advisories/GHSA-m5xf-rwqv-5q3x)
  (High). An employee could export bank account and salary details of colleagues through
  the shared export endpoint. The endpoint now refuses these fields. Reported by
  **@wict0rious**.
- **Attendance validation outside a manager's own reports** — [GHSA-g3xq-vrg4-4mv7](https://github.com/horilla/horilla-hr/security/advisories/GHSA-g3xq-vrg4-4mv7).
  A reporting manager could validate the attendance of employees who do not report to
  them. Validation is now limited to the manager's own reports, and so are the bulk
  validate and the overtime approval routes. Reported by **@bryteh**.
- **Unsafe search field in the shared filter** — [GHSA-x2mh-79q8-pqh6](https://github.com/horilla/horilla-hr/security/advisories/GHSA-x2mh-79q8-pqh6)
  (High). The search field sent by the browser was not checked, so an authenticated user
  could search fields they should not be able to read. The field is now validated.
  Reported by **@Vikram-Singh-Gill**.
- **Uploaded files readable by any signed-in user** — [GHSA-hhhg-2wq9-r83g](https://github.com/horilla/horilla-hr/security/advisories/GHSA-hhhg-2wq9-r83g).
  Any signed-in user could fetch any uploaded file by its path. Each file is now checked
  against the record that owns it. Reported by **@bryteh**.

### Upgrading

- Run `python manage.py migrate` (new migrations in `base`, `payroll` and `recruitment`).
- The only dependency change is `tblib`, which test runs use. Source installs do not need
  to `pip install -r requirements.txt` again.

`docker pull horilla/horilla-hr:2.4.0`

## [2.3.1] — 2026-11-08

Security release. It fixes one privately reported vulnerability (a stored cross-site
scripting flaw in the send-mail dialogs) and carries the recruitment, onboarding,
offboarding, asset and payroll work and the interface polish merged since 2.3.0.

**Upgrading from 2.3.0:** run `python manage.py migrate` (new migrations in
`offboarding`, `payroll` and `recruitment`), then read *Upgrading* below.

### Added

- Offboarding: comments on a resignation, notice period columns, a rejection reason when
  a resignation is rejected, and edit and cancel buttons that follow the request status.
  The Actions column is merged and the detail view is restyled.
- Payroll: an Always Applied tab, with a per-employee tax treatment for the standard pay
  items.
- Recruitment: a stage actions menu on the pipeline card view, drag-and-drop and editing
  of stages in the pipeline wizard, and a default probation period in the recruitment
  general settings.
- Onboarding: an Onboarding tab on the employee profile, and date inputs with validation
  on the onboarding confirmation.
- Asset: item tracking and conditional editing on asset allocation, and a description
  field on assets.
- Base: an interviews panel and an API for pending interviews.
- Dashboards: the same period presets (Today, This Week, Last Week, This Month, Last
  Month, This Year) on every dashboard that has a period picker
  ([#1353](https://github.com/horilla/horilla-hr/pull/1353), by **@adamsthws**).
- Russian (`ru`) translation
  ([#1183](https://github.com/horilla/horilla-hr/pull/1183), by **@Its-My-Work**).

### Changed

- Recruitment: the stage type formerly called "hired" is now "shortlisted" across
  various modules.
- Recruitment: the candidate portal is switched off for closed or archived recruitments.
  The application form and the resume application form for shortlisted candidates are
  now separate, the "Manage Stage Order" action and the Stage section in configuration
  are removed, and the candidate History and Note tabs match the employee ones.
  Candidate lists, documents, the talent pool, question templates and the matching
  resumes display were reworked.
- Base: the export dialog has separate panes for selecting and rearranging columns.
- Payroll: the standard pay items are hidden from the configuration lists, a contract's
  components are grouped by how they apply with a Type column, and loading a country's
  rules moved into the Actions menu of the Filing Status page.
- Onboarding: the pipeline actions and filters, the probation period section and the
  candidate detail view were reworked. The reject section and the Modified By column on
  candidate profile tasks are removed.
- Asset and employee lists, tabs and detail views were restyled.

### Fixed

- Leave: the employee picker works again and the buttons on the leave detail stay on one
  row.
- Payroll: a CTC Down payslip that sits below the CTC now explains why and names the
  cause of any gap.
- Dark mode: text areas keep the same background as the inputs beside them, and date and
  time inputs show a light picker icon
  ([#1359](https://github.com/horilla/horilla-hr/pull/1359), by **@adamsthws**).
- Activity history: rich-text values are shown as plain text and long values wrap.
- Interface: the delete confirmation dialog is fixed and loads much faster, the sidebar
  no longer closes on synthetic clicks, stuck tooltips are cleared, collapsed columns
  stay collapsed after a reload, and the Actions tooltip no longer overlaps its menu.
- Recruitment: the hired filter returns the right candidates.
- CI: the dependency install no longer fails when GitHub returns a temporary 504 while
  downloading the spaCy model. It now retries and keeps the wheel in the CI cache.
  `requirements.txt` is unchanged, so installs of the app are not affected.

### Security

One report from outside the team, reported privately, is fixed in this release. With
thanks to **@Cbdlll** for reporting it responsibly.

- **Stored cross-site scripting in the send-mail dialogs** — [GHSA-fp49-5rww-88pv](https://github.com/horilla/horilla-hr/security/advisories/GHSA-fp49-5rww-88pv)
  (High). A candidate name entered on a public application form could run script in the
  browser of a recruiter who opened the send-mail dialog for that candidate. The dialog
  no longer prints the name into a script. The employee send-mail dialog used the same
  pattern and is fixed too. Affects 1.2.0 through 2.3.0. Reported by **@Cbdlll**.

### Upgrading

- Run `python manage.py migrate` (new migrations in `offboarding`, `payroll` and
  `recruitment`).
- Dependencies are unchanged, so source installs do not need `pip install -r
  requirements.txt` again.
- Installations whose own settings replace the template context processors should add
  `base.context_processors.get_default_probation_period`.
- The recruitment stage type formerly called "hired" is now "shortlisted". Saved filters
  or reports that refer to it may need updating.
- API clients: no API version change (`API_VERSION` unchanged).

```bash
docker pull horilla/horilla-hr:2.3.1
```

## [2.3.0] — 2026-11-03

Security release. It fixes four privately reported vulnerabilities (the tax formula
sandbox, missing authorization checks in 36 views, the client address behind nginx, and
unbounded session rows), brings in the dependency security updates that landed after
2.2.0, repairs fresh source installs and image builds that broke when a spaCy dependency
released a bad version, and carries the features and fixes merged since 2.2.0.

**Upgrading from 2.2.0:** run `python manage.py migrate` (new migrations in `base`,
`leave` and `payroll`), then read *Breaking* and *Upgrading* below.

### Breaking

- Payroll: new Python tax formulas are off by default. Creating a Python-mode filing
  status, saving or editing a formula, and test-running one now need
  `HORILLA_ALLOW_PYTHON_TAX_FORMULAS=True` in `.env`. Formulas that are already stored
  keep running, so payslips are not affected, and slab-based filing statuses need
  nothing.
- Reverse proxies: the client address used for login lockouts and the attendance
  office-IP restriction now comes from `X-Forwarded-For` only on a connection from a
  proxy listed in `HORILLA_TRUSTED_PROXIES` (IP addresses, CIDR ranges or host names).
  The bundled Docker setup trusts its `nginx` service, so it needs nothing. If you run
  Horilla behind your own proxy or load balancer, set `HORILLA_TRUSTED_PROXIES` to its
  address, or every login will be counted against the proxy's address. This replaces
  `AXES_PROXY_COUNT`, which is no longer read.

### Added

- Employee: a Penalty tab on Policies and Disciplinary Actions, to list, create and
  delete penalties.
- Attendance: nested Group By on the monthly summary with pinned group headers, a columns
  button on the header row, highlighting of a summary chip's days on hover, and bulk
  overtime approval in a single update.
- Exports: every export dialog now asks for a file name and a format (Excel, CSV or
  PDF), shows an "Exporting..." progress dialog and uses the same column picker; the
  asset export gains a column picker.
- Recruitment: redesigned candidate login and application-tracking pages.
- Profiles: a corner ribbon marks archived employees and candidates ("Archived") and
  rejected candidates ("Rejected").
- Base: expired sessions are now cleared daily at 03:00 in the configured time zone
  (database-backed sessions; needs the scheduler process, as other background jobs do).
- Settings: `HORILLA_FIRST_DAY_OF_WEEK` sets the first day of the week for the "This
  Week" and "Last Week" quick dates (0 = Sunday, 1 = Monday ... 6 = Saturday). Monday by
  default, and for an empty or invalid value.
- Recruitment: dragging a candidate into a Hired stage that fills the vacancy shows a
  "Vacancy is filled" popup.
- Base: the scheduler's job history is trimmed daily at 03:15 in the configured time
  zone, keeping `HORILLA_SCHEDULER_HISTORY_DAYS` days (7 by default). Nothing removed the
  run history before, so the table grew without limit. Restart the scheduler to register
  the job.
- Payroll: pay periods are set per company in the Payslip Auto Generation tab. A period
  is either a calendar month or a cycle that starts on a chosen day, with a pay day.
  With *Generate Payslips Automatically* on, draft payslips are created for the
  company's employees on the day after each period ends. A period is claimed before it
  is generated, so two runs never produce the same period, and a manual run is
  available beside the switch.
- Leave: a leave type can choose how a carried-forward balance expires, from the first
  expiry date or from the employee's assignment date, and can leave out the company's
  week-offs when counting days. Missed leave resets can be run by hand from the leave
  ledger and from the leave type.
- Leave: leave types are created and edited in a dialog instead of a full page, and a
  leave request shows the available balance and says when an attachment is required.
- Recruitment: send an email to a candidate from the candidate profile, a rejection
  details section on the profile, and candidate filters for rejection status and survey
  answers.
- Attendance: the Day-wise summary has a Default Date Range action (this month, previous
  month, pay period or month cycle). Its import and export now use one sheet with status
  dropdowns, replacing the summary sheet.

### Changed

- Quick dates: "This Week" now covers the calendar week (it was today plus seven
  days), starting on Monday by default. "Last Week", "Last 7 Days" and "Next 7 Days" are
  added, and the dropdown is labelled "Quick filter".
- Attendance: Short Hours counts with Absent in the calendar strip and legend, and the
  monthly summary says so.
- Recruitment: the stage that holds rejected candidates is now created as "Rejected
  Candidates" (it was "Cancelled Candidates"). Stages that already exist keep their name.
  Recording a rejection moves the candidate into that stage, and moving a candidate out
  of it clears the rejected flag.
- Attendance: the Daily Work Status page moved from `/attendance/work-records/` to
  `/attendance/work-status/`; update bookmarks and links.
- Delete tooltips and labels that read "Remove" now read "Delete" in recruitment,
  project, payroll, mail, leave and the shared theme.
- PMS: the question template detail view uses the shared list view.
- Polish: loading animation on the import screens, a pointer cursor over clickable list
  rows, and standard button colours in several lists.
- Dependencies: Django REST framework 3.18.3 and setuptools 84.1.0 (see *Security*);
  `preshed` is pinned to 3.0.13 (see *Fixed*).
- Attendance: the Daily Work Status page is deprecated, and the Day-wise summary
  replaces it.
- Attendance: a half-day leave now counts as half a leave plus the upcoming half in the
  calendar. Half-day leave clashes are decided by the employee's shift and come with a
  plain explanation. Week-offs follow the roster period, and the last regularisation
  wins.
- Leave: a restriction can now cover several departments (it held one).
- Dashboard: the birthday widgets on the modern and ESS dashboards follow the
  *Birthday view* accessibility setting.
- Payroll: a tax formula is checked against an allow-list of syntax and attribute names
  instead of a list of forbidden ones. Arithmetic, branching, loops, comprehensions,
  helper functions and the list and dict methods `append`, `extend`, `insert`, `pop`,
  `get`, `items`, `keys`, `values`, `update`, `setdefault`, `copy`, `count`, `index`,
  `sort` and `reverse` all work as before. A stored formula that uses anything else
  (string methods, `yield`, classes or decorators) is refused when a payslip is
  generated, and needs rewriting.
- Permissions: a reporting manager can now act only for their own reports. Many forms and
  actions checked only that the user manages somebody, so a manager of one person could
  act for every employee. They now check the employee the request names, in leave
  (requests, allocations, assigning and importing balances), shift and work-type requests,
  rotating shifts, attendance, overtime and attendance requests, the monthly attendance
  summary, documents and document requests, employee records, bank details and notes, and
  the leave request API. Holders of the matching permission still act for anyone, and
  employees still act for themselves where they could before.
- Employee records: updating bank details, work information, the employee edit page and
  notes now checks the employee the record belongs to, as above. Employees can still update
  their own bank details; work information, which holds the reporting manager and pay,
  needs the permission even for one's own record.
- Attendance: the monthly summary's day detail and calendar show an employee's attendance
  only to that employee, their manager, or a holder of `attendance.view_attendance`.
- Recruitment: the candidate login is limited to five failed attempts per email and twenty
  per client address in fifteen minutes, and the session key changes on login.
- Payroll: the Django admin applies the same rules to filing statuses as the payroll pages.
- Client address: an IPv4 client reaching a dual-stack server (shown as `::ffff:a.b.c.d`)
  is now read as the IPv4 address, so trusted proxies, lockouts and office-IP rules written
  in IPv4 match.
- Permissions: these now need a permission or a role they did not need before. Creating an
  employee needs `employee.add_employee`. Archiving or un-archiving an employee needs
  `employee.delete_employee` (opening the list of records that block an archive still needs
  only view access). Holiday, weekly off day and approval-condition forms need the add or
  change permission for the model. The two biometric user-mapping actions need
  `biometric.add_biometricemployees`. LDAP settings and assigning permission groups are
  for superusers only.
- Roster Planner: it is limited to holders of `base.change_roster`. Everyone else sees and
  plans only their own reports, and publishing a department publishes only their reports'
  entries. The default Attendance Manager group now carries the roster permissions; they
  are added on migrate, per company assignment, and existing permissions are kept.
- Leave: the "approve now" option in the bulk leave allocation form needs the same right as
  approving a single request.
- Allocation screen: every employee named in a request is checked, whether it is in the
  address or the form body. Switching a login off is refused for a superuser's account
  (unless you are one) and for your own.
- Sessions: a request that arrives without a session cookie no longer creates a session row,
  so the session table no longer grows with every health check or script. Token-authenticated
  API clients keep their accessibility cache per user instead of per session.

### Removed

- Twelve dashboard endpoints that nothing in Horilla called, left over from the dashboard
  redesign: attendance trend, leave coverage, payroll summary, department overtime,
  leave by department, department leave days, employee status, today's leave, upcoming
  holidays, recruitment pipeline, announcement detail, and the read side of saved
  preferences (`/dashboard/load-prefs/`; saving is unchanged). Anyone scripting against
  those `/dashboard/` URLs should check them.
- Payroll: the one-off repair commands `normalise_payslip_basic_pay` and
  `normalise_payslip_deductions` are removed, with their tests. They repaired payslips
  that early builds of the new payroll engine stored with basic pay twice or with more
  deducted than earned. Release 2.2.0 already shipped the engine fix, so no released
  version wrote such payslips. If you ran a pre-release build with payroll data you
  want to keep, run the commands from the 2.2.0 tag first.

### Fixed

- Payroll: deductions on a payslip are now worked out in Sequence order (then creation
  order), as the Sequence field says. They were gathered without an order, so a
  deduction that uses the value of another one, such as a percentage of the provident
  fund, could come out as 0 or as the right amount depending on the order the database
  returned them. A deduction that reads another one with a higher Sequence than its own
  now reads 0 when a payslip is regenerated, so give the deduction it reads the lower
  Sequence. Payslips that are already generated do not change.
- Installs: `preshed` 3.0.14 makes spaCy fail while loading its model, which stopped a
  fresh `pip install -r requirements.txt` and image builds from producing a working app.
  `preshed` is pinned to 3.0.13 until spaCy or preshed ships a fix.
- Attendance dashboards: employees without a shift are expected only on the days they
  check in, approved leave is treated the same way on both dashboards, and the on-time
  and Checked In Today figures match who is checked in.
- Leave: the clashed-requests modal scopes clashes to the company and compares against
  the request that was opened.
- Base: the shift schedule form no longer fails when the shift or day is missing, and a
  company without a logo no longer shows a broken image in the sidebar.
- Employee: the bulk Archive and Un-Archive actions are shown only to users who may
  delete employees (the server already required it), and the confirmation dialog is
  restyled. Penalties: validation of deducted leave, and two typos.
- Recruitment: a rejected candidate can be dragged out of the Rejected stage on the
  pipeline.
- Exports: long values no longer overlap in PDF exports, and the project export no
  longer fails when a manager has no last name.
- Translated text containing quotes or other special characters no longer breaks the
  JavaScript on a page.
- Docker: nginx rate-limits login attempts rather than every request to the login page,
  so a session that expired no longer ends in a 429 on the login form.
- Geofencing: a company fence can be added while a global fence exists, and the global
  fence now applies to every company that has no fence of its own. The web punch, the
  API punch and the dashboard use the same rule, and the web punch is checked against
  the employee's own company when "all companies" is selected
  ([#1286](https://github.com/horilla/horilla-hr/issues/1286), reported by
  **@sanjaybora04**).
- Leave: a request that runs from December into January no longer charges the January
  company week-offs as leave
  ([#1315](https://github.com/horilla/horilla-hr/issues/1315), reported by **@Iweisc**).
- Leave: a half-day request next to a weekend counts as a half day when both exclusions
  (company leaves and holidays) are on, rather than a full day
  ([#1316](https://github.com/horilla/horilla-hr/issues/1316), reported by **@Iweisc**).
- Payroll: loan instalments that start on the 31st stay on the last day of each month
  and return to the 31st when the month has it, instead of settling on the 28th after
  February ([#1317](https://github.com/horilla/horilla-hr/issues/1317), reported by
  **@Iweisc**).
- Leave: the leave restriction keeps its department when it moves to several
  departments. Restrictions saved by a build that ran the first version of the
  migration lost their department and need to be entered again.
- Payroll: the currency symbol and its position come from the selected company's payroll
  settings in the payroll dashboard, report exports, payslips and emailed payslips,
  instead of a leftover "$" row.
- Payroll: deductions that reduce basic pay, gross pay or net pay are now also worked out
  in Sequence order. For example a 10% deduction at sequence 20 and a fixed 500 at
  sequence 10 on a gross of 27,000 now give 23,850 rather than 23,800. Payslips that are
  already generated do not change.
- Observability: `/metrics/` now reports `horilla_scheduler_jobs_overdue` and
  `horilla_scheduler_executions_total` (a gauge over the retained history), and no longer
  prints `horilla_scheduler_jobs_registered` twice.
- Docker: a first `make prod` on an empty database no longer stops with "web is unhealthy"
  before nginx starts. The first boot takes about five minutes, and the health check now
  waits ten minutes before it counts failures
  ([#1326](https://github.com/horilla/horilla-hr/issues/1326)). An existing installation
  that only ever saw the error can run `make prod` again.
- Helpdesk: the ticket detail page is readable in dark mode again: the description,
  comment bubbles, chat box and avatars use the theme colours, and the action buttons
  follow the primary colour
  ([#1337](https://github.com/horilla/horilla-hr/issues/1337), reported and fixed by
  **@ft-mammoo** in [#1346](https://github.com/horilla/horilla-hr/pull/1346)).

### Security

Four reports from outside the team, reported privately, are fixed in this release. With
thanks to **@anjanamanojbhadra**, **@brynnclaw** and **@adamsthws** for reporting them
responsibly.

- **Tax formula sandbox** — [GHSA-j58f-hghh-3mxj](https://github.com/horilla/horilla-hr/security/advisories/GHSA-j58f-hghh-3mxj)
  (High). A user who could edit a filing status could run code on the server through a
  custom Python tax formula. Formulas are now checked against an allow-list of syntax and
  attribute names instead of a list of forbidden ones, and new Python formulas are opt-in
  with `HORILLA_ALLOW_PYTHON_TAX_FORMULAS`. Reported by **@anjanamanojbhadra**.
- **Missing authorization checks in 36 views** — [GHSA-wqfh-3g4v-r9x5](https://github.com/horilla/horilla-hr/security/advisories/GHSA-wqfh-3g4v-r9x5)
  (High). Views and routes across leave, shifts, attendance, documents, employee records,
  the allocation screen, the roster planner, biometric devices, LDAP settings and the
  leave API lacked a permission or ownership check. See "Changed" for the new rules.
  Reported by **@brynnclaw**.
- **Client address behind nginx** — [GHSA-655c-hrrv-xq2h](https://github.com/horilla/horilla-hr/security/advisories/GHSA-655c-hrrv-xq2h)
  (Medium). Behind the bundled nginx every login came from the proxy's address, so the
  lockout counted one user across all clients, and a forged `X-Forwarded-For` could be
  used to avoid it or to pass the office-IP restriction. Reported by **@adamsthws**.
- **Unbounded session rows** — [GHSA-6mg2-mfpm-5mhv](https://github.com/horilla/horilla-hr/security/advisories/GHSA-6mg2-mfpm-5mhv)
  (Low). Every request without a session cookie created a database session row. Reported
  by **@adamsthws**.

Dependency updates:

- Django REST framework 3.18.3 closes
  [GHSA-33wh-fxxf-88vv](https://github.com/advisories/GHSA-33wh-fxxf-88vv),
  [GHSA-3547-9m27-7rxg](https://github.com/advisories/GHSA-3547-9m27-7rxg) and
  [GHSA-xw6w-gcfp-cf8m](https://github.com/advisories/GHSA-xw6w-gcfp-cf8m).
- setuptools 84.1.0 closes
  [GHSA-xmj3-9gf7-h52w](https://github.com/advisories/GHSA-xmj3-9gf7-h52w).

### Upgrading

- Run `python manage.py migrate` (new migrations in `base`, `leave` and `payroll`). This
  also adds the roster permissions to the Attendance Manager group.
- Source installs: run `pip install -r requirements.txt` again.
- Restart the scheduler (`manage.py run_scheduler`) so the session-cleanup and history
  trim jobs are registered.
- Docker with the bundled nginx: `docker/nginx.conf` is mounted from your checkout, so
  update it (git pull) and restart nginx to get the login rate-limit fix.
- Behind your own reverse proxy or load balancer: set `HORILLA_TRUSTED_PROXIES` (see
  *Breaking*).
- Python tax formulas: if you edit or add Python formulas, set
  `HORILLA_ALLOW_PYTHON_TAX_FORMULAS=True`, and only if everyone who can edit filing
  statuses is fully trusted. Stored formulas keep running either way, but a stored formula
  that uses string methods, `yield`, classes or decorators is now refused when a payslip
  is generated and needs rewriting. Tax slabs are not affected.
- Roles: check who plans rosters. Anyone who relied on the planner without
  `base.change_roster` will now see only their own reports.
- Managers who act for people outside their own team (for example a shared HR assistant
  who is a manager) now need the matching permission for that work.
- Installations whose own settings replace `MIDDLEWARE` should add
  `horilla.horilla_middlewares.ExportDownloadCookieMiddleware` and
  `horilla.horilla_middlewares.ExportOptionsMiddleware`, which the export dialogs use.
- API clients: no API version change (`API_VERSION` unchanged).

```bash
docker pull horilla/horilla-hr:2.3.0
```

## [2.2.0] — 2026-10-21

Feature release. Payroll gets a new engine (configurable components, batch runs, tax
packs), every module dashboard is rebuilt around one chart and legend style, there is a
new master-data import wizard, and leave gains a cancellation-request workflow. It also
carries the security fixes listed below.

**Upgrading from 2.1.x:** run `python manage.py migrate` (46 new migrations, additive;
tested against a 2.1.8 database loaded with demo data, no pending migrations afterwards).
See *Upgrading* below.

### Added

- **Payroll engine.** Configurable salary components with ordered evaluation, batch payroll
  runs with pay periods and a run-review list, tax packs with filing-status rules
  (income tax annualised by pay period), payslip editing with loss-of-pay breakdown and
  employer contributions, "How this was worked out" popovers, bulk salary-structure
  update from contracts, bonus-point balance on the encashment form, `YEARS_OF_SERVICE`
  and `YEARS_OF_CONTRACT` in formulas.
- **Master data import.** New `master_import` module with a wizard (employees first),
  plus import for leave requests, leave types, projects and assets (multiple file
  formats, per-row error reporting, downloadable templates).
- **Leave.** "Cancel Requested" status and cancellation workflow, payment filter,
  department chips on the trend chart, past-date restriction on requests, bulk
  approve / reject / delete.
- **Dashboards.** New Employee (My) Dashboard at `/my-dashboard/` with an Admin Dashboard
  switch; period pickers, count badges and a shared donut legend across all module
  dashboards; turnover report with hire-vs-turnover drill-down; legend choices are
  remembered per user and page.
- **Employees.** Random initial passwords, admin password reset and invitations, CSV
  export of reset results, Badge ID search, expired-documents panel, history tab across
  all models, more actions on the profile action button, back navigation from the edit
  views, and the signed-in user's username on their own profile.
- **Attendance.** Regularise a month by stating its totals, half-absent and split days
  in the monthly summary, bulk-resolve a range of calendar days, option to show future
  approved leave. The day popover has a single coloured status choice, editable hours
  with a live breakdown, one Save, and the full change history for the day.
- **Recruitment.** "How did you hear about us?" on the application form, rejected-by-reason
  chart, redesigned survey preview.
- **Other.** Announcement quick creation, asset *Lost* return status and service-request
  flow, per-device biometric log fetch, holiday duplication and "available for all"
  filter, mail-automation refresh, `seed_dashboard_demo_data` command.

### Changed

- Bulk actions (archive, approve, reject, delete) report counts and refresh the list in
  place across employee, leave, attendance, payroll, helpdesk, PMS, project and
  recruitment.
- Employee list default ordering is by ID rather than first name.
- "Is Active" / "Is …" labels are now "Active" etc. across all modules (migrations included).
- New recruitments no longer pre-tick *Post on LinkedIn*.
- The Cancelled stage type is now Rejected.
- Profile tabs, list views and group-by tables share one performance-tuned layout;
  dark-mode inconsistencies fixed.
- Leave: the standalone employee leave dashboard is removed (My Dashboard replaces it).
- Attendance: the *Partial Hours* option is removed from the calendar legend.
- Recruitment: survey questions are no longer tied to a recruitment or template; a
  question can be added to a template while the template is created. The About tab
  follows the employee About tab style. PMS feedback detail and overview pages are
  restyled.
- Pillow 13 (`>=13.0.0,<14`), PyJWT 2.15.1.

### Fixed

- Payroll: CTC Down loss-of-pay and basic-pay handling, structure components reaching
  everyone on the structure, payslip pages with unsaved payroll settings, tax-formula
  worker timeout, tax-rule and slab save errors, payslip PDF when `wkhtmltopdf` is off
  `PATH`.
- Attendance: top-absentees ignoring leave and holidays, half-day regularisation,
  future days counted absent, 405 on individual export, `WorkRecords.message` too short
  for translated text.
- Leave: 500 on the allocations list and on compensatory-file comment delete, empty
  clashed-requests modal, row locking on cancellation under PostgreSQL.
- Employee: password-reset modals, select fields and sticky tables, and the Documents
  tab button. The monthly summary row now colours as a whole on hover.
- Employee, PMS, recruitment, offboarding, helpdesk, project and base: assorted
  breadcrumb, redirection, filter, modal and chart fixes (full list in the commit
  history).
- Scheduled-job failures are now logged with their traceback; `rotate_shift` no longer
  fails when no rotating shift has started; Docker treats an empty `GUNICORN_WORKERS`
  as unset.

### Security

Five access-control issues, all requiring a signed-in account, reported privately. Every
one affects 2.0.0 through 2.1.8. With thanks to **@NotAFlightRisk**, **@deadpoor1**,
**@m0ssser** and **@wict0rious** for reporting them responsibly.

- **Employee leave tab** — [GHSA-mr87-qrw6-rf3g](https://github.com/horilla/horilla-hr/security/advisories/GHSA-mr87-qrw6-rf3g)
  (Medium). Any employee could open another employee's leave tab. It now requires the
  employee themselves, their manager, or the leave permission. Reported by **@NotAFlightRisk**.
- **Helpdesk ticket view** — [GHSA-7jjm-mcgq-9jj5](https://github.com/horilla/horilla-hr/security/advisories/GHSA-7jjm-mcgq-9jj5)
  (Medium). Any employee could read any ticket by id. Ticket access is now checked in
  one place for every ticket view. Reported by **@deadpoor1**.
- **Project and task detail API** — [GHSA-7jwm-2q24-6mv3](https://github.com/horilla/horilla-hr/security/advisories/GHSA-7jwm-2q24-6mv3)
  (Medium). Detail requests now apply the same scope as the list. Reported by **@m0ssser**.
- **Exports** — [GHSA-2847-55wj-6r5m](https://github.com/horilla/horilla-hr/security/advisories/GHSA-2847-55wj-6r5m)
  (Medium). Exports selected by id now apply the requester's scope, and the candidate
  export requires the candidate view permission. Reported by **@wict0rious**.
- **Survey attachment file names** — [GHSA-925v-gjrp-mwcp](https://github.com/horilla/horilla-hr/security/advisories/GHSA-925v-gjrp-mwcp)
  (Medium). Attachments are no longer saved under a client-controlled name. Reported by **@m0ssser**.

Pillow 13 and urllib3 2.8.0 also close the image-decoder and HTTP advisories in those
libraries.

### Upgrading

- Run `migrate`.
- API clients: no API version change (`API_VERSION` unchanged).
- Saved dashboard layouts are reset once so the new chart defaults apply.

```bash
docker pull horilla/horilla-hr:2.2.0
```

## [2.1.8] — 2026-09-26

Security release. **Upgrade from any 2.x — this closes an unauthenticated
remote code execution flaw.** All five issues below are reachable without
administrative privileges; the RCE needs no account at all.

### Security

| Advisory | Severity | Issue |
|---|---|---|
| [GHSA-x567-v324-7mr2](https://github.com/horilla/horilla-hr/security/advisories/GHSA-x567-v324-7mr2) | High | Unauthenticated remote code execution: the public recruitment application/survey flow let an anonymous visitor upload a `.py` file into an importable path, and the automation `get-to-mail-field` endpoint `__import__()`-ed a request-supplied module path, so a stored `<img>` auto-fetched by any recruiter's browser executed it as the server process |
| [GHSA-23vp-5g5x-mh2x](https://github.com/horilla/horilla-hr/security/advisories/GHSA-23vp-5g5x-mh2x) | High | Three `/api/attendance/` mail endpoints took the target `employee_id` from the request body under an unscoped "manages anyone" check, letting any reporting manager read any employee's PII, list every mail template, and send attacker-controlled HTML from the company SMTP identity to any employee |
| [GHSA-j3hc-6v4r-j658](https://github.com/horilla/horilla-hr/security/advisories/GHSA-j3hc-6v4r-j658) | Medium | The web check-in/out views did not enforce the configured geofence that the mobile/API flow already applied, so an employee outside the permitted area could punch in from a browser |
| [GHSA-r59f-4xh4-58cf](https://github.com/horilla/horilla-hr/security/advisories/GHSA-r59f-4xh4-58cf) | Medium | The web attendance office-IP restriction trusted the first `X-Forwarded-For` value, which the client controls, so an employee off the office network could spoof an allowed address |

With thanks to **@AlbertoFDR**, **@Ntn10** (with **@CARLOS1994ROMERO**), and
**@nanuzn** for reporting these responsibly.

**The RCE chain is cut at two independent points.** The candidate-survey upload
now rejects executable Python extensions (`.py`/`.pyc`/…), and the automation
model resolver no longer imports a caller-supplied path — it matches only
against Django's already-registered models, so a file placed on disk can never
be imported or executed through it.

**The attendance mail endpoints now name their target.**
`converted-mail-template` and `offline-employee-mail-send` use the
instance-scoped `manager_or_owner_permission_required` (the decorator the
pk-routed attendance endpoints already use), and `mail-templates` requires
`base.view_horillamailtemplate` — the same permission its web list view uses —
instead of "manages anyone".

**Web attendance enforces the same controls as the API.** Check-in/out now
apply the configured geofence (failing closed when the fence is enabled but the
location cannot be verified) and resolve the client IP with the trusted-proxy
bound `django-axes` already uses, honoring `X-Forwarded-For` only up to the
configured proxy count.

Also hardened: manager-only leave views (approve/reject/edit/delete/read) are
now scoped to the employee the caller actually manages rather than to any
reporting manager.

### Added

- REST: a `pending_approvals` count in the mobile home aggregate, reject-reason
  storage on request rejections, and a reimbursement `status` filter.
- REST: line managers can approve/reject reimbursements and reject asset
  requests for their own reports.
- REST: announcement list now respects its audience and gained a detail endpoint.
- Attendance dashboard: a tile for employees who missed a punch, and an
  "On Time" KPI filter.

### Fixed

- Work-type request create/approve no longer return `400` after saving the record.
- Leave ledger entries are dated by the local calendar rather than UTC.
- `Reimbursement.delete()` no longer raises `UnboundLocalError` on a pending claim.
- `EmployeeWorkInformationAPIView` no longer `500`s on its own list route.
- Leave overlap check ignores cancelled and rejected requests.
- Asset return-fine action is gated by configuration and permission.

### Changed

- Modern dashboard styling refresh (badge colors, KPI cards); the Open
  Recruitments KPI card was removed.
- PMS objective, meeting and task views restyled; objective templates excluded
  from the Assigned/All Objectives lists.

## [2.1.7] — 2026-09-16

Bug-fix release, and the first to carry a **security fix**: archiving an
employee did not revoke their login. Anyone offboarded by archiving since 2.1.x
kept working credentials — see below for what to check after upgrading.

One migration, `notifications.0003`, **drops five columns**. Read the Changed
section before upgrading.

### Security

- **Archiving an employee did not revoke their login.**
  ([#1239](https://github.com/horilla/horilla-hr/issues/1239), reported by
  **@Safeer1877**) Archiving removed the employee from every list and left the
  linked user account active, so an offboarded person could still sign in with
  every permission they held. Two faults masked each other: the user's flag was
  assigned the employee's *previous* value, and the user object was never saved
  — so nothing was written either way. The login gate is
  `HorillaUser.is_active`, which `CompanyScopedBackend` inherits from
  `ModelBackend` and which knows nothing about `Employee.is_active`.

  Affected the three archive views **and both REST API archive endpoints**
  (`EmployeeBulkArchiveView`, `EmployeeArchiveView`), which were outside the
  original report.

  **After upgrading**, check for user accounts that are still active while
  their employee record is archived — the fix corrects future archives but
  does not retroactively disable accounts archived before it. Clearing
  `is_active` also stops future logins without invalidating a session already
  in flight.

- **Three CRITICAL CVEs in the container's `perl-base`**
  (CVE-2026-13221, CVE-2026-42496, CVE-2026-8376). The image installed
  packages without first upgrading what the base image already carried, so a
  published Debian security patch was never picked up. The build now upgrades
  before installing.

### Fixed

- **Password reset emails linked to `example.com`.**
  ([#1241](https://github.com/horilla/horilla-hr/issues/1241), reported by
  **@KerelOlivier**) The link was built from `django.contrib.sites`, whose only
  row on a normal install is the framework's own default — and which Horilla
  never updates. Reset links now use the request host, matching what
  leave-request mail already did. The host is taken from `request.get_host()`,
  which is validated against `ALLOWED_HOSTS`; deployments behind a proxy should
  set `USE_X_FORWARDED_HOST` rather than have an unvalidated forwarded header
  steer a link that grants account access.

- **Creating a payslip returned a 500 after the payslip had been saved.**
  ([#1238](https://github.com/horilla/horilla-hr/issues/1238), reported by
  **@Safeer1877**) The redirect used a URL name belonging to an argument-less
  list view, so it raised `NoReverseMatch` *after* the payslip was committed.
  The obvious response — clicking Create again — produced a duplicate for the
  same employee and period. Also affected adding a bonus and a deduction.

- **Unpaid leave was deducted twice** when `deduct_leave_from_basic_pay` is
  enabled, which is the model default.
  ([#1225](https://github.com/horilla/horilla-hr/issues/1225), reported by
  **@Safeer1877**) The loss of pay came out of basic pay and again out of net
  pay, so the employee was underpaid by exactly the LOP amount.

- **The version shown in the UI said 2.1.5** on installs built from `2.0`
  after 2.1.6, because an unrelated commit reverted the version module.

- Numerous URL, HTMX-request and error-handling fixes across Asset,
  Attendance, Base, Leave, Offboarding, PMS and Project, including a
  `RelatedObjectDoesNotExist` when work information is absent and a duplicate
  key error on some URLs.

### Changed

- **Notification text now uses Django's native i18n** rather than storing one
  column per language. `notifications.0003` **removes the `verb_ar`,
  `verb_de`, `verb_en`, `verb_es` and `verb_fr` columns**, and that is not
  reversible: any text stored in them is dropped. Notifications are translated
  at render time from the base `verb` instead. Take a database backup before
  upgrading if those columns matter to you.

- Dependency updates, including `djangorestframework` 3.17.2 → 3.18.1 and
  `sentry-sdk` 2.20.0 → 2.69.1.

## [2.1.6] — 2026-09-11

Bug-fix release. No security content. One migration, `employee.0006`, which
alters only a field's `choices` and therefore emits no DDL on PostgreSQL — it
exists to put migration state back in step with the models.

### Fixed

- **An internal developer note rendered onto every report page, and into
  generated PDFs.** Django's template lexer is compiled without `re.DOTALL`, so
  a `{# #}` comment spanning lines is not recognised as a comment at all and is
  emitted as literal text. Nine templates shipped that way: all seven explorer
  reports, the standard report letterhead, and `standard_report_pdf.html` —
  the last of which put the note inside the PDFs that get circulated outside
  the company. A repo-wide check now rejects any `{#` left unterminated on its
  own line.

- **The Employee dashboard never loaded its KPIs or charts.**

- **A 500 on the attendance response endpoint.**

- **The self-onboarding portal crashed on its final step.** The account it
  creates is built directly from the portal form rather than through
  `authenticate()`, so it carries no `.backend`. `login()` requires one
  whenever several authentication backends are configured — always true here —
  and raised `ValueError` instead of completing onboarding.

- **Filters bled between lists that share a URL.** The saved-filter cache was
  keyed on path alone, so every pipeline stage embedded at the same path
  (candidate lists, offboarding employees) shared one entry: whichever stage
  wrote last had its filter served back to the others, which then rendered "No
  records found" while their own tab badge showed the correct count. The key
  now includes the params that identify the individual list.

- **Recruitment pipeline loading**, including N+1 queries, tab persistence,
  mail preview, column-toggle labels, and notification links that pointed at a
  stale pipeline.

- **Onboarding**: a missing active view-toggle, the wrong pagination size, a
  stage cache miss, and a two-column layout bug in the Create/Update Task
  modals.

- **The scheduler container reported itself unhealthy forever.** It reuses the
  web image and inherited a `HEALTHCHECK` that curls `localhost:8000/health/`,
  but it runs `run_scheduler` and binds no port, so the check could never pass.
  Harmless under Compose; an orchestrator gating on health would have
  restart-looped a service that was working correctly.

- **`pip install -r requirements.txt` behaved differently across machines.**
  Four packages had no version floor at all, and `pandas` asks for a different
  `numpy` major above and below Python 3.14 — so the same file resolved
  differently depending on the interpreter. Packages that ship compiled
  artifacts now carry a floor and a major cap, so pip can select a build that
  has a wheel for the interpreter in front of it instead of falling back to a
  source compile. Every pure-Python pin, and so every advisory pin, is
  unchanged. The README now also upgrades pip before installing, which the
  Dockerfile always did and the manual instructions never mentioned.

- **PMS**: nested scrollbars in the OKR detailed view.

- **A duplicate Status column** on the work type and shift request tabs.

- Requested Attendances now renders through the shared list table.

### Changed

- The Leave assign form and the Offboarding Exit Process pipeline follow the v2
  layout, the latter using per-tab navigation to match Recruitment.
- Filter, nav and pagination borders and accents follow the selected theme
  colour, including the per-app quick-action panels.
- Action button styling is consistent between detail and list views.
- Translations updated for Arabic, German, English, Spanish and French,
  including strings in JavaScript that were never marked for translation.

## [2.1.5] — 2026-09-09

Bug-fix release. No security content and no migration — but it carries fixes
for two problems that were reported by users and have been unavailable to them
until now.

### Fixed

- **Dashboard panels stuck on "Loading…" forever.** `HorillaFilterSet` called
  `self.data.getlist(...)`, which assumes a `QueryDict`. django-filter accepts
  any mapping, and eight call sites pass a plain dict — the offline/online and
  not-checked-in cards, their API equivalents, asset history and
  reimbursements. Every one raised `AttributeError`, returned a 500, and left
  the card it feeds spinning. Reported independently by **@owino600** in
  [#1216](https://github.com/horilla/horilla-hr/issues/1216) and by a customer
  after a v1→v2 migration; it affects every 2.1.x install, migrated or not.

- **Horilla would not start on a Windows console.** A warning in
  `horilla/config.py` contained an emoji, printed during `django.setup()` from
  `horilla_ldap`'s `AppConfig.ready()`. On a cp1252 console — the Windows
  default — encoding it raised `UnicodeEncodeError`, which propagated out of
  startup and killed the process. Any database predating the LDAP app triggers
  the warning path, so a v1→v2 migration hit it every time. Startup
  diagnostics are now ASCII and go through `logging`, which absorbs an encoding
  failure rather than letting it become fatal.

- **A full table load and a session write on every page view.** The breadcrumb
  context processor read every employee and every active candidate on every
  request and rewrote their ids into the session each time. It is now scoped,
  lazy, and writes only when the ids change. Reported and fixed by
  **@Roshan931** ([#1180](https://github.com/horilla/horilla-hr/pull/1180)).

- **The organisation chart showed a single node** for anyone with no direct
  reports, which read as a page that had failed to load. It now roots at the
  top of the viewer's reporting chain, stopping at a company boundary so a
  cross-company reporting line cannot expose another company's tree. By
  **@yuri-val** ([#1168](https://github.com/horilla/horilla-hr/pull/1168)).

- **Every employee showed as "Offline", permanently,** when check-in/check-out
  was disabled for the company. The indicator is now hidden rather than
  asserting something false. By **@yuri-val**
  ([#1169](https://github.com/horilla/horilla-hr/pull/1169)).

- **Survey template descriptions were saved but never displayed** anywhere a
  user could see them. By **@yuri-val**
  ([#1171](https://github.com/horilla/horilla-hr/pull/1171)).

- Candidate cards fall back to initials when a profile image is missing,
  instead of showing a broken image.

- Two `pre-commit` hooks failed on a clean checkout: a `ruff` B023 warning, and
  `check-yaml` on Compose's `!override` merge tag.

### Added

- **The running version is now visible in the UI** — in the sidebar footer and
  under Settings → System Preferences → About, with a link to that release's
  notes. Until now the version existed only in build metadata, so "which
  version are you on?" could not be answered from the screen. It is
  deliberately *not* exposed on `/health/` or `/ready/`, which are
  unauthenticated.

- Policy documents with an uploaded file now preview inline rather than
  offering a download. By **@yuri-val**
  ([#1175](https://github.com/horilla/horilla-hr/pull/1175)).

### Changed

- Eighteen commits adding `escapejs` to translated strings used inside
  JavaScript, plus missing `trans` tags and an i18n context processor.
  Apostrophes in translations no longer break the scripts they appear in.

### Upgrading

No migration or configuration change is required.

```bash
docker pull horilla/horilla-hr:2.1.5
```

## [2.1.4] — 2026-09-08

Security release. **Upgrade from any 2.x.** Both flaws below are reachable by an
ordinary employee holding no permission over the data they reach.

### Security

| Advisory | Severity | Issue |
|---|---|---|
| [GHSA-6fxh-v24c-4cmx](https://github.com/horilla/horilla-hr/security/advisories/GHSA-6fxh-v24c-4cmx) | Medium | The mail-template sanitizer's denylist was bypassable, leaving the server-side template injection that CVE-2026-63432 was meant to close reachable — any account in the stock `HR Manager` role could read any user's password hash, the superuser's included |
| [GHSA-97wm-28fj-g4pj](https://github.com/horilla/horilla-hr/security/advisories/GHSA-97wm-28fj-g4pj) | Critical | The API's manager check asked whether anybody at all reported to the caller, never which employee the record belonged to, so any employee who managed one person could approve, edit and delete other employees' leave, attendance, overtime, rotating assignments and documents |

With thanks to **@Ntn10** and **@lighthousekeeper1212** for reporting these
responsibly.

**The mail-template sanitizer is no longer a denylist.** `{{ }}` expressions
were checked only up to the first `|`, so a filter argument carried the path the
check rejected, and `{% %}` tags were checked only by name, so `{% with %}`,
`{% firstof %}` and every other tag carried it too. The body is now tokenized
with Django's own lexer — the same one that parses the result, so no construct
can be read differently by the check and the renderer — every part of a
construct is inspected rather than a prefix, and template tags are allow-listed
instead of denied two at a time. `{% include %}` and `{% extends %}`, which read
from disk and were on nobody's denylist, are shut with the same change. Eighteen
call sites share this function and only two of them added the strict allow-list,
so the fix is at the function, not at the endpoints that were reported.

**API manager checks now name their target.** `manager_permission_required`
established only that the caller managed *somebody*; the record was then loaded
straight from the URL. Seventeen record-specific handlers were on it. They now
use the target-scoped decorators introduced for
[GHSA-39gq-9wwx-p8hx](https://github.com/horilla/horilla-hr/security/advisories/GHSA-39gq-9wwx-p8hx)
and [GHSA-gc35-jfv9-r3cm](https://github.com/horilla/horilla-hr/security/advisories/GHSA-gc35-jfv9-r3cm),
with approve and reject endpoints refusing self-approval independently of the
manager test. The two bulk endpoints take their ids from the request body rather
than the URL and were not in the report; they apply the same rule per record,
since scoping only the by-id routes would have left their unscoped twins in
place.

Multiple-approval chains are unaffected: an approver a leave condition nominates
is admitted explicitly, because such an approver is frequently neither the
requester's reporting manager nor a permission holder.

### Fixed

- `PUT /api/attendance/converted-mail-template` and
  `POST /api/attendance/offline-employee-mail-send` returned a 500 instead of a
  404 for a template or employee id that does not exist.
- Removed an owner-or-manager permission helper on the rotating work-type
  assignment API that was written but never wired to a handler. The decorator
  now applied enforces the same rule.

### Added

- Regression tests for both advisories, including the allow cases — a scoped
  permission check is only correct if the people who legitimately held it still
  get through.

## [2.1.3] — 2026-09-07

Bug-fix and security release. **Upgrade if you are on 2.1.0, 2.1.1 or 2.1.2** —
three pages return a server error on all three, and the leave-allocation
authorization flaw below affects every 2.x release.

### Security

| Advisory | Severity | Issue |
|---|---|---|
| [GHSA-gc35-jfv9-r3cm](https://github.com/horilla/horilla-hr/security/advisories/GHSA-gc35-jfv9-r3cm) | Medium | Any employee who was the reporting manager of one person could approve their own leave allocation and credit an arbitrary number of days to their own balance |

With thanks to **@je-lv** for reporting it responsibly.

Approval now requires a second person who actually manages the requester, and
the approver may never be the requester — the two checks are independent, since
an employee can be recorded as their own reporting manager. The fix is at the
shared authorization gate, so the reject, read, edit and delete endpoints on the
same model are covered too: rejecting an approved allocation subtracts the days
again, and the edit endpoint accepts `requested_days`. Neither was in the report.

### Fixed

- **Attendance work records, the skill zone view and the attendance monthly
  summary returned a 500.** A documentation comment in the modern filter panel
  described where the filter body is included, and wrote that description using
  real template syntax. Django's lexer does not recognise CSS comments, so the
  `{% include %}` inside the comment was executed on every render; on the pages
  that include the panel directly — rather than through the generic nav, where
  the list views supply `filter_body_template` — the variable resolved empty and
  the include raised `TemplateDoesNotExist: No template names provided`.

  Reported by **@owino600** in
  [#1216](https://github.com/horilla/horilla-hr/issues/1216), with an accurate
  diagnosis of the cause.

- Two `{% url %}` tags in a disabled block of jQuery in the grace-time template
  were being resolved on every render for the same reason. They resolved, so
  nothing broke, but removing the routes they name would have 500ed the page
  from inside a comment. The block was already marked unused and has been
  removed.

### Added

- A test that fails the build if `{% include %}`, `{% extends %}`, `{% url %}` or
  `{% ssi %}` appears inside a CSS or JavaScript comment in any template. The
  defect above shipped in three consecutive releases without being noticed, so
  the class is now checked rather than the instance.

### Upgrading

No migration or configuration change is required.

```bash
docker pull horilla/horilla-hr:2.1.3
```

## [2.1.2] — 2026-09-07

Security patch release. **Upgrading is recommended for all installations.**

### Security

Three access-control issues, all exploitable by an ordinary low-privilege
account and none dependent on `DEBUG` or any operator setting.

| Advisory | Severity | Issue |
|---|---|---|
| [GHSA-39gq-9wwx-p8hx](https://github.com/horilla/horilla-hr/security/advisories/GHSA-39gq-9wwx-p8hx) | High | Any employee who managed one person could overwrite — or delete — any other employee's bank account details, redirecting salary payments |
| [GHSA-x72c-5gf7-97g3](https://github.com/horilla/horilla-hr/security/advisories/GHSA-x72c-5gf7-97g3) | Medium | Any authenticated employee could delete any other employee's documents, including contracts and identity documents |
| [GHSA-v963-hrfx-34mw](https://github.com/horilla/horilla-hr/security/advisories/GHSA-v963-hrfx-34mw) | Medium | Any candidate could write notes onto any other candidate's hiring record, across companies, and read that candidate's tracking page |

With thanks to **@je-lv** for reporting all three responsibly.

Each fix was made at the shared authorization gate rather than the reported
endpoint, so sibling endpoints on the same gate are covered too. The bank-detail
`DELETE` and the document `GET`/`PUT` were not in the reports and were reachable
the same way.

### Changed

- Editing a document through `PUT /api/employee/documents/<pk>/` now authorizes
  against `horilla_documents.change_document` rather than
  `horilla_documents.view_document`. Owners and reporting managers are
  unaffected; an integration that held only the view permission and relied on it
  to write will now be refused.
- `DELETE /api/employee/employee-bank-details/<pk>/` now also admits the record's
  owner, and restricts managers to their own reports rather than any manager of
  anyone.

### Upgrading

No migration or configuration change is required.

If you drive Horilla through the REST API, check the two permission changes
above before upgrading — an integration that wrote documents using only
`horilla_documents.view_document` will start receiving 403.

```bash
docker pull horilla/horilla-hr:2.1.2
```

## [2.1.1] — 2026-09-06

Security patch release. **Upgrading is recommended for all installations.**

### Security

| Advisory | Severity | Issue |
|---|---|---|
| [GHSA-rf47-2qgf-qq4j](https://github.com/horilla/horilla-hr/security/advisories/GHSA-rf47-2qgf-qq4j) | High | Stored XSS leading to credential theft — XSS validation was bypassed on every REST and direct write |
| [GHSA-cjr4-rrp6-g72j](https://github.com/horilla/horilla-hr/security/advisories/GHSA-cjr4-rrp6-g72j) | High | Local file read through PDF generation, via an XSS-filter bypass |
| [GHSA-56x4-6268-vg4f](https://github.com/horilla/horilla-hr/security/advisories/GHSA-56x4-6268-vg4f) | High | Reimbursement approval could rewrite the claimed payout amount |
| [GHSA-p745-9729-g8jw](https://github.com/horilla/horilla-hr/security/advisories/GHSA-p745-9729-g8jw) | Medium | A candidate could read any other candidate's uploaded documents |
| [GHSA-mpw3-7c6v-vfjp](https://github.com/horilla/horilla-hr/security/advisories/GHSA-mpw3-7c6v-vfjp) | Medium | An employee could read any other employee's leave requests |

With thanks to **@je-lv** and **@Pig-Tail** for reporting these responsibly.

### Changed

- Rich text (ticket descriptions and comments, recruitment descriptions, policy bodies,
  OKR comments) is sanitised on output with an allow-list rather than a blocklist. Images
  and inline colour are preserved; scripts, event handlers and `javascript:`/`data:` URLs
  are removed.
- "Default Export Access" is now an explicit per-company setting rather than
  permissive-by-absence.
- API rate limiting added; outstanding tokens are revoked when a password changes.

### Upgrading

No migration or configuration change is required by this release.

If you are upgrading from **2.0.x** and use the WhatsApp integration, note that
[2.1.0](https://github.com/horilla/horilla-hr/releases/tag/2.1.0) requires a Meta App
Secret — message delivery stops until it is set.

```bash
docker pull horilla/horilla-hr:2.1.1
```

[Unreleased]: https://github.com/horilla/horilla-hr/compare/2.4.0...HEAD
[2.5.0]: https://github.com/horilla/horilla-hr/compare/2.4.0...2.5.0
[2.4.0]: https://github.com/horilla/horilla-hr/compare/2.3.1...2.4.0
[2.3.1]: https://github.com/horilla/horilla-hr/compare/2.3.0...2.3.1
[2.3.0]: https://github.com/horilla/horilla-hr/compare/2.2.0...2.3.0
[2.2.0]: https://github.com/horilla/horilla-hr/compare/2.1.8...2.2.0
[2.1.8]: https://github.com/horilla/horilla-hr/compare/2.1.7...2.1.8
[2.1.7]: https://github.com/horilla/horilla-hr/compare/2.1.6...2.1.7
[2.1.6]: https://github.com/horilla/horilla-hr/compare/2.1.5...2.1.6
[2.1.5]: https://github.com/horilla/horilla-hr/compare/2.1.4...2.1.5
[2.1.4]: https://github.com/horilla/horilla-hr/compare/2.1.3...2.1.4
[2.1.3]: https://github.com/horilla/horilla-hr/compare/2.1.2...2.1.3
[2.1.2]: https://github.com/horilla/horilla-hr/compare/2.1.1...2.1.2
[2.1.1]: https://github.com/horilla/horilla-hr/releases/tag/2.1.1
