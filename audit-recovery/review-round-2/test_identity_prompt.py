from pathlib import Path
import unittest


SOURCE = Path(__file__).with_name("revisi_audit_final_main.py").read_text(encoding="utf-8")
PROMPT_START = SOURCE.index('BASE_SYSTEM_PROMPT = f"""')
PROMPT_END = SOURCE.index('\n"""', PROMPT_START)
PROMPT = SOURCE[PROMPT_START:PROMPT_END]


class ClouzerIdentityPromptTests(unittest.TestCase):
    def test_identity_uses_runtime_model_id_instead_of_stale_sol_label(self):
        self.assertIn("Model aktif:", PROMPT)
        self.assertIn("{XINGCHI_MODEL}", PROMPT)
        self.assertNotIn("GPT 6.1 SOL", PROMPT)
        self.assertNotIn("gpt-6.1-sol", PROMPT)

    def test_creator_is_clouzerd_and_distinct_from_model_provider(self):
        self.assertIn("Kamu adalah Clouzer", PROMPT)
        self.assertIn("clouzerd", PROMPT)
        self.assertIn("OpenAI", PROMPT)
        self.assertIn("bukan pembuat bot atau platform Clouzer", PROMPT)
        self.assertIn("Xingchi", PROMPT)

    def test_thread_titles_do_not_claim_a_fixed_model(self):
        self.assertIn('thread_title = f"Clouzer AI | {interaction.user.display_name}"', SOURCE)
        self.assertNotIn('thread_title = f"GPT 6.1 SOL |', SOURCE)


if __name__ == "__main__":
    unittest.main()
