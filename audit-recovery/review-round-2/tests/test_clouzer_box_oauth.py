import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_box_oauth as box


class BoxPerUserOAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_token_file = os.environ.get("BOX_TOKEN_FILE")
        self.old_secret = os.environ.get("OAUTH_SHARED_SECRET")
        self.old_url = os.environ.get("OAUTH_PUBLIC_URL")
        os.environ["BOX_TOKEN_FILE"] = str(Path(self.temp.name) / "box_tokens.json")
        os.environ["OAUTH_SHARED_SECRET"] = "test-secret-" + ("x" * 48)
        os.environ["OAUTH_PUBLIC_URL"] = "https://clouzer-auth.xsystemsdomains.xyz"

    def tearDown(self):
        for key, old in (
            ("BOX_TOKEN_FILE", self.old_token_file),
            ("OAUTH_SHARED_SECRET", self.old_secret),
            ("OAUTH_PUBLIC_URL", self.old_url),
        ):
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        self.temp.cleanup()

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


class BoxOAuthServerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_broker_cleanup_is_registered_before_aiohttp_setup_freezes_signals(self):
        old_values = {
            key: os.environ.get(key)
            for key in (
                "BOX_CLIENT_ID", "BOX_CLIENT_SECRET", "BOX_REDIRECT_URI",
                "BOX_OAUTH_PORT", "OAUTH_PUBLIC_URL", "OAUTH_SHARED_SECRET", "CLOUZER_OAUTH_BROKER_ENABLED",
            )
        }
        os.environ.update({
            "BOX_CLIENT_ID": "test-client",
            "BOX_CLIENT_SECRET": "test-secret",
            "BOX_REDIRECT_URI": "https://clouzer-auth.example.test/callback",
            "BOX_OAUTH_PORT": "15497",
            "OAUTH_PUBLIC_URL": "https://clouzer-auth.example.test",
            "OAUTH_SHARED_SECRET": "test-secret-" + ("x" * 48),
            "CLOUZER_OAUTH_BROKER_ENABLED": "1",
        })

        async def wait_for_cancel(_app):
            await asyncio.Event().wait()

        try:
            with patch("clouzer_oauth_broker.run_oauth_broker", side_effect=wait_for_cancel):
                with patch.object(box.web.TCPSite, "start", new_callable=AsyncMock):
                    runner = await box.start_box_oauth_server()
                    self.assertIsNotNone(runner)
                    task = runner.app["oauth_broker_task"]
                    self.assertFalse(task.done())
                    await runner.cleanup()
                    self.assertTrue(task.cancelled())
        finally:
            for key, value in old_values.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    async def test_github_app_only_listener_starts_before_public_callback_url_exists(self):
        keys = (
            "BOX_CLIENT_ID", "BOX_CLIENT_SECRET", "BOX_REDIRECT_URI",
            "BOX_OAUTH_PORT", "GITHUB_APP_ID", "GITHUB_APP_SLUG",
            "GITHUB_APP_PRIVATE_KEY", "GITHUB_APP_PRIVATE_KEY_BASE64",
            "GITHUB_APP_SETUP_URL", "CLOUZER_OAUTH_BROKER_ENABLED",
        )
        old = {key: os.environ.get(key) for key in keys}
        try:
            for key in keys:
                os.environ.pop(key, None)
            os.environ.update({
                "BOX_OAUTH_PORT": "15498",
                "GITHUB_APP_ID": "123456",
                "GITHUB_APP_SLUG": "clouzer-ai",
                "GITHUB_APP_PRIVATE_KEY_BASE64": "ZmFrZS1rZXk=",
                "CLOUZER_OAUTH_BROKER_ENABLED": "0",
            })
            with patch.object(box.web.TCPSite, "start", new_callable=AsyncMock):
                runner = await box.start_box_oauth_server()
            self.assertIsNotNone(runner)
            routes = {
                route.resource.canonical
                for route in runner.app.router.routes()
                if getattr(route, "resource", None) is not None
            }
            self.assertIn("/github/callback", routes)
            self.assertNotIn("/callback", routes)
            await runner.cleanup()
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
