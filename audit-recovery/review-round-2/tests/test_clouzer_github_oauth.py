import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_github_oauth as oauth


class GitHubOAuthStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_is_encrypted_and_scoped_to_discord_user(self):
        with tempfile.TemporaryDirectory() as temp:
            token_path = Path(temp) / "tokens.json"
            key = Fernet.generate_key().decode("ascii")
            encrypted = Fernet(key.encode("ascii")).encrypt(b"fake-access-token").decode("ascii")
            with patch.dict(os.environ, {
                "GITHUB_TOKEN_FILE": str(token_path),
                "GITHUB_TOKEN_ENCRYPTION_KEY": key,
            }):
                await __import__("asyncio").to_thread(oauth._save_store, {
                    "1001": {"token": encrypted, "github_user_id": 77, "login": "test-user"}
                })
                self.assertTrue(await oauth.github_is_connected(1001))
                self.assertFalse(await oauth.github_is_connected(2002))
                self.assertTrue(await oauth.disconnect_github(1001))
                self.assertFalse(await oauth.github_is_connected(1001))

    async def test_authorization_state_is_bound_to_discord_user(self):
        with patch.dict(os.environ, {
            "GITHUB_CLIENT_ID": "client-id",
            "GITHUB_CLIENT_SECRET": "client-secret",
            "GITHUB_REDIRECT_URI": "https://example.test/github/callback",
            "GITHUB_TOKEN_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
        }):
            url = await oauth.create_github_authorization_url(1001)
            self.assertIn("scope=read%3Auser+public_repo", url)
            self.assertEqual(len(oauth._pending), 1)
            _, (owner_id, _) = next(iter(oauth._pending.items()))
            self.assertEqual(owner_id, "1001")
            oauth._pending.clear()


if __name__ == "__main__":
    unittest.main()
