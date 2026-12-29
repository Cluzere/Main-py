import unittest

from clouzer_cloudflare_tunnel import validate_local_http_url


class CloudflareTunnelValidationTests(unittest.TestCase):
    def test_accepts_loopback_http_origin(self):
        self.assertEqual(
            validate_local_http_url("http://127.0.0.1:25622"),
            "http://127.0.0.1:25622",
        )
        self.assertEqual(
            validate_local_http_url("http://localhost:26011/"),
            "http://127.0.0.1:26011",
        )

    def test_rejects_non_loopback_or_non_http_targets(self):
        for value in (
            "https://127.0.0.1:25622",
            "http://195.123.189.237:25622",
            "http://example.com:25622",
            "http://127.0.0.1",
            "http://127.0.0.1:25622/path",
            "http://user:pass@127.0.0.1:25622",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_local_http_url(value)


if __name__ == "__main__":
    unittest.main()
