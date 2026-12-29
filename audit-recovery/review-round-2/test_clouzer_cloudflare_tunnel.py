import unittest
from unittest.mock import patch

from clouzer_cloudflare_tunnel import (
    _probe_public_health_once,
    validate_local_http_url,
    validate_public_https_url,
    verify_public_health,
)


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


    def test_named_tunnel_requires_stable_https_origin(self):
        self.assertEqual(
            validate_public_https_url("https://oauth.example.com/"),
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
                    validate_public_https_url(value)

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

class CloudflarePublicReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def test_readiness_retries_until_health_is_reachable(self):
        with patch("clouzer_cloudflare_tunnel._probe_public_health_once", side_effect=[(False, "DNS lookup failed"), (True, "ok")]) as probe:
            await verify_public_health("https://oauth.example.com", timeout=1, interval=0.001)
            self.assertEqual(probe.call_count, 2)

    async def test_readiness_fails_when_public_health_never_comes_up(self):
        with patch("clouzer_cloudflare_tunnel._probe_public_health_once", return_value=(False, "DNS lookup failed")):
            with self.assertRaisesRegex(TimeoutError, "public readiness failed"):
                await verify_public_health("https://oauth.example.com", timeout=0.01, interval=0.001)

    def test_probe_reports_dns_failure_without_http_request(self):
        with patch("clouzer_cloudflare_tunnel.socket.getaddrinfo", side_effect=OSError("NXDOMAIN")), patch("clouzer_cloudflare_tunnel.urllib.request.urlopen") as open_url:
            ok, reason = _probe_public_health_once("https://oauth.example.com")
            self.assertFalse(ok)
            self.assertIn("DNS lookup failed", reason)
            open_url.assert_not_called()

if __name__ == "__main__":
    unittest.main()
