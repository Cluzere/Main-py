"""Regression tests for Xingchi model selection and client identity headers."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from clouzer_model_router import build_model_candidates


class XingchiModelSelectionTests(unittest.TestCase):
    def test_primary_and_legacy_model_envs_both_remain_candidates(self):
        # Mirrors the current X Systems environment:
        # XINGCHI_PRIMARY_MODEL=gpt-6.1-sol
        # XINGCHI_MODEL=gpt-6.3-astra
        models = build_model_candidates(
            "gpt-6.1-sol",
            "gpt-6.3-astra",
            "gpt-6.3-astra",
        )
        self.assertEqual(models, ("gpt-6.1-sol", "gpt-6.3-astra"))

    def test_explicit_fallback_is_retained_after_legacy_model(self):
        self.assertEqual(
            build_model_candidates("primary", "legacy-model", "explicit-fallback"),
            ("primary", "legacy-model", "explicit-fallback"),
        )

    def test_candidates_are_trimmed_and_deduplicated(self):
        self.assertEqual(
            build_model_candidates(" primary ", "primary", " fallback "),
            ("primary", "fallback"),
        )

    def test_codex_cli_identity_is_used_for_both_responses_call_sites(self):
        source = (ROOT / "revisi_audit_final_main.py").read_text(encoding="utf-8")
        self.assertEqual(source.count('"User-Agent": "codex_cli_rs/0.170.0"'), 2)
        self.assertEqual(source.count('"Originator": "codex_cli_rs"'), 2)
        self.assertNotIn('"X-Client": "opencode"', source)
        self.assertNotIn('"Originator": "opencode"', source)


if __name__ == "__main__":
    unittest.main()
