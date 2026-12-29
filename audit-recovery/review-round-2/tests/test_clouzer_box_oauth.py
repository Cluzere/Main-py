import os
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_box_oauth as box


class BoxPerUserOAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_token_file = os.environ.get("BOX_TOKEN_FILE")
        self.old_secret = os.environ.get("OAUTH_SHARED_SECRET")
        self.old_url = os.environ.get("OAUTH_PUBLIC_URL")
        self.old_direct_url = os.environ.get("CLOUZER_OAUTH_DIRECT_PUBLIC_URL")
        self.old_redirect = os.environ.get("BOX_REDIRECT_URI")
        os.environ["BOX_TOKEN_FILE"] = str(Path(self.temp.name) / "box_tokens.json")
        os.environ["OAUTH_SHARED_SECRET"] = "test-secret-" + ("x" * 48)
        os.environ["OAUTH_PUBLIC_URL"] = "https://clouzer-auth.xsystemsdomains.xyz"

    def tearDown(self):
        for key, old in (
            ("BOX_TOKEN_FILE", self.old_token_file),
            ("OAUTH_SHARED_SECRET", self.old_secret),
            ("OAUTH_PUBLIC_URL", self.old_url),
            ("CLOUZER_OAUTH_DIRECT_PUBLIC_URL", self.old_direct_url),
            ("BOX_REDIRECT_URI", self.old_redirect),
        ):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        self.temp.cleanup()

    def test_direct_callback_url_takes_precedence_over_legacy_broker(self):
        os.environ['CLOUZER_OAUTH_DIRECT_PUBLIC_URL'] = 'https://test-tunnel.trycloudflare.com'
        os.environ['BOX_REDIRECT_URI'] = 'https://test-tunnel.trycloudflare.com/callback'
        url = box.create_box_login_url(123456789)
        self.assertEqual(urlparse(url).netloc, 'test-tunnel.trycloudflare.com')
        self.assertEqual(box._box_redirect_uri(), 'https://test-tunnel.trycloudflare.com/callback')

    def test_direct_callback_requires_exact_registered_redirect_uri(self):
        os.environ['CLOUZER_OAUTH_DIRECT_PUBLIC_URL'] = 'https://test-tunnel.trycloudflare.com'
        os.environ['BOX_REDIRECT_URI'] = 'https://wrong.example/callback'
        with self.assertRaises(RuntimeError):
            box._box_redirect_uri()

    def test_direct_public_url_rejects_path_and_non_https(self):
        for value in ('http://example.com', 'https://example.com/path', 'https://user@example.com'):
            os.environ['CLOUZER_OAUTH_DIRECT_PUBLIC_URL'] = value
            with self.assertRaises(RuntimeError):
                box.create_box_login_url(123456789)

    def test_box_tokens_are_isolated_by_discord_user(self):
        first = box._token_path(1001)
        second = box._token_path(2002)
        self.assertNotEqual(first, second)
        self.assertNotEqual(first.parent, Path(os.environ["BOX_TOKEN_FILE"]).parent)
        box._save_tokens(first, {"access_token": "user-one", "refresh_token": "refresh-one"})
        self.assertTrue(box.box_is_connected(1001))
        self.assertFalse(box.box_is_connected(2002))
        box.disconnect_box(1001)
        self.assertFalse(box.box_is_connected(1001))
        self.assertFalse(box.box_is_connected(2002))

    def test_login_state_is_signed_and_bound_to_discord_user(self):
        url = box.create_box_login_url(123456789)
        state = parse_qs(urlparse(url).query)["state"][0]
        self.assertEqual(box._box_user_from_state(state), 123456789)
        self.assertIsNone(box._box_user_from_state(state + "tampered"))

    def test_expired_or_unsigned_state_is_rejected(self):
        self.assertIsNone(box._box_user_from_state("1.123456789.nonce.signature"))

    def test_token_exchange_uses_active_public_broker_callback(self):
        os.environ["BOX_REDIRECT_URI"] = "https://clouzer-box.wispbyte.app/callback"
        self.assertEqual(
            box._box_redirect_uri(),
            "https://clouzer-auth.xsystemsdomains.xyz/callback",
        )

    def test_connection_requires_refresh_token(self):
        box._save_tokens(box._token_path(3003), {"access_token": "access-only"})
        self.assertFalse(box.box_is_connected(3003))
        box._save_tokens(box._token_path(3004), {
            "access_token": "access",
            "refresh_token": "refresh",
        })
        self.assertTrue(box.box_is_connected(3004))


if __name__ == "__main__":
    unittest.main()
