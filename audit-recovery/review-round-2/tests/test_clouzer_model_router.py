import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from clouzer_model_router import build_model_candidates, is_model_unavailable_error


class ModelRouterTests(unittest.TestCase):
    def test_primary_then_fallback(self):
        self.assertEqual(
            build_model_candidates(" gpt-6.1-sol ", "gpt-6.3-astra"),
            ("gpt-6.1-sol", "gpt-6.3-astra"),
        )

    def test_empty_fallback_and_duplicate(self):
        self.assertEqual(build_model_candidates("gpt-6.1-sol", ""), ("gpt-6.1-sol",))
        self.assertEqual(
            build_model_candidates("gpt-6.1-sol", "gpt-6.1-sol"),
            ("gpt-6.1-sol",),
        )

    def test_model_not_found_404_is_failover_eligible(self):
        error = RuntimeError(
            'Responses HTTP 404: {"error":{"message":"Model \\"gpt-6.3-astra\\" is not supported by any configured account in this group","type":"model_not_found"}}'
        )
        self.assertTrue(is_model_unavailable_error(error))

    def test_model_access_403_is_failover_eligible(self):
        self.assertTrue(is_model_unavailable_error(
            RuntimeError('Responses HTTP 403: {"error":{"message":"model access denied"}}')
        ))

    def test_generic_403_does_not_trigger_failover(self):
        self.assertFalse(is_model_unavailable_error(
            RuntimeError("Responses HTTP 403: account billing is suspended")
        ))

    def test_transient_503_does_not_trigger_model_failover(self):
        self.assertFalse(is_model_unavailable_error(
            RuntimeError("Responses HTTP 503: upstream unavailable")
        ))

    def test_multiple_environment_candidates_preserve_primary_and_legacy_model(self):
        # XINGCHI_PRIMARY_MODEL=gpt-6.1-sol; XINGCHI_MODEL=gpt-6.3-astra
        self.assertEqual(
            build_model_candidates("gpt-6.1-sol", "gpt-6.3-astra", "gpt-6.3-astra"),
            ("gpt-6.1-sol", "gpt-6.3-astra"),
        )

    def test_explicit_fallback_is_kept_after_legacy_model(self):
        self.assertEqual(
            build_model_candidates("primary", "legacy-model", "explicit-fallback"),
            ("primary", "legacy-model", "explicit-fallback"),
        )

    def test_codex_cli_identity_is_used_for_both_responses_call_sites(self):
        source = (ROOT / "revisi_audit_final_main.py").read_text(encoding="utf-8")
        self.assertEqual(source.count('"User-Agent": "codex_cli_rs/0.170.0"'), 2)
        self.assertEqual(source.count('"Originator": "codex_cli_rs"'), 2)
        self.assertNotIn('"X-Client": "opencode"', source)
        self.assertNotIn('"Originator": "opencode"', source)


if __name__ == "__main__":
    unittest.main()
