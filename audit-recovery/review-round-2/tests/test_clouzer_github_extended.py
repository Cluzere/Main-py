import ast
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_github_app as app
import clouzer_github_extended as ext
import clouzer_github_read as ghread


class FakeContent:
    def __init__(self, raw):
        self.raw = raw
    async def read(self, limit):
        return self.raw
    async def iter_chunked(self, chunk_size):
        for offset in range(0, len(self.raw), chunk_size):
            yield self.raw[offset:offset + chunk_size]


class FakeResponse:
    def __init__(self, status=200, payload=None, raw=None, headers=None, url="https://api.github.com/"):
        self.status = status
        self.headers = {"Content-Type": "application/json", "X-GitHub-Request-Id": "TEST-REQ", **(headers or {})}
        self.url = url
        self.content = FakeContent(raw if raw is not None else json.dumps(payload or {}).encode())
    async def read(self):
        return self.content.raw


class PartialStreamContent:
    """A single read is partial, but iter_chunked yields the complete body to EOF."""
    def __init__(self, raw):
        self.raw = raw
        self.read_calls = 0
        self.iter_calls = 0
        self.yielded = 0
    async def read(self, limit):
        self.read_calls += 1
        return self.raw[:min(limit, 8192)]
    async def iter_chunked(self, chunk_size):
        self.iter_calls += 1
        for offset in range(0, len(self.raw), min(chunk_size, 4096)):
            self.yielded += 1
            yield self.raw[offset:offset + min(chunk_size, 4096)]


class PartialBodyResponse(FakeResponse):
    def __init__(self, raw):
        super().__init__(raw=raw)
        self.content = PartialStreamContent(raw)
        self.read_called = False
    async def read(self):
        self.read_called = True
        return self.content.raw


class FakeContext:
    def __init__(self, response):
        self.response = response
    async def __aenter__(self):
        return self.response
    async def __aexit__(self, *args):
        return False


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []
    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return FakeContext(self.response)
    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return FakeContext(self.response)
    def patch(self, url, **kwargs):
        self.calls.append(("PATCH", url, kwargs))
        return FakeContext(self.response)
    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        return FakeContext(self.response)
    def delete(self, url, **kwargs):
        self.calls.append(("DELETE", url, kwargs))
        return FakeContext(self.response)

class SequencedFakeSession(FakeSession):
    """Return a distinct response for each paginated request."""
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected extra GitHub page request")
        return FakeContext(self.responses.pop(0))


def git_blob_sha(raw: bytes) -> str:
    import hashlib
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + bytes([0]) + raw, usedforsecurity=False).hexdigest()


