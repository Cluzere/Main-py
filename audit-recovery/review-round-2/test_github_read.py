import asyncio
import hashlib
import unittest

from clouzer_github_read import (
    GitHubReadContextBudgetExceeded,
    github_requested_file_matches,
    github_read_is_selective_request,
    github_read_tool_choice,
    read_complete_github_file,
    run_github_integrity_self_tests,
)


def git_blob_sha(text):
    raw = text.encode("utf-8")
    header = b"blob " + str(len(raw)).encode("ascii") + b"\0"
    return hashlib.sha1(header + raw, usedforsecurity=False).hexdigest()


def chunk_response(content, offset, total, sha, size_bytes, complete, next_offset):
    return {
        "content": content,
        "offset": offset,
        "total_chars": total,
        "sha": sha,
        "size_bytes": size_bytes,
        "complete": complete,
        "truncated": not complete,
        "next_offset": next_offset,
    }


class GitHubReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_integrity_self_test_suite_passes(self):
        result = await run_github_integrity_self_tests()
        self.assertTrue(result["all_passed"], result["cases"])
        self.assertEqual(result["executed"], result["passed"])

    async def test_reads_multiple_chunks_and_verifies_unicode_blob(self):
        content = "A" * 1000 + "café 東京" + "B" * 1000
        raw = content.encode("utf-8")
        sha = git_blob_sha(content)
        responses = [
            chunk_response(content[:1000], 0, len(content), sha, len(raw), False, 1000),
            chunk_response(content[1000:2000], 1000, len(content), sha, len(raw), False, 2000),
            chunk_response(content[2000:], 2000, len(content), sha, len(raw), True, None),
        ]
        calls = []

        async def execute(_user_id, tool_name, args, _session):
            calls.append((tool_name, dict(args)))
            return responses.pop(0)

        result = await read_complete_github_file(
            execute, 123, {"repository": "owner/repo", "path": "src/app.py", "max_chars": 1000}, object()
        )
        self.assertEqual(result["content"], content)
        self.assertTrue(result["complete"])
        self.assertFalse(result["truncated"])
        self.assertEqual(result["chunks_read"], 3)
        self.assertEqual([item[1]["offset"] for item in calls], [0, 1000, 2000])
        self.assertEqual([item[1]["_cache_continuation"] for item in calls], [False, True, True])

    async def test_resume_reads_only_remaining_prefix_and_verifies_eof(self):
        content = "x" * 1000 + "café" + "y" * 1000
        raw = content.encode("utf-8")
        sha = git_blob_sha(content)
        prefix = content[:1000]
        checkpoint = {
            "content": prefix,
            "repository": "owner/repo",
            "path": "docs/readme.md",
            "ref": "main",
            "offset": len(prefix),
            "total_chars": len(content),
            "size_bytes": len(raw),
            "sha": sha,
            "chunks_read": 1,
        }
        calls = []

        async def execute(_user_id, _tool_name, args, _session):
            calls.append(dict(args))
            offset = args["offset"]
            piece = content[offset:]
            return chunk_response(piece, offset, len(content), sha, len(raw), True, None)

        result = await read_complete_github_file(
            execute,
            123,
            {"repository": "owner/repo", "path": "docs/readme.md", "ref": "main", "max_chars": 300000},
            object(),
            resume_state=checkpoint,
        )
        self.assertEqual(result["content"], content)
        self.assertEqual(result["chunks_read"], 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["offset"], 1000)

    async def test_complete_checkpoint_is_verified_without_network_call(self):
        content = "checkpoint selesai ✓"
        raw = content.encode("utf-8")
        checkpoint = {
            "content": content,
            "repository": "owner/repo",
            "path": "a.txt",
            "ref": None,
            "offset": len(content),
            "total_chars": len(content),
            "size_bytes": len(raw),
            "sha": git_blob_sha(content),
            "chunks_read": 1,
        }

        async def unexpected_call(*_args):
            self.fail("EOF checkpoint must not fetch another chunk")

        result = await read_complete_github_file(
            unexpected_call, 1, {"repository": "owner/repo", "path": "a.txt"}, object(),
            resume_state=checkpoint,
        )
        self.assertEqual(result["content"], content)
        self.assertTrue(result["complete"])

    async def test_rejects_gap_between_chunks(self):
        async def execute(*_args):
            return chunk_response("abc", 0, 6, "a" * 40, 6, False, 4)

        with self.assertRaisesRegex(RuntimeError, "Panjang potongan"):
            await read_complete_github_file(
                execute, 1, {"repository": "owner/repo", "path": "a.txt", "max_chars": 1000}, object()
            )

    async def test_rejects_sha_change_between_chunks(self):
        content = "A" * 1001
        raw = content.encode("utf-8")
        sha = git_blob_sha(content)
        responses = [
            chunk_response(content[:1000], 0, len(content), sha, len(raw), False, 1000),
            chunk_response(content[1000:], 1000, len(content), "f" * 40, len(raw), True, None),
        ]

        async def execute(*_args):
            return responses.pop(0)

        with self.assertRaisesRegex(RuntimeError, "File GitHub berubah saat sedang dibaca"):
            await read_complete_github_file(
                execute, 1, {"repository": "owner/repo", "path": "a.txt", "max_chars": 1000}, object()
            )

    async def test_context_budget_defers_before_reading_full_file(self):
        content = "z" * 1001
        raw = content.encode("utf-8")
        responses = [chunk_response(content[:1000], 0, len(content), git_blob_sha(content), len(raw), False, 1000)]
        calls = []

        async def execute(*_args):
            calls.append(1)
            return responses.pop(0)

        with self.assertRaises(GitHubReadContextBudgetExceeded):
            await read_complete_github_file(
                execute,
                1,
                {"repository": "owner/repo", "path": "large.txt", "max_chars": 1000},
                object(),
                max_total_chars=1000,
            )
        self.assertEqual(len(calls), 1)

    async def test_rejects_checkpoint_for_different_path(self):
        checkpoint = {
            "content": "x",
            "repository": "owner/repo",
            "path": "old.txt",
            "ref": None,
            "offset": 1,
            "total_chars": 2,
            "size_bytes": 2,
            "sha": git_blob_sha("xy"),
            "chunks_read": 1,
        }

        async def unexpected_call(*_args):
            self.fail("Mismatched checkpoint must be rejected before fetch")

        with self.assertRaisesRegex(RuntimeError, "tidak cocok"):
            await read_complete_github_file(
                unexpected_call, 1, {"repository": "owner/repo", "path": "new.txt"}, object(),
                resume_state=checkpoint,
            )


