"""
Media on MinIO or another S3-compatible service, configured from the
environment (#1302).

horilla/settings/addons.py turns the AWS_* environment variables into
django-storages settings. It never read AWS_S3_ENDPOINT_URL, so boto3 always
built an amazonaws.com URL and only AWS itself could hold media. It also
required AWS_S3_REGION_NAME, which a MinIO server does not have, so settings
failed to load before the endpoint could even matter. And boto3 still signs
file URLs with SigV2 by default, which services such as Backblaze B2 and
Cloudflare R2 refuse, so an endpoint defaults to SigV4.

The settings tests run addons.py afresh against an environment that holds only
the variables a test names, so a developer's own .env or shell cannot leak in,
and the INSTALLED_APPS it appends to is a copy. The storage tests build the S3
backend with those settings; boto3 signs URLs locally, so nothing here makes a
network request.
"""

import importlib.util
import os
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from horilla.settings import base as base_settings

ADDONS = Path(base_settings.__file__).with_name("addons.py")

# Every variable addons.py reads.
S3_VARIABLES = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_STORAGE_BUCKET_NAME",
    "AWS_S3_REGION_NAME",
    "AWS_S3_ENDPOINT_URL",
    "AWS_S3_ADDRESSING_STYLE",
    "AWS_S3_SIGNATURE_VERSION",
    "DEFAULT_FILE_STORAGE",
    "MEDIA_URL",
    "MEDIA_ROOT",
    "NAMESPACE",
)

# The AWS setup the docs describe.
AWS = {
    "AWS_ACCESS_KEY_ID": "AKIAEXAMPLE",
    "AWS_SECRET_ACCESS_KEY": "not-a-real-secret",
    "AWS_STORAGE_BUCKET_NAME": "horilla-media",
    "AWS_S3_REGION_NAME": "eu-west-1",
    "AWS_S3_ADDRESSING_STYLE": "virtual",
    "DEFAULT_FILE_STORAGE": "storages.backends.s3.S3Storage",
    "MEDIA_URL": "/media",
    "MEDIA_ROOT": "/app/media",
    "NAMESPACE": "horilla",
}

# The MinIO setup the docs describe: an endpoint, path-style, no region.
MINIO_ENDPOINT = "http://minio.example.test:9000"
MINIO = {
    **{key: value for key, value in AWS.items() if key != "AWS_S3_REGION_NAME"},
    "AWS_ACCESS_KEY_ID": "minio-access-key",
    "AWS_S3_ENDPOINT_URL": MINIO_ENDPOINT,
    "AWS_S3_ADDRESSING_STYLE": "path",
}


def without(environ, key):
    return {name: value for name, value in environ.items() if name != key}


def load_addons(environ):
    """Run addons.py as a deployment whose S3 variables are exactly `environ`."""
    process_env = {
        name: value for name, value in os.environ.items() if name not in S3_VARIABLES
    }
    spec = importlib.util.spec_from_file_location(
        "horilla.settings._addons_under_test", ADDONS
    )
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(
        os.environ, {**process_env, **environ}, clear=True
    ), mock.patch.object(
        base_settings, "INSTALLED_APPS", list(base_settings.INSTALLED_APPS)
    ):
        spec.loader.exec_module(module)
    return module


def aws_settings(module):
    """The AWS_* settings a module defines, ready for override_settings."""
    return {
        name: getattr(module, name) for name in dir(module) if name.startswith("AWS_")
    }


