import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_ngrok_tunnel as tunnel


class NgrokTunnelValidationTests(unittest.TestCase):
    def test_local_target_must_be_loopback_http(self):
        self.assertEqual(
            tunnel._validate_local_url("http://localhost:15497"),
            "http://127.0.0.1:15497",
        )
        for value in (
            "https://127.0.0.1:15497",
            "http://example.com:15497",
            "http://127.0.0.1:15497/path",
            "http://127.0.0.1",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    tunnel._validate_local_url(value)

    def test_domain_must_be_a_hostname_not_a_url(self):
        self.assertEqual(
            tunnel._validate_domain("Clouzer-abc.ngrok-free.app"),
            "clouzer-abc.ngrok-free.app",
        )
        for value in (
            "",
            "https://clouzer.ngrok-free.app",
            "clouzer.ngrok-free.app/path",
            "user@clouzer.ngrok-free.app",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    tunnel._validate_domain(value)

    def test_missing_or_short_auth_token_is_rejected_before_connect(self):
        with self.assertRaises(ValueError):
            import asyncio
            asyncio.run(tunnel.start_ngrok_tunnel(
                "http://127.0.0.1:15497", "short", "clouzer.ngrok-free.app"
            ))


if __name__ == "__main__":
    unittest.main()
