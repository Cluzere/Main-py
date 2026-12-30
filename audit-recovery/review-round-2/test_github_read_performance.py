import hashlib
import unittest

from clouzer_github_read import (
    GitHubReadContextBudgetExceeded,
    read_complete_github_file,
    _git_blob_sha1_from_text_chunks,
)


def git_blob_sha(text):
    raw = text.encode("utf-8")
    header = b"blob " + str(len(raw)).encode("ascii") + b"\0"
    return hashlib.sha1(header + raw, usedforsecurity=False).hexdigest()


class GitHubReadPerformanceRegressionTests(unittest.IsolatedAsyncioTestCase):

    def test_streaming_blob_hash_matches_canonical_hash_across_unicode_chunks(self):
        source = "Lampung 🏝️ café 漢字"
        chunks = ["Lampung ", "🏝️ ", "café ", "漢字"]
        actual_sha, actual_size = _git_blob_sha1_from_text_chunks(chunks, len(source.encode("utf-8")))
        self.assertEqual(actual_sha, git_blob_sha(source))
        self.assertEqual(actual_size, len(source.encode("utf-8")))

    async def test_multichunk_read_uses_deterministic_cache_continuation(self):
        source = "A" * 1000 + "B" * 1000 + "C" * 317
        sha = git_blob_sha(source)
        calls = []

        async def execute_tool(user_id, tool_name, args, session):
            calls.append(dict(args))
            offset = args["offset"]
            end = min(len(source), offset + 1000)
            part = source[offset:end]
            return {
                "content": part,
                "offset": offset,
                "next_offset": end if end < len(source) else None,
                "total_chars": len(source),
                "size_bytes": len(source.encode("utf-8")),
                "sha": sha,
                "complete": end == len(source),
                "truncated": end < len(source),
                "cache_hit": offset > 0,
            }

        result = await read_complete_github_file(
            execute_tool, 123, {"repository": "owner/repo", "path": "large.txt", "max_chars": 1000}, None
        )

        self.assertTrue(result["complete"])
        self.assertEqual(result["content"], source)
        self.assertEqual(result["chunks_read"], 3)
        self.assertEqual([call["_cache_continuation"] for call in calls], [False, True, True])
        self.assertEqual([call["offset"] for call in calls], [0, 1000, 2000])
        self.assertEqual(len(calls), 3)


    async def test_resume_crosses_per_attempt_chunk_cap_without_resetting_cumulative_count(self):
        source = "R" * 129_000
        sha = git_blob_sha(source)
        checkpoint = None
        calls_first = 0

        async def execute_first(user_id, tool_name, args, session):
            nonlocal calls_first
            calls_first += 1
            offset = args["offset"]
            end = min(len(source), offset + 1000)
            return {
                "content": source[offset:end], "offset": offset,
                "next_offset": end if end < len(source) else None,
                "total_chars": len(source), "size_bytes": len(source.encode("utf-8")),
                "sha": sha, "complete": end == len(source), "truncated": end < len(source),
            }

        async def capture_progress(progress):
            nonlocal checkpoint
            prefix_end = progress["next_offset"] if progress["next_offset"] is not None else len(source)
            checkpoint = {
                "content": source[:prefix_end], "repository": "owner/repo", "path": "big.txt",
                "ref": None, "offset": prefix_end, "total_chars": len(source),
                "size_bytes": len(source.encode("utf-8")), "sha": sha,
                "chunks_read": progress["chunks_read"],
            }

        with self.assertRaisesRegex(RuntimeError, "per sesi"):
            await read_complete_github_file(
                execute_first, 123, {"repository": "owner/repo", "path": "big.txt", "max_chars": 1000},
                None, progress_callback=capture_progress,
            )

        self.assertEqual(calls_first, 128)
        self.assertIsNotNone(checkpoint)
        self.assertEqual(checkpoint["offset"], 128_000)
        self.assertEqual(checkpoint["chunks_read"], 128)

        calls_resume = []
        async def execute_resume(user_id, tool_name, args, session):
            calls_resume.append(dict(args))
            offset = args["offset"]
            end = min(len(source), offset + 1000)
            return {
                "content": source[offset:end], "offset": offset,
                "next_offset": end if end < len(source) else None,
                "total_chars": len(source), "size_bytes": len(source.encode("utf-8")),
                "sha": sha, "complete": end == len(source), "truncated": end < len(source),
            }

        result = await read_complete_github_file(
            execute_resume, 123, {"repository": "owner/repo", "path": "big.txt", "max_chars": 1000},
            None, resume_state=checkpoint,
        )
        self.assertTrue(result["complete"])
        self.assertEqual(result["content"], source)
        self.assertEqual(result["chunks_read"], 129)
        self.assertEqual(len(calls_resume), 1)
        self.assertEqual(calls_resume[0]["offset"], 128_000)

    async def test_single_chunk_read_has_no_continuation_overhead(self):
        source = "small file"
        calls = []

        async def execute_tool(user_id, tool_name, args, session):
            calls.append(args)
            return {
                "content": source, "offset": 0, "next_offset": None,
                "total_chars": len(source), "size_bytes": len(source.encode()),
                "sha": git_blob_sha(source), "complete": True, "truncated": False,
            }

        result = await read_complete_github_file(
            execute_tool, 123, {"repository": "owner/repo", "path": "small.txt"}, None
        )
        self.assertEqual(result["content"], source)
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0]["_cache_continuation"])

    async def test_unicode_integrity_uses_utf8_byte_size_not_character_count(self):
        source = "Lampung 🏝️ café 漢字"
        async def execute_tool(user_id, tool_name, args, session):
            return {
                "content": source, "offset": 0, "next_offset": None,
                "total_chars": len(source), "size_bytes": len(source.encode("utf-8")),
                "sha": git_blob_sha(source), "complete": True, "truncated": False,
            }

        result = await read_complete_github_file(
            execute_tool, 123, {"repository": "owner/repo", "path": "unicode.txt"}, None
        )
        self.assertEqual(result["content"], source)
        self.assertGreater(result["size_bytes"], result["total_chars"])

    async def test_offset_gap_fails_closed(self):
        source = "X" * 1500
        async def execute_tool(user_id, tool_name, args, session):
            offset = args["offset"]
            end = min(len(source), offset + 1000)
            part = source[offset:end]
            return {
                "content": part, "offset": offset,
                "next_offset": end + 1 if end < len(source) else None,
                "total_chars": len(source), "size_bytes": len(source),
                "sha": git_blob_sha(source), "complete": end == len(source),
                "truncated": end < len(source),
            }

        with self.assertRaisesRegex(RuntimeError, "Panjang potongan"):
            await read_complete_github_file(
                execute_tool, 123, {"repository": "owner/repo", "path": "gap.txt", "max_chars": 1000}, None
            )

    async def test_context_budget_defers_before_fetching_followup_chunks(self):
        source = "Y" * 2500
        calls = 0
        async def execute_tool(user_id, tool_name, args, session):
            nonlocal calls
            calls += 1
            return {
                "content": source[:1000], "offset": 0, "next_offset": 1000,
                "total_chars": len(source), "size_bytes": len(source),
                "sha": git_blob_sha(source), "complete": False, "truncated": True,
            }

        with self.assertRaises(GitHubReadContextBudgetExceeded):
            await read_complete_github_file(
                execute_tool, 123, {"repository": "owner/repo", "path": "over-budget.txt", "max_chars": 1000},
                None, max_total_chars=2000,
            )
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()
