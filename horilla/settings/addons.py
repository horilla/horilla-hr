"""
Optional integrations (e.g. AWS S3 or an S3-compatible service such as MinIO)
layered on top of base settings.

Imported from horilla.settings.__init__ after base.py. Client overrides belong
in local_settings.py (imported after this module) — do not import them here.
"""

from .base import INSTALLED_APPS, MEDIA_ROOT, STORAGES, env

if env("AWS_ACCESS_KEY_ID", default=None):
    AWS_ACCESS_KEY_ID = env("AWS_ACCESS_KEY_ID")
    AWS_SECRET_ACCESS_KEY = env("AWS_SECRET_ACCESS_KEY")
    AWS_STORAGE_BUCKET_NAME = env("AWS_STORAGE_BUCKET_NAME")
    # An S3-compatible service (MinIO and the like) is reached at its own
    # endpoint. Without one boto3 builds an amazonaws.com URL, which is why
    # only AWS could be used (#1302). Blank counts as unset, because Compose
    # passes a bare `AWS_S3_ENDPOINT_URL=` through as "".
    AWS_S3_ENDPOINT_URL = env("AWS_S3_ENDPOINT_URL", default=None) or None
    if AWS_S3_ENDPOINT_URL:
        # Such a service usually has no region; boto3 then signs for
        # us-east-1, which is what MinIO expects unless told otherwise.
        AWS_S3_REGION_NAME = env("AWS_S3_REGION_NAME", default=None) or None
    else:
        # AWS signs requests and file URLs for the bucket's region, so on
        # AWS it stays required, as before.
        AWS_S3_REGION_NAME = env("AWS_S3_REGION_NAME")
    # Left to itself, boto3 still signs file URLs with the legacy SigV2
    # wherever AWS accepts it. Not every S3-compatible service does (Backblaze
    # B2 and Cloudflare R2 take only SigV4), so an endpoint defaults to SigV4.
    # On AWS nothing changes unless this is set.
    AWS_S3_SIGNATURE_VERSION = env("AWS_S3_SIGNATURE_VERSION", default=None) or (
        "s3v4" if AWS_S3_ENDPOINT_URL else None
    )
    # DEFAULT_FILE_STORAGE was removed in Django 5.1 and this project pins
    # 5.2, so setting it alone is silently ignored -- uploads kept going to
    # local disk while the bucket stayed empty. STORAGES["default"] is the
    # replacement and is what FileField actually reads.
    _default_storage_backend = env("DEFAULT_FILE_STORAGE")
    DEFAULT_FILE_STORAGE = _default_storage_backend
    STORAGES = {
        **STORAGES,
        "default": {"BACKEND": _default_storage_backend},
    }
    AWS_S3_ADDRESSING_STYLE = env("AWS_S3_ADDRESSING_STYLE")
    # Files are read from the bucket and sent by the application. A larger one waits
    # in a temporary file and not in memory (the libraries keep it all in memory).
    AWS_S3_MAX_MEMORY_SIZE = GS_MAX_MEMORY_SIZE = env.int(
        "BUCKET_MAX_MEMORY_SIZE", default=5 * 1024 * 1024
    )

if env("AWS_ACCESS_KEY_ID", default=None) and "storages" not in INSTALLED_APPS:
    INSTALLED_APPS.append("storages")

if env("AWS_ACCESS_KEY_ID", default=None) and "storages" in INSTALLED_APPS:
    # MEDIA_URL stays /media/: files in the bucket are opened there too, so that the rule
    # of each file decides who reads it (horilla/stored_files.py).
    MEDIA_ROOT = f"{env('MEDIA_ROOT')}/{env('NAMESPACE')}/"
