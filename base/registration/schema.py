"""The registration contract: exactly what leaves an installation, and nothing else."""

SCHEMA_VERSION = 1

# Bump when the notice text changes in substance (the version is the date of the text). A
# "draft-" version marks wording that the legal review has not approved yet; it must not ship
# in a release.
NOTICE_VERSION = "2026-12-30"
# Earlier notices that still count as accepted. 2026-12-21 only removed the optional contact checkbox and said in a
# sentence how to stop emails, so an install that registered under 2026-12-20 is not sent back to the form (and its
# messages keep flowing). 2026-12-30 no longer says that an unconfirmed address is deleted after 30 days; for someone
# who confirmed, nothing changed. Add a version here only when a change takes nothing new from the person.
COMPATIBLE_NOTICE_VERSIONS = frozenset({"2026-12-20", "2026-12-21"})
# Where the full policy lives; HORILLA_REGISTRATION_NOTICE_URL (https) replaces it for a private deployment.
PRIVACY_POLICY_URL = "https://www.horilla.com/privacy-policy/"

REGISTRATION_PATH = "/v1/registrations"
SUPPORT_PATH = "/v1/support"
SUPPORT_TOPICS = (
    ("question", "Question"),
    ("problem", "Problem"),
    ("feature", "Feature idea"),
    ("sales", "Pricing or services"),
)
SUPPORT_SUBJECT_MIN, SUPPORT_SUBJECT_MAX = 5, 120
SUPPORT_MESSAGE_MIN, SUPPORT_MESSAGE_MAX = 10, 4000
SUPPORT_TIMEOUT = 8
CHAT_PATH = "/v1/chat"
CHAT_MAX_BODY = 1000
CHAT_POLL_SECONDS = 15
CHAT_TIMEOUT = 6
REQUEST_TIMEOUT = 5
MAX_PAYLOAD_BYTES = 4 * 1024

USAGE_CHOICES = (
    ("evaluating", "Evaluating Horilla"),
    ("internal", "Using it for our own company"),
    ("implementing", "Setting it up for a client"),
)
SIZE_CHOICES = (
    ("1-10", "1-10 employees"),
    ("11-50", "11-50 employees"),
    ("51-200", "51-200 employees"),
    ("201-1000", "201-1000 employees"),
    ("1001+", "More than 1000 employees"),
)

# The closed list of keys in the payload. Add a key here and in build_payload together,
# or the sender refuses to send (see client._checked).
ALLOWED_KEYS = frozenset(
    {
        "schema_version",
        "installation_id",
        "notice_version",
        "full_name",
        "email",
        "phone",
        "company_name",
        "country",
        "company_size",
        "usage",
        "horilla_version",
        "edition",
        "accepted_on",
    }
)

# Retry back-off after a failed send, in minutes. The last value repeats.
RETRY_MINUTES = (5, 30, 120, 720, 1440)
# A permanent refusal from the server (bad data) is not retried.
PERMANENT_STATUS = frozenset({400, 401, 403, 404, 410, 413, 422})
# Refusals of the data itself: final at once. The others above are retried a few times first (see client).
FINAL_STATUS = frozenset({400, 413, 422})
MAX_ATTEMPTS_BEFORE_REJECT = 8
