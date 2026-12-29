import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_cloudflare_tunnel as tunnel


class CloudflareTunnelValidationTests(unittest.TestCase):
    def test_local_origin_must_be_loopback_with_port(self):
        self.assertEqual(
            tunnel.validate_local_http_url("http://127.0.0.1:15497"),
            "http://127.0.0.1:15497",
        )

    def test_rejects_non_loopback_origin(self):
        for value in (
            "http://195.123.189.237:15497",
            "https://127.0.0.1:15497",
            "http://127.0.0.1",
            "http://127.0.0.1:15497/path",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    tunnel.validate_local_http_url(value)

    def test_named_tunnel_requires_stable_https_origin(self):
        self.assertEqual(
            tunnel.validate_public_https_url("https://oauth.example.com/"),
            "https://oauth.example.com",
        )
        for value in (
            "http://oauth.example.com",
            "https://user:pass@oauth.example.com",
            "https://oauth.example.com/path",
            "https://oauth.example.com/?token=secret",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    tunnel.validate_public_https_url(value)


if __name__ == "__main__":
    unittest.main()
