import ast
import unittest
from pathlib import Path

SOURCE = Path(__file__).with_name("revisi_audit_final_main.py")
TREE = ast.parse(SOURCE.read_text(encoding="utf-8"))


def load_normalizer():
    node = next(
        item for item in TREE.body
        if isinstance(item, ast.FunctionDef) and item.name == "normalize_pending_resume_turn"
    )
    module = ast.Module(body=[node], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {
        "MAX_RECENT_MESSAGES": 40,
        "scrub_secrets": lambda value: value,
        "scrub_base64_text": lambda value: value,
        "json": __import__("json"),
        "time": __import__("time"),
        "logging": __import__("logging"),
    }
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace["normalize_pending_resume_turn"]


normalize = load_normalizer()


def load_progress_checkpoint_builder(secret_scrubber=lambda value: value):
    from clouzer_github_read import normalize_github_read_resume_state
    nodes = [
        item for item in TREE.body
        if isinstance(item, ast.FunctionDef)
        and item.name in {"normalize_pending_resume_turn", "build_github_read_progress_checkpoint"}
    ]
    namespace = {
        "MAX_RECENT_MESSAGES": 40,
        "scrub_secrets": secret_scrubber,
        "scrub_base64_text": lambda value: value,
        "json": __import__("json"),
        "time": __import__("time"),
        "logging": __import__("logging"),
        "normalize_github_read_resume_state": normalize_github_read_resume_state,
    }
    module = ast.Module(body=nodes, type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace["build_github_read_progress_checkpoint"]


class ResumeCheckpointTests(unittest.TestCase):
    def test_keeps_original_prompt_partial_and_successful_github_results(self):
        checkpoint = normalize({
            "owner_id": 123,
            "message_id": 456,
            "mode": "full",
            "messages": [
                {"role": "system", "content": "system context"},
                {"role": "user", "content": "audit 3/3"},
            ],
            "extra_input": [
                {"type": "function_call", "call_id": "call-1", "name": "github_read_file"},
                {"type": "function_call_output", "call_id": "call-1", "output": "{\"success\":true}"},
            ],
            "partial_text": "partial audit",
        })
        self.assertIsNotNone(checkpoint)
        self.assertEqual(checkpoint["messages"][-1]["content"], "audit 3/3")
        self.assertEqual(checkpoint["partial_text"], "partial audit")
        self.assertEqual(len(checkpoint["extra_input"]), 2)
        self.assertEqual(checkpoint["mode"], "full")

    def test_rejects_invalid_owner_or_message_identity(self):
        base = {
            "owner_id": 123, "message_id": 456,
            "messages": [{"role": "user", "content": "request"}],
        }
        self.assertIsNone(normalize({**base, "owner_id": "123"}))
        self.assertIsNone(normalize({**base, "message_id": 0}))

    def test_strips_non_text_image_payload_from_persisted_context(self):
        checkpoint = normalize({
            "owner_id": 123,
            "message_id": 456,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": "read this"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,secret"}},
                ],
            }],
        })
        self.assertIsNotNone(checkpoint)
        self.assertEqual(checkpoint["messages"][0]["content"], [
            {"type": "text", "text": "read this"}
        ])

    def test_progress_checkpoint_persists_valid_verified_prefix(self):
        build = load_progress_checkpoint_builder()
        base = {
            "owner_id": 123, "message_id": 456,
            "messages": [{"role": "user", "content": "read file"}],
        }
        progress = {
            "chunk_content": "abc", "offset": 0, "repository": "owner/repo",
            "path": "README.md", "total_chars": 6, "size_bytes": 6,
            "sha": "a" * 40, "chunks_read": 1,
        }
        checkpoint, persisted, reason = build(base, progress, "main")
        self.assertTrue(persisted)
        self.assertEqual(reason, "persisted")
        self.assertEqual(checkpoint["github_read_progress"]["content"], "abc")
        self.assertEqual(checkpoint["github_read_progress"]["offset"], 3)

    def test_secret_scanner_rejection_disables_durable_prefix_without_aborting(self):
        build = load_progress_checkpoint_builder(
            lambda value: value.replace("SECRET_TOKEN", "[REDACTED]")
        )
        base = {
            "owner_id": 123, "message_id": 456,
            "messages": [{"role": "user", "content": "read file"}],
        }
        progress = {
            "chunk_content": "public SECRET_TOKEN text", "offset": 0,
            "repository": "owner/repo", "path": "README.md",
            "total_chars": 24, "size_bytes": 24, "sha": "b" * 40, "chunks_read": 1,
        }
        checkpoint, persisted, reason = build(base, progress, "main")
        self.assertFalse(persisted)
        self.assertEqual(reason, "secret_scan")
        self.assertIsNotNone(checkpoint)
        self.assertNotIn("github_read_progress", checkpoint)

    def test_checkpoint_size_rejection_falls_back_to_restartable_checkpoint(self):
        build = load_progress_checkpoint_builder()
        base = {
            "owner_id": 123, "message_id": 456,
            "messages": [{"role": "user", "content": "x" * 4_999_000}],
        }
        progress = {
            "chunk_content": "a" * 2_000, "offset": 0, "repository": "owner/repo",
            "path": "README.md", "total_chars": 3_000, "size_bytes": 3_000,
            "sha": "c" * 40, "chunks_read": 1,
        }
        checkpoint, persisted, reason = build(base, progress, "main")
        self.assertFalse(persisted)
        self.assertEqual(reason, "checkpoint_storage_limit")
        self.assertIsNotNone(checkpoint)
        self.assertNotIn("github_read_progress", checkpoint)

    def test_rejects_checkpoint_over_safe_serialized_size(self):
        checkpoint = normalize({
            "owner_id": 123,
            "message_id": 456,
            "messages": [{"role": "user", "content": "x" * 5_100_100}],
        })
        self.assertIsNone(checkpoint)


if __name__ == "__main__":
    unittest.main()
