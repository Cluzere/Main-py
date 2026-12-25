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

    def test_creator_identity_uses_stable_discord_user_id(self):
        self.assertIn("CREATOR_DISCORD_ID", PROMPT)
        self.assertIn("jangan menentukan pencipta dari username/display name", PROMPT)
        self.assertIn("OpenAI", PROMPT)
        self.assertIn("bukan pembuat bot/platform", PROMPT)
        self.assertIn("Xingchi", PROMPT)
        self.assertNotIn("clouzerd (username Discord pemilik bot)", PROMPT)

    def test_discord_profile_context_uses_current_names_and_profile_media(self):
        self.assertIn('CREATOR_DISCORD_ID = (os.getenv("CREATOR_DISCORD_ID") or', SOURCE)
        self.assertIn("async def get_discord_profile_context", SOURCE)
        self.assertIn("Username terkini:", SOURCE)
        self.assertIn("display_avatar", SOURCE)
        self.assertIn("banner", SOURCE)
        self.assertIn("Bio/About Me: tidak tersedia", SOURCE)
        self.assertIn("intents.members = DISCORD_PROFILE_CONTEXT_ENABLED", SOURCE)
        self.assertIn("async def on_member_join", SOURCE)
        self.assertIn("async def on_user_update", SOURCE)

    def test_thread_titles_do_not_claim_a_fixed_model(self):
        self.assertIn('thread_title = f"Clouzer AI | {interaction.user.display_name}"', SOURCE)
        self.assertNotIn('thread_title = f"GPT 6.1 SOL |', SOURCE)


if __name__ == "__main__":
    unittest.main()
