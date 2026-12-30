"""The signature of a Firma delivery is right or wrong, never an error."""

import hashlib
import hmac

from django.test import SimpleTestCase

from horilla_firma.firma_api import verify_signature_header

NOW = 1_700_000_000
BODY = b'{"type": "x"}'


class SignatureTests(SimpleTestCase):
    def check(self, header, secret="s1"):
        return verify_signature_header(header, BODY, secret, NOW)

    def signed(self, secret="s1", moment=NOW):
        value = hmac.new(secret.encode(), b"%d." % moment + BODY, hashlib.sha256)
        return f"t={moment},v1={value.hexdigest()}"

    def test_a_right_signature_is_accepted(self):
        self.assertEqual(self.check(self.signed()), "ok")
        self.assertEqual(self.check(self.signed(moment=NOW - 86400)), "stale")

    def test_anything_else_is_invalid(self):
        for header in (
            None,
            "",
            "t=,v1=a",
            f"t={NOW}",
            "t=\u0661\u0662\u0663,v1=aa",
            f"t={NOW},v1=\u00f6\u4ee4",
            f"t={'9' * 5000},v1=aa",
            f"t=-{NOW},v1=aa",
            f"t={NOW}\n,v1=aa",
            self.signed("s2"),
        ):
            with self.subTest(header=(header or "")[:30]):
                self.assertEqual(self.check(header), "invalid")

    def test_no_secret_accepts_nothing(self):
        for secret in ("", None):
            self.assertEqual(self.check(self.signed(""), secret), "invalid")