class ExtendedGitHubTests(unittest.IsolatedAsyncioTestCase):
    async def test_reader_resume_uses_last_persisted_chunk_without_refetching_prefix(self):
        import hashlib

        source = ("0123456789" * 450).encode("utf-8")
        text_source = source.decode("utf-8")
        expected_sha = git_blob_sha(source)
        first_calls = []
        saved = None

        async def interrupted_execute(user_id, tool_name, args, session):
            first_calls.append(dict(args))
            offset = args["offset"]
            if offset >= 2000:
                raise RuntimeError("controlled interruption after two chunks")
            chunk = text_source[offset:offset + 1000]
            next_offset = offset + len(chunk)
            return {
                "content": chunk, "offset": offset, "total_chars": len(text_source),
                "next_offset": next_offset, "sha": expected_sha, "size_bytes": len(source),
                "complete": False, "truncated": True,
            }

        async def persist_progress(progress):
            nonlocal saved
            prefix = (saved or {}).get("content", "")
            self.assertEqual(len(prefix), progress["offset"])
            saved = {
                "content": prefix + progress["chunk_content"],
                "repository": progress["repository"],
                "path": progress["path"],
                "ref": None,
                "offset": progress["offset"] + len(progress["chunk_content"]),
                "total_chars": progress["total_chars"],
                "size_bytes": progress["size_bytes"],
                "sha": progress["sha"],
                "chunks_read": progress["chunks_read"],
            }

        with self.assertRaisesRegex(RuntimeError, "controlled interruption"):
            await ghread.read_complete_github_file(
                interrupted_execute, 1,
                {"repository": "owner/repo", "path": "large.txt", "max_chars": 1000},
                object(), progress_callback=persist_progress,
            )

        self.assertEqual([call["offset"] for call in first_calls], [0, 1000, 2000])
        self.assertEqual(saved["offset"], 2000)
        self.assertEqual(saved["content"], text_source[:2000])

        resumed_calls = []
        async def resumed_execute(user_id, tool_name, args, session):
            resumed_calls.append(dict(args))
            offset = args["offset"]
            chunk = text_source[offset:offset + 1000]
            next_offset = offset + len(chunk)
            complete = next_offset == len(text_source)
            return {
                "content": chunk, "offset": offset, "total_chars": len(text_source),
                "next_offset": None if complete else next_offset, "sha": expected_sha,
                "size_bytes": len(source), "complete": complete, "truncated": not complete,
            }

        final = await ghread.read_complete_github_file(
            resumed_execute, 1,
            {"repository": "owner/repo", "path": "large.txt", "max_chars": 1000},
            object(), resume_state=saved,
        )
        self.assertEqual([call["offset"] for call in resumed_calls], [2000, 3000, 4000])
        self.assertEqual(final["content"], text_source)
        self.assertEqual(final["chunks_read"], 5)
        self.assertEqual(final["sha"], expected_sha)
        self.assertEqual(final["offset"], 0)
        self.assertEqual(final["size_bytes"], len(source))
        self.assertTrue(final["complete"])
        self.assertFalse(final["truncated"])
        self.assertIsNone(final["next_offset"])

    def test_streaming_search_output_keeps_all_repositories_and_cursor_after_compaction(self):
        payload = {"success": True, "data": {
            "repositories": [
                {"full_name": f"owner/repo-{i}", "name": f"repo-{i}", "private": False,
                 "default_branch": "main", "description": "x" * 1200, "owner": "owner", "archived": False}
                for i in range(80)
            ],
            "count": 80, "scanned": 100, "next_token": "p2:o37", "has_more": True, "page": 1,
        }}
        raw = json.dumps(payload, ensure_ascii=False)
        self.assertGreater(len(raw), 30000)
        serialized = ghread.serialize_github_tool_output(
            "github_search_installed_repositories_streaming", raw, 30000
        )
        decoded = json.loads(serialized)
        data = decoded["data"]
        self.assertLessEqual(len(serialized), 30000)
        self.assertEqual(data["next_token"], "p2:o37")
        self.assertTrue(data["has_more"])
        self.assertEqual(data["count"], 80)
        self.assertFalse(data["repositories_truncated"])
        self.assertEqual(data["returned_count"], 80)
        self.assertEqual([item["full_name"] for item in data["repositories"]],
                         [f"owner/repo-{i}" for i in range(80)])
        self.assertTrue(all("description" not in item for item in data["repositories"]))

    def test_streaming_search_output_without_overflow_is_preserved(self):
        payload = {"success": True, "data": {"repositories": [], "count": 0,
                   "scanned": 0, "next_token": None, "has_more": False, "page": 1}}
        encoded = json.dumps(payload, ensure_ascii=False)
        decoded = json.loads(ghread.serialize_github_tool_output(
            "github_search_installed_repositories_streaming", encoded, 30000
        ))
        self.assertEqual(decoded, payload)

    def test_streaming_search_is_allowed_in_read_recovery_catalog(self):
        tools = [{"name": "github_search_installed_repositories_streaming"}, {"name": "github_create_branch"}]
        selected = ghread.select_github_read_recovery_tools(tools)
        self.assertEqual([tool["name"] for tool in selected], ["github_search_installed_repositories_streaming"])

    def test_large_github_file_reader_uses_300k_chunks(self):
        self.assertEqual(ghread.CHUNK_CHARS, 300_000)


    async def test_streaming_search_follows_exact_cursor_without_model_round_trip(self):
        pages = [
            {"repositories": [{"full_name": "owner/first", "name": "first"}],
             "count": 1, "scanned": 100, "next_token": "p1:o6", "has_more": True, "page": 1},
            {"repositories": [{"full_name": "owner/second", "name": "second"}],
             "count": 1, "scanned": 50, "next_token": None, "has_more": False, "page": 1},
        ]
        with patch.object(ext, "execute_extended_github_tool", new=AsyncMock(side_effect=pages)) as execute:
            result = await app.execute_github_tool(
                123, "github_search_installed_repositories_streaming",
                {"query": "Cluzere", "limit": 6}, object(),
            )
        self.assertEqual(execute.await_count, 2)
        second_args = execute.await_args_list[1].args[2]
        self.assertEqual(second_args["next_token"], "p1:o6")
        self.assertEqual(second_args["query"], "Cluzere")
        self.assertEqual(second_args["limit"], 6)
        self.assertEqual([x["full_name"] for x in result["repositories"]],
                         ["owner/first", "owner/second"])
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["scanned"], 150)
        self.assertIsNone(result["next_token"])
        self.assertFalse(result["has_more"])
        self.assertEqual(result["pages_fetched"], 2)
        self.assertEqual(result["continuation_mode"], "deterministic_orchestrator")

    async def test_streaming_search_stops_on_repeated_cursor(self):
        pages = [
            {"repositories": [], "scanned": 1, "next_token": "p1:o6", "has_more": True},
            {"repositories": [], "scanned": 1, "next_token": "p1:o6", "has_more": True},
        ]
        with patch.object(ext, "execute_extended_github_tool", new=AsyncMock(side_effect=pages)):
            with self.assertRaisesRegex(RuntimeError, "berulang"):
                await app.execute_github_tool(
                    123, "github_search_installed_repositories_streaming",
                    {"query": "Cluzere", "limit": 6}, object(),
                )

    def test_active_github_catalog_registers_one_optional_streaming_cursor(self):
        catalog = app.github_tools()
        matches = [tool for tool in catalog if tool.get("name") == "github_search_installed_repositories_streaming"]
        self.assertEqual(len(matches), 1)
        schema = matches[0]["parameters"]
        self.assertIn("next_token", schema["properties"])
        self.assertNotIn("next_token", schema["required"])

    def test_streaming_search_is_classified_as_github_read_fast_path(self):
        source_path = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = source_path.read_text(encoding="utf-8")
        self.assertIn('"github_search_installed_repositories_streaming" in github_tool_names_for_turn', source)
        self.assertIn('github_read_turn = True', source)

    def test_catalog_contains_repository_discovery_and_actions_ci_tools(self):
        tools = {tool["name"]: tool for tool in ext.extended_github_tools()}
        names = set(tools)
        self.assertEqual(tools["github_fetch"]["parameters"]["properties"]["max_bytes"]["minimum"], 0)
        self.assertEqual(tools["github_download_user_content"]["parameters"]["properties"]["max_bytes"]["minimum"], 0)
        self.assertEqual(tools["github_fetch"]["parameters"]["properties"]["max_bytes"]["maximum"], 4 * 1024 * 1024)
        self.assertIn("offset", tools["github_fetch"]["parameters"]["properties"])
        self.assertIn("max_chars", tools["github_fetch"]["parameters"]["properties"])
        self.assertIn("github_get_repository_tree", names)
        self.assertIn("github_list_directory", names)
        streaming = tools["github_search_installed_repositories_streaming"]
        self.assertIn("next_token", streaming["parameters"]["properties"])
        self.assertNotIn("next_token", streaming["parameters"]["required"])
        self.assertIn("github_dispatch_workflow", names)
        self.assertIn("github_list_workflow_runs", names)
        self.assertIn("github_get_workflow_job_logs", names)
        self.assertIn("github_list_workflow_artifacts", names)

    def test_git_refs_preserve_branch_slashes_and_reject_path_traversal(self):
        self.assertEqual(ext._safe_segment("feature/read-write", "ref"), "feature/read-write")
        self.assertEqual(ext._safe_segment("feature/read-write", "branch"), "feature/read-write")
        with self.assertRaisesRegex(ValueError, "path tidak valid"):
            ext._safe_segment("docs/../README.md", "path")
        with self.assertRaisesRegex(ValueError, "ref tidak valid"):
            ext._safe_segment("feature/../main", "ref")

    def test_write_actions_are_separately_classified(self):
        self.assertEqual(ext.github_tool_permission("github_get_repository_tree"), "read")
        self.assertEqual(ext.github_tool_permission("github_list_pull_request_review_threads"), "read")
        self.assertNotIn("github_list_pull_request_review_threads", ext.WRITE_TOOLS)
        self.assertEqual(ext.github_tool_permission("github_dispatch_workflow"), "write")
        self.assertEqual(ext.github_tool_permission("github_merge_pull_request"), "write")

    def test_every_extended_operation_has_supported_permissions_and_complete_route_arguments(self):
        supported = {"actions", "checks", "contents", "deployments", "issues",
                     "pull_requests", "workflows", "administration", "statuses", "metadata"}
        for name, spec in ext.OPS.items():
            permissions, method, endpoint, required, optional, body_fields = spec
            with self.subTest(tool=name):
                self.assertTrue(set(permissions).issubset(supported))
                self.assertTrue(set(permissions.values()).issubset({"read", "write"}))
                accepted = set(required) | {item for item in optional if item}
                self.assertTrue(set(body_fields).issubset(accepted))
                placeholders = set(__import__("re").findall(r"\{([a-z_]+)\}", endpoint))
                self.assertTrue(placeholders.issubset(accepted))
                self.assertIn(method, {"GET", "POST", "PATCH", "PUT", "DELETE"})

    async def test_github_fetch_follows_only_scoped_actions_log_redirect_and_drops_auth(self):
        class SequencedSession:
            def __init__(self):
                self.responses = [
                    FakeResponse(
                        status=302,
                        raw=b"",
                        headers={"Location": "https://clouzer-test.blob.core.windows.net/logs/job.zip?sig=opaque"},
                    ),
                    FakeResponse(
                        status=200,
                        raw=("step 1 passed\\n" * 200).encode("utf-8"),
                        url="https://clouzer-test.blob.core.windows.net/logs/job.zip?sig=opaque",
                    ),
                ]
                self.calls = []
            def get(self, url, **kwargs):
                recorded_kwargs = dict(kwargs)
                recorded_kwargs["headers"] = dict(kwargs.get("headers") or {})
                self.calls.append((url, recorded_kwargs))
                return FakeContext(self.responses.pop(0))

        session = SequencedSession()
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123,
                "github_fetch",
                {"url": "https://api.github.com/repos/owner/repo/actions/jobs/123/logs",
                 "max_bytes": 256, "max_chars": 1000},
                session,
            )
        self.assertEqual(result["operation"], "github_get_workflow_job_logs")
        self.assertEqual(result["offset"], 0)
        self.assertEqual(result["returned_chars"], 1000)
        self.assertEqual(result["total_chars"], len("step 1 passed\\n" * 200))
        self.assertFalse(result["complete"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["next_offset"], 1000)
        self.assertTrue(result["source_complete"])
        self.assertEqual(result["source_bytes"], len(("step 1 passed\\n" * 200).encode("utf-8")))
        self.assertEqual(len(session.calls), 2)
        self.assertIn("Authorization", session.calls[0][1]["headers"])
        self.assertNotIn("Authorization", session.calls[1][1]["headers"])

    async def test_github_fetch_rejects_unscoped_redirects(self):
        class RedirectSession:
            def get(self, url, **kwargs):
                return FakeContext(FakeResponse(
                    status=302,
                    raw=b"",
                    headers={"Location": "https://attacker.example/collect"},
                ))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            with self.assertRaisesRegex(RuntimeError, "allowlist"):
                await ext.execute_extended_github_tool(
                    123,
                    "github_fetch",
                    {"url": "https://api.github.com/repos/owner/repo/contents/README.md"},
                    RedirectSession(),
                )

    async def test_tree_tool_uses_repository_tree_api_and_returns_entries(self):
        session = FakeSession(FakeResponse(payload={
            "sha": "a" * 40,
            "truncated": False,
            "tree": [{"path": "MASTER_MEMORY_PLUGIN.md", "type": "blob", "size": 1200, "sha": "b" * 40}]
        }))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_get_repository_tree",
                {"repository": "Cluzere/ChatGPT-Private-Memory", "ref": "main", "recursive": True},
                session,
            )
        self.assertEqual(result["entries"][0]["path"], "MASTER_MEMORY_PLUGIN.md")
        self.assertIn("/git/trees/main?recursive=1", session.calls[0][1])

    async def test_root_directory_listing_does_not_require_guessed_path(self):
        session = FakeSession(FakeResponse(payload=[
            {"name": "README.md", "path": "README.md", "type": "file", "size": 30, "sha": "c" * 40}
        ]))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_list_directory", {"repository": "owner/repo"}, session
            )
        self.assertEqual(result["entries"][0]["name"], "README.md")
        self.assertTrue(session.calls[0][1].endswith("/contents"))

    async def test_directory_listing_retries_one_http_200_non_json_body(self):
        class SequencedSession:
            def __init__(self):
                self.responses = [
                    FakeResponse(raw=b"<html>temporary gateway response</html>"),
                    FakeResponse(payload=[
                        {"name": "README.md", "path": "README.md", "type": "file",
                         "size": 30, "sha": "c" * 40}
                    ]),
                ]
                self.calls = []
            def get(self, url, **kwargs):
                self.calls.append(("GET", url, kwargs))
                return FakeContext(self.responses.pop(0))
        session = SequencedSession()
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")), \
             patch.object(ext.asyncio, "sleep", new=AsyncMock()):
            result = await ext.execute_extended_github_tool(
                123, "github_list_directory", {"repository": "owner/repo"}, session
            )
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(result["entries"][0]["name"], "README.md")

    async def test_issue_label_filters_are_serialized_for_github_rest(self):
        session = FakeSession(FakeResponse(payload=[
            {"number": 1, "title": "Bug", "labels": [{"name": "bug"}, {"name": "urgent"}]}
        ]))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_list_issues",
                {"repository": "owner/repo", "state": "open", "labels": ["bug", "urgent"]},
                session,
            )
        self.assertIn("labels=bug%2Curgent", session.calls[0][1])
        self.assertIn("state=open", session.calls[0][1])
        self.assertEqual(result["data"][0]["number"], 1)

    async def test_workflow_dispatch_posts_ref_and_inputs(self):
        session = FakeSession(FakeResponse(status=204, raw=b""))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_dispatch_workflow",
                {"repository": "owner/repo", "workflow_id": "android.yml", "ref": "main",
                 "inputs": {"build_type": "release"}},
                session,
            )
        method, url, kwargs = session.calls[0]
        self.assertEqual(method, "POST")
        self.assertTrue(url.endswith("/actions/workflows/android.yml/dispatches"))
        self.assertEqual(kwargs["json"], {"ref": "main", "inputs": {"build_type": "release"}})
        self.assertTrue(result["success"])

    async def test_extended_token_requests_only_the_selected_permission_profile(self):
        with patch.object(app, "github_installation_info", new=AsyncMock(return_value={"installation_id": 99})), \
             patch.object(app, "_mint_installation_token", new=AsyncMock(return_value="profile-token")) as mint:
            result = await app._installation_token_with_permissions(
                123, object(), {"actions": "write", "contents": "read"}
            )
        self.assertEqual(result, "profile-token")
        self.assertEqual(mint.await_args.kwargs["contents_permission"], "read")
        self.assertEqual(mint.await_args.kwargs["extra_permissions"]["actions"], "write")


    def test_workflow_argument_schemas_support_filenames_and_integer_timeout(self):
        tools = {tool["name"]: tool for tool in ext.extended_github_tools()}
        workflow_id = tools["github_dispatch_workflow"]["parameters"]["properties"]["workflow_id"]
        timeout = tools["github_wait_for_workflow_run"]["parameters"]["properties"]["timeout_seconds"]
        self.assertEqual(workflow_id["type"], "string")
        self.assertEqual(timeout["type"], "integer")
        self.assertEqual(timeout["minimum"], 15)
        self.assertEqual(timeout["maximum"], 300)

    async def test_installation_token_accepts_implicit_metadata_read_permission(self):
        class TokenResponse:
            status = 201
            async def json(self, content_type=None):
                return {
                    "token": "scoped-token",
                    "permissions": {"contents": "read", "metadata": "read", "actions": "write"},
                }
        class TokenContext:
            async def __aenter__(self): return TokenResponse()
            async def __aexit__(self, *args): return False
        class TokenSession:
            def __init__(self): self.request = None
            def post(self, url, **kwargs):
                self.request = (url, kwargs)
                return TokenContext()
        session = TokenSession()
        with patch.object(app, "_jwt", return_value="app-jwt"):
            token = await app._mint_installation_token(
                99, session, contents_permission="read",
                extra_permissions={"metadata": "read", "actions": "write"},
            )
        self.assertEqual(token, "scoped-token")
        self.assertEqual(session.request[1]["json"]["permissions"]["metadata"], "read")
        self.assertEqual(session.request[1]["json"]["permissions"]["actions"], "write")


    async def test_delete_workflow_file_requests_workflows_write(self):
        class SequencedSession:
            def __init__(self):
                self.calls = []
            def get(self, url, **kwargs):
                self.calls.append(("GET", url, kwargs))
                return FakeContext(FakeResponse(payload={"default_branch": "main"}))
            def delete(self, url, **kwargs):
                self.calls.append(("DELETE", url, kwargs))
                return FakeContext(FakeResponse(status=200, payload={"commit": {"sha": "d" * 40}}))
        session = SequencedSession()
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")) as mint:
            result = await ext.execute_extended_github_tool(
                123, "github_delete_file",
                {"repository": "owner/repo", "path": ".github/workflows/ci.yml",
                 "sha": "a" * 40, "message": "Remove workflow", "branch": "work"},
                session,
            )
        self.assertEqual(mint.await_args.args[2]["contents"], "write")
        self.assertEqual(mint.await_args.args[2]["workflows"], "write")
        self.assertEqual(session.calls[-1][0], "DELETE")
        self.assertEqual(result["operation"], "github_delete_file")

    async def test_delete_file_cannot_target_default_branch(self):
        class DefaultBranchSession:
            def __init__(self):
                self.delete_called = False
            def get(self, url, **kwargs):
                return FakeContext(FakeResponse(payload={"default_branch": "main"}))
            def delete(self, url, **kwargs):
                self.delete_called = True
                raise AssertionError("DELETE must not be called for the default branch")
        session = DefaultBranchSession()
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            with self.assertRaisesRegex(ValueError, "default repository"):
                await ext.execute_extended_github_tool(
                    123, "github_delete_file",
                    {"repository": "owner/repo", "path": "README.md",
                     "sha": "a" * 40, "message": "Remove file", "branch": "main"},
                    session,
                )
        self.assertFalse(session.delete_called)

    async def test_delete_branch_cannot_target_default_branch(self):
        class DefaultBranchSession:
            def __init__(self):
                self.delete_called = False
            def get(self, url, **kwargs):
                return FakeContext(FakeResponse(payload={"default_branch": "main"}))
            def delete(self, url, **kwargs):
                self.delete_called = True
                raise AssertionError("DELETE must not be called for the default branch")
        session = DefaultBranchSession()
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            with self.assertRaisesRegex(ValueError, "default repository"):
                await ext.execute_extended_github_tool(
                    123, "github_delete_branch",
                    {"repository": "owner/repo", "branch": "main"},
                    session,
                )
        self.assertFalse(session.delete_called)


    async def test_workflow_job_logs_accept_archives_larger_than_one_megabyte_and_page_from_start(self):
        import io
        import os
        import zipfile
        archive_buffer = io.BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("job.txt", os.urandom(1_200_000))
        class LogResponse:
            status = 200
            headers = {"Content-Type": "application/zip", "X-GitHub-Request-Id": "LOG-REQ"}
            def __init__(self, raw): self.content = FakeContent(raw)
        class LogSession:
            def __init__(self): self.calls = []
            def get(self, url, **kwargs):
                self.calls.append(url)
                return FakeContext(LogResponse(archive_buffer.getvalue()))
        session = LogSession()
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_get_workflow_job_logs",
                {"repository": "owner/repo", "job_id": 321}, session,
            )
            second = await ext.execute_extended_github_tool(
                123, "github_get_workflow_job_logs",
                {"repository": "owner/repo", "job_id": 321, "offset": result["next_offset"]}, session,
            )
        self.assertTrue(result["truncated"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["offset"], 0)
        self.assertEqual(len(result["logs"]), 25000)
        self.assertGreater(result["total_chars"], 25000)
        self.assertEqual(second["offset"], result["next_offset"])
        self.assertTrue(second["logs"])
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0].endswith("/actions/jobs/321/logs"))


    async def test_github_read_file_consumes_complete_http_body_before_json_parse(self):
        import base64
        file_content = ("MASTER MEMORY CONTENT LINE\\n" * 3000).encode("utf-8")
        contents_payload = {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(file_content).decode("ascii"),
            "sha": git_blob_sha(file_content),
        }
        raw = json.dumps(contents_payload).encode("utf-8")
        response = PartialBodyResponse(raw)
        session = FakeSession(response)
        with (
            patch.object(app, "_installation_token", new=AsyncMock(return_value="token")),
            patch.object(app, "_headers", return_value={}),
        ):
            result = await app.execute_github_tool(
                123, "github_read_file",
                {"repository": "Cluzere/ChatGPT-Private-Memory",
                 "path": "MASTER_MEMORY_PLUGIN.md", "ref": "main", "max_chars": 12000},
                session,
            )
        self.assertEqual(response.content.iter_calls, 1)
        self.assertGreater(response.content.yielded, 1)
        self.assertEqual(response.content.read_calls, 0)
        self.assertEqual(result["total_chars"], len(file_content.decode("utf-8")))
        self.assertEqual(result["content"], file_content.decode("utf-8")[:12000])
        self.assertFalse(result["complete"])
        self.assertEqual(result["next_offset"], 12000)

    async def test_github_read_file_blob_fallback_consumes_complete_http_body(self):
        import base64
        file_content = ("BLOB MASTER MEMORY CONTENT\\n" * 3000).encode("utf-8")
        file_response = FakeResponse(payload={
            "type": "file", "encoding": "none", "content": "",
            "sha": git_blob_sha(file_content),
        })
        blob_payload = {
            "encoding": "base64",
            "content": base64.b64encode(file_content).decode("ascii"),
        }
        blob_response = PartialBodyResponse(json.dumps(blob_payload).encode("utf-8"))
        class SequencedSession:
            def __init__(self): self.responses = [file_response, blob_response]
            def get(self, url, **kwargs): return FakeContext(self.responses.pop(0))
        session = SequencedSession()
        with (
            patch.object(app, "_installation_token", new=AsyncMock(return_value="token")),
            patch.object(app, "_headers", return_value={}),
        ):
            result = await app.execute_github_tool(
                123, "github_read_file",
                {"repository": "Cluzere/ChatGPT-Private-Memory",
                 "path": "MEMORY_MASTER.md", "ref": "main", "max_chars": 12000},
                session,
            )
        self.assertEqual(blob_response.content.iter_calls, 1)
        self.assertGreater(blob_response.content.yielded, 1)
        self.assertEqual(blob_response.content.read_calls, 0)
        self.assertEqual(result["total_chars"], len(file_content.decode("utf-8")))
        self.assertEqual(result["content"], file_content.decode("utf-8")[:12000])

    async def test_large_master_memory_file_is_read_in_complete_chunks(self):
        import base64
        content = ("MASTER MEMORY LINE\\n" * 16000).encode("utf-8")
        payload = {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(content).decode("ascii"),
            "sha": git_blob_sha(content),
        }
        session = FakeSession(FakeResponse(payload=payload))
        with (
            patch.object(app, "_installation_token", new=AsyncMock(return_value="token")),
            patch.object(app, "_headers", return_value={}),
        ):
            first = await app.execute_github_tool(
                123, "github_read_file",
                {"repository": "Cluzere/ChatGPT-Private-Memory", "path": "MASTER_MEMORY_CLASHER_AI.md", "ref": "main"},
                session,
            )
            second = await app.execute_github_tool(
                123, "github_read_file",
                {"repository": "Cluzere/ChatGPT-Private-Memory", "path": "MASTER_MEMORY_CLASHER_AI.md",
                 "ref": "main", "offset": first["next_offset"]},
                session,
            )
        self.assertGreater(first["size_bytes"], 256 * 1024)
        self.assertFalse(first["complete"])
        self.assertEqual(first["offset"], 0)
        self.assertIsNotNone(first["next_offset"])
        self.assertEqual(second["offset"], first["next_offset"])
        self.assertTrue(second["content"])
        self.assertEqual(first["sha"], git_blob_sha(content))

    def test_runtime_keeps_github_tools_enabled_for_multi_step_continuation(self):
        source_path = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = source_path.read_text(encoding="utf-8")
        routing_anchor = source.index("STATUS INTEGRASI GITHUB")
        start = source.index("                if github_calls:", routing_anchor)
        end = source.index("                unsupported_calls = ", start)
        block = source[start:end]
        self.assertIn("while (pending_github_calls", block)
        self.assertIn("github_round < MAX_GITHUB_ORCHESTRATION_ROUNDS", block)
        self.assertIn("github_total_calls < MAX_GITHUB_ORCHESTRATION_CALLS", block)
        self.assertIn('MAX_GITHUB_ORCHESTRATION_ROUNDS", 128, minimum=128, maximum=128', source)
        self.assertIn('MAX_GITHUB_ORCHESTRATION_CALLS", 512, minimum=512, maximum=512', source)
        self.assertIn("allow_tools=True", block)
        self.assertIn("additional_tools=turn_plugin_tools", block)
        self.assertIn("extra_input=github_history", block)
        self.assertIn("next_offset", source[source.index("STATUS INTEGRASI GITHUB"):start])

    def test_github_read_orchestration_scopes_requested_files_to_latest_user_turn(self):
        source_path = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = source_path.read_text(encoding="utf-8")
        self.assertIn("github_read_request_metadata(", source)
        self.assertIn("latest_user_message = next(", source)
        self.assertIn("for message in reversed(payload_messages)", source)
        self.assertIn('message.get("role") == "user"', source)
        self.assertIn('github_user_request_text = str(latest_user_message.get("content") or "")', source)
        self.assertIn("requested_file_paths", source)

    def test_github_routing_state_is_initialized_before_pptx_fast_path(self):
        source_path = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = source_path.read_text(encoding="utf-8")
        init_at = source.index("turn_plugin_tools = []")
        pptx_at = source.index("if pptx_visual_followup and existing_pptx_bytes:")
        self.assertLess(init_at, pptx_at)

    def test_runtime_recovers_when_model_skips_github_tool_calls(self):
        source_path = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = source_path.read_text(encoding="utf-8")
        self.assertIn("select_github_read_recovery_tools(turn_plugin_tools)", source)
        self.assertIn("if github_read_intent and turn_plugin_tools and not github_calls:", source)
        self.assertIn("github_read_tool_choice(", source)
        self.assertIn("github_user_request_text, requested_file_paths", source)
        self.assertIn('"github_read_file_segment"', source)
        self.assertIn('"github_read_file"', source)
        self.assertIn("plugin_tools_only=True", source)
        self.assertIn('tool_choice="auto"', source)
        self.assertIn("GITHUB-READ-ROUTING", source)
        self.assertIn("if github_read_intent and not turn_plugin_tools:", source)
        self.assertIn("if not requested_file_paths and not github_read_completed_paths and not github_read_selected_paths and not github_read_deferred_paths:", source)
        self.assertIn("Rangkuman ditahan agar tidak mengarang isi file.", source)
        self.assertIn("status_reasons = {", source)

    def test_runtime_can_force_github_read_file_after_discovery(self):
        source_path = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = source_path.read_text(encoding="utf-8")
        self.assertIn("tool_choice: str | dict | None = None", source)
        self.assertIn("plugin_tools_only: bool = False", source)
        self.assertIn('"tools": list(additional_tools or []) if plugin_tools_only', source)
        self.assertIn('"required" if plugin_tools_only else "auto"', source)
        self.assertIn("github_read_tool_choice(", source)
        self.assertIn("github_user_request_text,", source)
        self.assertIn("requested_file_paths,", source)
        self.assertNotIn("requested_file_paths or github_requested_paths", source)
        self.assertIn("github_requested_file_matches(requested_path, actual_path)", source)
        self.assertIn("explicit_requested_paths", source)
        self.assertIn("github_discovery_seen or explicit_requested_paths", source)
        self.assertIn('result.get("complete") is True', source)


    def test_runtime_supports_segment_reads_after_full_read_budget(self):
        source_path = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = source_path.read_text(encoding="utf-8")
        self.assertIn('"github_read_file_segment"', source)
        self.assertIn("github_read_context_chars += read_content_chars", source)
        self.assertIn("Jika pengguna meminta fungsi, method, class, baris, atau bagian tertentu, gunakan github_read_file_segment", source)

    def test_responses_impl_accepts_plugin_tools_only_forwarded_by_wrapper(self):
        source_path = Path(__file__).resolve().parents[1] / "revisi_audit_final_main.py"
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        methods = {
            node.name: node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        wrapper = methods["run_responses_ai"]
        implementation = methods["_run_responses_ai_impl"]
        implementation_parameters = {
            arg.arg for arg in implementation.args.args + implementation.args.kwonlyargs
        }
        self.assertIn("plugin_tools_only", implementation_parameters)
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_run_responses_ai_impl"
            and any(keyword.arg == "plugin_tools_only" for keyword in node.keywords)
            for node in ast.walk(wrapper)
        ))
        self.assertTrue(any(
            isinstance(node, ast.Name)
            and node.id == "plugin_tools_only"
            and isinstance(node.ctx, ast.Load)
            for node in ast.walk(implementation)
        ))

    async def test_github_read_file_schema_exposes_chunk_controls(self):
        tool = next(x for x in app._base_github_tools() if x["name"] == "github_read_file")
        props = tool["parameters"]["properties"]
        self.assertIn("offset", props)
        self.assertIn("max_chars", props)
        self.assertEqual(props["max_chars"]["maximum"], 300000)
        self.assertIn("next_offset", tool["description"])

    async def test_segment_tool_schema_is_explicitly_partial_and_bounded(self):
        tool = next(x for x in app._base_github_tools() if x["name"] == "github_read_file_segment")
        props = tool["parameters"]["properties"]
        self.assertEqual(props["max_chars"]["maximum"], 25000)
        self.assertIn("offset", tool["parameters"]["required"])
        self.assertIn("bukan bukti seluruh file", tool["description"])

    async def test_read_file_accepts_automatic_300k_chunk_size(self):
        import base64
        content = ("x" * 150000).encode("utf-8")
        payload = {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(content).decode("ascii"),
            "sha": git_blob_sha(content),
        }
        session = FakeSession(FakeResponse(payload=payload))
        with (
            patch.object(app, "_installation_token", new=AsyncMock(return_value="token")),
            patch.object(app, "_headers", return_value={}),
        ):
            result = await app.execute_github_tool(
                123, "github_read_file",
                {"repository": "Cluzere/ChatGPT-Private-Memory", "path": "MASTER_MEMORY_CLASHER_AI.md",
                 "ref": "main", "max_chars": 300000},
                session,
            )
        self.assertTrue(result["complete"])
        self.assertEqual(result["content"], content.decode("utf-8"))
        self.assertIsNone(result["next_offset"])




    async def test_diff_and_patch_are_returned_as_verified_segments(self):
        raw = ("diff --git a/file.py b/file.py\\n" + "x" * 30000).encode("utf-8")
        session = FakeSession(FakeResponse(raw=raw))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            first = await ext.execute_extended_github_tool(
                123, "github_get_pr_diff",
                {"repository": "owner/repo", "number": 77, "max_chars": 12000}, session,
            )
            second = await ext.execute_extended_github_tool(
                123, "github_get_pr_diff",
                {"repository": "owner/repo", "number": 77, "offset": first["next_offset"], "max_chars": 12000}, session,
            )
        self.assertFalse(first["complete"])
        self.assertTrue(first["truncated"])
        self.assertEqual(first["offset"], 0)
        self.assertEqual(len(first["diff"]), 12000)
        self.assertEqual(second["offset"], first["next_offset"])
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(first["content_sha256"], second["content_sha256"])

    async def test_pr_diff_reads_all_stream_chunks_before_marking_source_complete(self):
        raw = ("diff --git a/file.py b/file.py\\n" + "line-contents\\n" * 2500).encode("utf-8")
        response = FakeResponse(raw=raw)
        response.headers["Content-Length"] = str(len(raw))
        session = FakeSession(response)
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            first = await ext.execute_extended_github_tool(
                123, "github_get_pr_diff",
                {"repository": "owner/repo", "number": 78, "max_chars": 5000}, session,
            )
        self.assertEqual(first["source_bytes"], len(raw))
        self.assertTrue(first["source_complete"])
        self.assertEqual(first["total_chars"], len(raw.decode("utf-8")))
        self.assertEqual(first["diff"], raw.decode("utf-8")[:5000])

    async def test_pr_diff_rejects_content_length_mismatch_instead_of_false_complete(self):
        raw = ("diff --git a/file.py b/file.py\\n" + "complete-source\\n" * 900).encode("utf-8")
        response = FakeResponse(raw=raw)
        response.headers["Content-Length"] = str(len(raw) + 10)
        session = FakeSession(response)
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            with self.assertRaisesRegex(RuntimeError, "tidak lengkap"):
                await ext.execute_extended_github_tool(
                    123, "github_get_pr_diff",
                    {"repository": "owner/repo", "number": 79, "max_chars": 5000}, session,
                )

    async def test_streaming_repository_search_continues_within_a_page(self):
        items = [
            {"full_name": f"owner/repo-{i}", "name": f"repo-{i}", "owner": {"login": "owner"}}
            for i in range(3)
        ]
        session = FakeSession(FakeResponse(payload={"repositories": items, "total_count": 3}))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            first = await ext.execute_extended_github_tool(
                123, "github_search_installed_repositories_streaming", {"limit": 1}, session,
            )
            second = await ext.execute_extended_github_tool(
                123, "github_search_installed_repositories_streaming",
                {"limit": 1, "next_token": first["next_token"]}, session,
            )
            third = await ext.execute_extended_github_tool(
                123, "github_search_installed_repositories_streaming",
                {"limit": 1, "next_token": second["next_token"]}, session,
            )
        self.assertEqual(first["repositories"][0]["full_name"], "owner/repo-0")
        self.assertEqual(first["next_token"], "p1:o1")
        self.assertEqual(second["repositories"][0]["full_name"], "owner/repo-1")
        self.assertEqual(second["next_token"], "p1:o2")
        self.assertEqual(third["repositories"][0]["full_name"], "owner/repo-2")
        self.assertIsNone(third["next_token"])

    async def test_streaming_repository_search_crosses_page_boundary(self):
        page_one_items = [
            {"full_name": f"owner/repo-{i}", "name": f"repo-{i}", "owner": {"login": "owner"}}
            for i in range(100)
        ]
        page_two_items = [
            {"full_name": "owner/repo-100", "name": "repo-100", "owner": {"login": "owner"}}
        ]
        session = SequencedFakeSession([
            FakeResponse(payload={"total_count": 101, "repositories": page_one_items},
                         headers={"Link": '<https://api.github.com/installation/repositories?page=2>; rel="next"'}),
            FakeResponse(payload={"total_count": 101, "repositories": page_two_items}),
        ])
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            first = await ext.execute_extended_github_tool(
                123, "github_search_installed_repositories_streaming", {"limit": 100}, session,
            )
            second = await ext.execute_extended_github_tool(
                123, "github_search_installed_repositories_streaming",
                {"limit": 100, "next_token": first["next_token"]}, session,
            )
        self.assertEqual(first["count"], 100)
        self.assertEqual(first["next_token"], "p2:o0")
        self.assertEqual(second["repositories"][0]["full_name"], "owner/repo-100")
        self.assertIsNone(second["next_token"])
        self.assertFalse(second["has_more"])
        self.assertIn("page=1", session.calls[0][1])
        self.assertIn("page=2", session.calls[1][1])
        self.assertEqual(session.responses, [])

    async def test_streaming_repository_search_exact_full_final_page_is_eof(self):
        items = [
            {"full_name": f"owner/repo-{i}", "name": f"repo-{i}", "owner": {"login": "owner"}}
            for i in range(100)
        ]
        session = FakeSession(FakeResponse(payload={"total_count": 100, "repositories": items}))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_search_installed_repositories_streaming", {"limit": 100}, session,
            )
        self.assertEqual(result["count"], 100)
        self.assertIsNone(result["next_token"])
        self.assertFalse(result["has_more"])
        self.assertEqual(len(session.calls), 1)

    async def test_streaming_repository_search_rejects_empty_and_malformed_tokens(self):
        invalid_tokens = ["", " ", "garbage", "p0:o0", "p1:o100", "p1:o-1", "999999999999999999999999"]
        for token in invalid_tokens:
            with self.subTest(token=token):
                session = FakeSession(FakeResponse(payload={"repositories": []}))
                with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
                    with self.assertRaisesRegex(ValueError, "next_token repository tidak valid"):
                        await ext.execute_extended_github_tool(
                            123, "github_search_installed_repositories_streaming",
                            {"limit": 1, "next_token": token}, session,
                        )
                self.assertEqual(session.calls, [])

    async def test_streaming_repository_search_accepts_null_token_as_first_page(self):
        item = {"full_name": "owner/repo", "name": "repo", "owner": {"login": "owner"}}
        session = FakeSession(FakeResponse(payload={"total_count": 1, "repositories": [item]}))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_search_installed_repositories_streaming",
                {"limit": 1, "next_token": None}, session,
            )
        self.assertEqual(result["repositories"][0]["full_name"], "owner/repo")
        self.assertIsNone(result["next_token"])

    def test_streaming_repository_search_schema_documents_opaque_cursor(self):
        tool = {item["name"]: item for item in ext.extended_github_tools()}[
            "github_search_installed_repositories_streaming"
        ]
        token_schema = tool["parameters"]["properties"]["next_token"]
        self.assertEqual(token_schema["minLength"], 1)
        self.assertEqual(token_schema["maxLength"], 64)
        self.assertIn("persis seperti yang dikembalikan tool", tool["description"])

    async def test_search_branches_uses_repository_branches_endpoint(self):
        session = FakeSession(FakeResponse(payload=[
            {"name": "main", "protected": True, "commit": {"sha": "a" * 40}},
            {"name": "fix/parser", "protected": False, "commit": {"sha": "b" * 40}},
            {"name": "feature/ui", "protected": False, "commit": {"sha": "c" * 40}},
        ]))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_search_branches",
                {"repository": "owner/repo", "query": "fix"}, session,
            )
        self.assertIn("/repos/owner/repo/branches?", session.calls[0][1])
        self.assertNotIn("/search/branches", session.calls[0][1])
        self.assertEqual([item["name"] for item in result["branches"]], ["fix/parser"])

    async def test_nonrecursive_tree_omits_recursive_parameter(self):
        session = FakeSession(FakeResponse(payload={
            "sha": "a" * 40, "truncated": False,
            "tree": [{"path": "README.md", "type": "blob", "sha": "b" * 40}],
        }))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            await ext.execute_extended_github_tool(
                123, "github_get_repository_tree",
                {"repository": "owner/repo", "ref": "main", "recursive": False}, session,
            )
        self.assertTrue(session.calls[0][1].endswith("/git/trees/main"))
        self.assertNotIn("recursive=0", session.calls[0][1])

    async def test_workflow_runs_expose_total_count_and_returned_count_mismatch(self):
        session = FakeSession(FakeResponse(payload={"total_count": 4, "workflow_runs": []}))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_list_workflow_runs",
                {"repository": "owner/repo", "status": "in_progress", "page": 1, "per_page": 30}, session,
            )
        self.assertEqual(result["total_count"], 4)
        self.assertEqual(result["returned_count"], 0)
        self.assertTrue(result["count_mismatch"])

    def test_diff_and_log_tool_schemas_advertise_chunk_controls(self):
        tools = {tool["name"]: tool for tool in ext.extended_github_tools()}
        for name in ("github_get_pr_diff", "github_fetch_pr_patch", "github_get_workflow_job_logs"):
            properties = tools[name]["parameters"]["properties"]
            self.assertEqual(properties["offset"]["minimum"], 0)
            self.assertEqual(properties["max_chars"]["maximum"], 25000)
            self.assertIn("next_offset", tools[name]["description"])




    def test_github_json_parser_accepts_utf8_bom_and_reports_structured_json(self):
        response = FakeResponse(payload={"ignored": True})
        parsed = app._parse_github_json(bytes((0xEF, 0xBB, 0xBF)) + b'{"ok":true,"count":2}', response, "bom-test")
        self.assertEqual(parsed, {"ok": True, "count": 2})

    async def test_installation_repository_listing_accepts_bom_prefixed_json(self):
        raw = bytes((0xEF, 0xBB, 0xBF)) + json.dumps({
            "total_count": 1,
            "repositories": [{
                "full_name": "owner/repo", "name": "repo", "private": False,
                "default_branch": "main", "owner": {"login": "owner"},
            }],
        }).encode("utf-8")
        session = FakeSession(FakeResponse(raw=raw))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_list_repositories_by_installation", {}, session,
            )
        self.assertEqual(result["repositories"][0]["full_name"], "owner/repo")


    def test_canonical_base64_decoder_accepts_transport_whitespace(self):
        import base64
        raw = "café decoder whitespace".encode("utf-8")
        encoded = base64.b64encode(raw).decode("ascii")
        wrapped = " \t" + encoded[:4] + "\n" + encoded[4:8] + "\r\n" + encoded[8:] + " "
        decoded, text = ext._decode_canonical_base64_blob(wrapped)
        self.assertEqual(decoded, raw)
        self.assertEqual(text, raw.decode("utf-8"))

    def test_canonical_base64_decoder_rejects_illegal_characters(self):
        import base64
        encoded = base64.b64encode(b"valid payload").decode("ascii")
        with self.assertRaises(Exception):
            ext._decode_canonical_base64_blob(encoded[:5] + "!" + encoded[5:])

    def test_canonical_base64_decoder_rejects_invalid_utf8(self):
        import base64
        encoded = base64.b64encode(b"\xff\xfe").decode("ascii")
        with self.assertRaises(UnicodeDecodeError):
            ext._decode_canonical_base64_blob(encoded)

    async def test_combined_integrity_audit_runs_self_tests_and_canonical_blob_verification(self):
        import base64
        import hashlib
        content = "café-integrity-check".encode("utf-8")
        canonical_sha = hashlib.sha1(
            b"blob " + str(len(content)).encode("ascii") + b"\0" + content
        ).hexdigest()
        session = FakeSession(FakeResponse(payload={
            "type": "file", "encoding": "base64",
            "content": "\\n".join(base64.b64encode(content).decode("ascii")[i:i+8] for i in range(0, len(base64.b64encode(content).decode("ascii")), 8)),
            "sha": canonical_sha, "size": len(content),
        }))
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_audit_file_integrity",
                {"repository": "owner/repo", "path": "src/check.py", "ref": "audit"}, session,
            )
        self.assertTrue(result["canonical_verification"]["sha_match"])
        self.assertEqual(result["canonical_verification"]["computed_blob_sha"], canonical_sha)
        self.assertEqual(result["canonical_verification"]["byte_length"], len(content))
        self.assertEqual(result["self_tests_executed"], 10)
        self.assertEqual(result["self_tests_failed"], 0)
        self.assertTrue(result["all_passed"])
        self.assertEqual(result["mutations"], 0)
        self.assertEqual(len(session.calls), 1)

    def test_combined_integrity_audit_is_exposed_as_read_only_tool(self):
        tools = {tool["name"]: tool for tool in ext.extended_github_tools()}
        self.assertIn("github_audit_file_integrity", tools)
        self.assertEqual(ext.github_tool_permission("github_audit_file_integrity"), "read")
        self.assertIn("WAJIB gunakan tool ini", tools["github_audit_file_integrity"]["description"])



    async def test_integrity_verifier_reads_large_json_body_to_eof(self):
        import base64
        import hashlib

        source = b"# " + (b"stream-integrity-" * 1200) + b"\n"
        expected_sha = hashlib.sha1(
            b"blob " + str(len(source)).encode("ascii") + b"\0" + source
        ).hexdigest()
        payload = json.dumps({
            "type": "file", "encoding": "base64",
            "content": base64.b64encode(source).decode("ascii"),
            "sha": expected_sha, "size": len(source),
        }).encode("utf-8")

        class PartialChunkContent:
            def __init__(self, raw):
                self.raw = raw
                self.read_calls = 0
                self.iter_calls = 0
                self.yielded = 0
            async def read(self, limit):
                self.read_calls += 1
                return self.raw[:min(limit, 8192)]
            async def iter_chunked(self, chunk_size):
                self.iter_calls += 1
                for offset in range(0, len(self.raw), 4096):
                    self.yielded += 1
                    yield self.raw[offset:offset + 4096]

        response = FakeResponse(raw=payload)
        response.headers["Content-Length"] = str(len(payload))
        response.content = PartialChunkContent(payload)
        session = FakeSession(response)

        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_verify_file_integrity",
                {"repository": "owner/repo", "path": "src/large.py", "ref": "audit"}, session,
            )

        self.assertGreater(len(payload), 16 * 1024)
        self.assertEqual(response.content.read_calls, 0)
        self.assertEqual(response.content.iter_calls, 1)
        self.assertGreater(response.content.yielded, 1)
        self.assertTrue(result["complete"])
        self.assertTrue(result["sha_match"])
        self.assertEqual(result["expected_blob_sha"], expected_sha)
        self.assertEqual(result["computed_blob_sha"], expected_sha)
        self.assertEqual(result["byte_length"], len(source))



    async def test_generic_github_json_reads_stream_to_eof_before_parsing(self):
        payload = {"number": 77, "body": "complete-body-" * 3000}
        raw = json.dumps(payload).encode("utf-8")
        response = PartialBodyResponse(raw)
        session = FakeSession(response)
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_get_pull_request",
                {"repository": "owner/repo", "number": 77}, session,
            )
        self.assertEqual(result["data"]["body"], payload["body"])
        self.assertEqual(response.content.read_calls, 0)
        self.assertEqual(response.content.iter_calls, 1)
        self.assertGreater(response.content.yielded, 1)

    async def test_compressed_content_length_is_not_compared_to_decompressed_stream(self):
        import gzip
        decoded = b'{"complete":true,"body":"' + (b"x" * 12000) + b'"}'
        compressed = gzip.compress(decoded)

        class DecompressedContent:
            def __init__(self): self.iter_calls = 0
            async def iter_chunked(self, chunk_size):
                self.iter_calls += 1
                for offset in range(0, len(decoded), 1024):
                    yield decoded[offset:offset + 1024]

        response = FakeResponse(raw=decoded, headers={
            "Content-Encoding": "gzip",
            "Content-Length": str(len(compressed)),
        })
        response.content = DecompressedContent()
        raw = await ext._read_complete_response_body(response, 20000, "compressed-test")
        self.assertEqual(raw, decoded)
        self.assertEqual(response.content.iter_calls, 1)

    async def test_github_actions_cancel_rerun_and_lock_accept_real_http_statuses(self):
        cases = [
            ("github_cancel_workflow_run", {"repository": "owner/repo", "run_id": 101}, 202),
            ("github_rerun_workflow_run", {"repository": "owner/repo", "run_id": 102}, 201),
            ("github_lock_issue_conversation", {"repository": "owner/repo", "number": 103}, 204),
            ("github_rerun_failed_workflow_run", {"repository": "owner/repo", "run_id": 104}, 201),
            ("github_rerun_workflow_job", {"repository": "owner/repo", "job_id": 105}, 201),
        ]
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            for name, args, status in cases:
                with self.subTest(tool=name):
                    session = FakeSession(FakeResponse(status=status, raw=b""))
                    result = await ext.execute_extended_github_tool(123, name, args, session)
                    self.assertTrue(result["success"])
                    self.assertEqual(result["http_status"], status)

    async def test_direct_workflow_job_logs_redirect_is_allowlisted_and_auth_is_stripped(self):
        import io
        import zipfile
        log_text = "FULL WORKFLOW LOG\\n" * 1500
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("job.txt", log_text)
        raw_zip = buffer.getvalue()
        redirect = FakeResponse(status=302, raw=b"", headers={
            "Location": "https://productionresultssa30.blob.core.windows.net/logs/job.zip",
        })
        final = PartialBodyResponse(raw_zip)
        final.url = "https://productionresultssa30.blob.core.windows.net/logs/job.zip"

        class RedirectSession:
            def __init__(self): self.responses = [redirect, final]; self.calls = []
            def get(self, url, **kwargs):
                self.calls.append((url, {**kwargs, "headers": dict(kwargs.get("headers") or {})}))
                return FakeContext(self.responses.pop(0))

        session = RedirectSession()
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_get_workflow_job_logs",
                {"repository": "owner/repo", "job_id": 991, "max_chars": 25000}, session,
            )
        self.assertIn("FULL WORKFLOW LOG", result["logs"])
        self.assertTrue(result["source_complete"])
        self.assertEqual(final.content.read_calls, 0)
        self.assertEqual(final.content.iter_calls, 1)
        self.assertIn("Authorization", session.calls[0][1]["headers"])
        self.assertNotIn("Authorization", session.calls[1][1]["headers"])
        self.assertFalse(session.calls[0][1]["allow_redirects"])
        self.assertFalse(session.calls[1][1]["allow_redirects"])

    async def test_direct_artifact_download_redirect_is_allowlisted_and_auth_is_stripped(self):
        import io
        import zipfile
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("report.txt", "ARTIFACT CONTENT " * 1000)
        raw_zip = buffer.getvalue()
        redirect = FakeResponse(status=302, raw=b"", headers={
            "Location": "https://productionresultssa30.blob.core.windows.net/artifacts/build.zip",
        })
        final = PartialBodyResponse(raw_zip)
        final.url = "https://productionresultssa30.blob.core.windows.net/artifacts/build.zip"

        class RedirectSession:
            def __init__(self): self.responses = [redirect, final]; self.calls = []
            def get(self, url, **kwargs):
                self.calls.append((url, {**kwargs, "headers": dict(kwargs.get("headers") or {})}))
                return FakeContext(self.responses.pop(0))

        session = RedirectSession()
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_download_workflow_artifact",
                {"repository": "owner/repo", "artifact_id": 992}, session,
            )
        self.assertEqual(result["files"][0]["path"], "report.txt")
        self.assertIn("ARTIFACT CONTENT", result["files"][0]["text"])
        self.assertEqual(final.content.read_calls, 0)
        self.assertEqual(final.content.iter_calls, 1)
        self.assertIn("Authorization", session.calls[0][1]["headers"])
        self.assertNotIn("Authorization", session.calls[1][1]["headers"])

    async def test_direct_workflow_asset_rejects_untrusted_redirect_host(self):
        redirect = FakeResponse(status=302, raw=b"", headers={
            "Location": "https://attacker.example/payload.zip",
        })
        session = FakeSession(redirect)
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            with self.assertRaisesRegex(RuntimeError, "di luar allowlist"):
                await ext.execute_extended_github_tool(
                    123, "github_get_workflow_job_logs",
                    {"repository": "owner/repo", "job_id": 993}, session,
                )


    async def test_wait_for_workflow_run_polls_until_completed_with_bounded_interval(self):
        queued = FakeResponse(payload={"id": 501, "status": "in_progress", "name": "CI"})
        completed = FakeResponse(payload={
            "id": 501, "status": "completed", "conclusion": "success",
            "name": "CI", "head_branch": "audit", "head_sha": "a" * 40,
            "html_url": "https://github.com/owner/repo/actions/runs/501",
        })

        class PollSession:
            def __init__(self): self.responses = [queued, completed]; self.calls = []
            def get(self, url, **kwargs):
                self.calls.append((url, {**kwargs, "headers": dict(kwargs.get("headers") or {})}))
                return FakeContext(self.responses.pop(0))

        session = PollSession()
        with (
            patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")),
            patch.object(ext.asyncio, "sleep", new=AsyncMock()) as sleep,
        ):
            result = await ext.execute_extended_github_tool(
                123, "github_wait_for_workflow_run",
                {"repository": "owner/repo", "run_id": 501, "timeout_seconds": 15}, session,
            )
        self.assertTrue(result["completed"])
        self.assertEqual(result["conclusion"], "success")
        self.assertEqual(len(session.calls), 2)
        self.assertTrue(all("timeout_seconds" not in call[0] for call in session.calls))
        sleep.assert_awaited_once()


    async def test_github_fetch_reads_large_text_body_to_eof_not_one_partial_read(self):
        content = ("complete GitHub fetch body\\n" * 1200).encode("utf-8")
        response = PartialBodyResponse(content)
        response.url = "https://raw.githubusercontent.com/owner/repo/main/README.md"
        session = FakeSession(response)
        with patch.object(ext, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await ext.execute_extended_github_tool(
                123, "github_fetch",
                {"url": response.url, "max_bytes": 1024}, session,
            )
        self.assertEqual(result["content"], content.decode("utf-8"))
        self.assertEqual(response.content.read_calls, 0)
        self.assertEqual(response.content.iter_calls, 1)
        self.assertGreater(response.content.yielded, 1)


if __name__ == "__main__":
    unittest.main()