class GitHubRequestedPathTests(unittest.TestCase):
    def test_explicit_function_or_line_request_is_selective(self):
        self.assertTrue(github_read_is_selective_request("Audit function parse_config in app.py"))
        self.assertTrue(github_read_is_selective_request("Read only lines 120-160 of app.py"))
        self.assertTrue(github_read_is_selective_request("Baca bagian autentikasi di app.py"))

    def test_named_file_defaults_to_full_read_unless_explicitly_bounded(self):
        self.assertFalse(github_read_is_selective_request("Read app.py"))
        self.assertFalse(github_read_is_selective_request("Read the entire file app.py"))
        self.assertFalse(github_read_is_selective_request("Baca seluruh file app.py, termasuk semua bagian"))

    def test_contextual_investigation_uses_segment_even_when_file_path_is_known(self):
        cases = (
            "Audit src/auth.py and identify the cause of the login bug",
            "Review src/bot.py for unnecessary tool calls",
            "Debug src/client.py and explain why requests repeat",
            "Analisis src/router.py untuk menemukan kesalahan routing",
            "Periksa src/worker.py dan jelaskan bagian yang menyebabkan duplikasi",
        )
        for prompt in cases:
            with self.subTest(prompt=prompt):
                self.assertEqual(
                    github_read_tool_choice(prompt, {"src/auth.py"}),
                    {"type": "function", "name": "github_read_file_segment"},
                )

    def test_explicit_whole_file_request_overrides_investigative_default(self):
        self.assertEqual(
            github_read_tool_choice("Audit the entire file src/auth.py", {"src/auth.py"}),
            {"type": "function", "name": "github_read_file"},
        )

    def test_plain_read_request_preserves_full_file_semantics(self):
        self.assertEqual(
            github_read_tool_choice("Read src/auth.py", {"src/auth.py"}),
            {"type": "function", "name": "github_read_file"},
        )

    def test_repository_discovery_remains_model_selected_without_known_path(self):
        self.assertEqual(github_read_tool_choice("Audit the repository"), "required")


    def test_matches_case_insensitive_repository_relative_suffix(self):
        self.assertTrue(github_requested_file_matches("src/App.py", "repo/src/app.PY"))

    def test_matches_basename_but_not_different_basename(self):
        self.assertTrue(github_requested_file_matches("README.md", "docs/readme.MD"))
        self.assertFalse(github_requested_file_matches("README.md", "docs/other.md"))


if __name__ == "__main__":
    unittest.main()