class S3SettingsFromEnvironmentTests(SimpleTestCase):
    def test_aws_settings_are_as_before(self):
        settings = load_addons(AWS)

        self.assertIsNone(settings.AWS_S3_ENDPOINT_URL)
        self.assertIsNone(settings.AWS_S3_SIGNATURE_VERSION)
        self.assertEqual(settings.AWS_S3_REGION_NAME, "eu-west-1")
        self.assertEqual(settings.AWS_S3_ADDRESSING_STYLE, "virtual")
        self.assertEqual(settings.AWS_STORAGE_BUCKET_NAME, "horilla-media")
        self.assertEqual(
            settings.STORAGES["default"],
            {"BACKEND": "storages.backends.s3.S3Storage"},
        )
        self.assertIn("storages", settings.INSTALLED_APPS)
        self.assertEqual(settings.MEDIA_URL, "/media/horilla/")
        self.assertEqual(settings.MEDIA_ROOT, "/app/media/horilla/")

    def test_aws_still_requires_a_region(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "AWS_S3_REGION_NAME"):
            load_addons(without(AWS, "AWS_S3_REGION_NAME"))

    def test_the_endpoint_reaches_django_storages(self):
        settings = load_addons(MINIO)

        self.assertEqual(settings.AWS_S3_ENDPOINT_URL, MINIO_ENDPOINT)
        self.assertEqual(settings.AWS_S3_ADDRESSING_STYLE, "path")
        self.assertEqual(
            settings.STORAGES["default"],
            {"BACKEND": "storages.backends.s3.S3Storage"},
        )
        self.assertIn("storages", settings.INSTALLED_APPS)

    def test_an_endpoint_makes_the_region_optional(self):
        self.assertIsNone(load_addons(MINIO).AWS_S3_REGION_NAME)
        self.assertIsNone(
            load_addons({**MINIO, "AWS_S3_REGION_NAME": ""}).AWS_S3_REGION_NAME
        )

    def test_an_endpoint_keeps_a_region_that_is_given(self):
        settings = load_addons({**MINIO, "AWS_S3_REGION_NAME": "eu-central-1"})

        self.assertEqual(settings.AWS_S3_REGION_NAME, "eu-central-1")

    def test_an_endpoint_signs_with_sigv4(self):
        self.assertEqual(load_addons(MINIO).AWS_S3_SIGNATURE_VERSION, "s3v4")
        self.assertEqual(
            load_addons(
                {**MINIO, "AWS_S3_SIGNATURE_VERSION": ""}
            ).AWS_S3_SIGNATURE_VERSION,
            "s3v4",
        )

    def test_the_signature_version_can_be_chosen(self):
        self.assertEqual(
            load_addons(
                {**MINIO, "AWS_S3_SIGNATURE_VERSION": "s3"}
            ).AWS_S3_SIGNATURE_VERSION,
            "s3",
        )
        self.assertEqual(
            load_addons(
                {**AWS, "AWS_S3_SIGNATURE_VERSION": "s3v4"}
            ).AWS_S3_SIGNATURE_VERSION,
            "s3v4",
        )

    def test_a_blank_endpoint_means_aws(self):
        # Compose passes a bare `AWS_S3_ENDPOINT_URL=` through as "".
        settings = load_addons({**AWS, "AWS_S3_ENDPOINT_URL": ""})

        self.assertIsNone(settings.AWS_S3_ENDPOINT_URL)
        self.assertIsNone(settings.AWS_S3_SIGNATURE_VERSION)
        with self.assertRaisesMessage(ImproperlyConfigured, "AWS_S3_REGION_NAME"):
            load_addons(
                {**without(AWS, "AWS_S3_REGION_NAME"), "AWS_S3_ENDPOINT_URL": ""}
            )

    def test_without_an_access_key_media_stays_on_disk(self):
        settings = load_addons({"AWS_S3_ENDPOINT_URL": MINIO_ENDPOINT})

        self.assertEqual(aws_settings(settings), {})
        self.assertEqual(settings.STORAGES, base_settings.STORAGES)
        self.assertNotIn("storages", settings.INSTALLED_APPS)
        self.assertEqual(settings.MEDIA_URL, base_settings.MEDIA_URL)
        self.assertEqual(settings.MEDIA_ROOT, base_settings.MEDIA_ROOT)


class S3StorageUrlTests(SimpleTestCase):
    """The backend built from those settings sends files where they say."""

    def file_url(self, environ, name="employee/photo.png"):
        # Imported here so that a missing boto3 fails these tests by name
        # instead of stopping the whole module from loading.
        from storages.backends.s3 import S3Storage

        with override_settings(**aws_settings(load_addons(environ))):
            return urlsplit(S3Storage().url(name))

    def test_file_urls_point_at_the_endpoint(self):
        url = self.file_url(MINIO)

        self.assertEqual(f"{url.scheme}://{url.netloc}", MINIO_ENDPOINT)
        self.assertEqual(url.path, "/horilla-media/employee/photo.png")
        # Private media: the link is signed, and with SigV4.
        self.assertIn("X-Amz-Algorithm=AWS4-HMAC-SHA256", url.query)
        self.assertIn("X-Amz-Signature=", url.query)

    def test_aws_file_urls_are_as_before(self):
        url = self.file_url(AWS)

        self.assertTrue(url.netloc.startswith("horilla-media.s3."), url.netloc)
        self.assertTrue(url.netloc.endswith(".amazonaws.com"), url.netloc)
        self.assertEqual(url.path, "/employee/photo.png")
