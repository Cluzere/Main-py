import sys
import unittest
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_github_extended as gh


class GitHubParityCatalogTests(unittest.TestCase):
    def test_extended_catalog_is_unique_and_has_full_workspace_operations(self):
        tools = gh.extended_github_tools()
        names = [tool["name"] for tool in tools]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), len(gh.OPS))
        required = {
            "github_fetch_blob", "github_create_blob", "github_create_tree",
            "github_create_commit", "github_update_ref", "github_get_pr_diff",
            "github_fetch_pr_patch", "github_fetch_pr_file_patch",
            "github_list_pull_request_review_threads", "github_resolve_review_thread",
            "github_unresolve_review_thread", "github_enable_auto_merge",
            "github_add_issue_assignees", "github_remove_issue_assignees",
            "github_add_reaction_to_pr", "github_remove_reaction_from_pr",
            "github_rerun_workflow_job", "github_fetch_workflow_job_steps",
            "github_fetch_commit_workflow_runs", "github_get_profile", "github_fetch", "github_download_user_content",
            "github_list_repositories_by_installation", "github_search_installed_repositories_v2",
            "github_search_installed_repositories_streaming", "github_search_repositories",
        }
        self.assertTrue(required.issubset(set(names)))

    def test_every_mutating_endpoint_is_classified_as_write(self):
        self.assertEqual(
            gh.WRITE_TOOLS,
            {name for name, spec in gh.OPS.items()
             if spec[1] != "GET" and name not in gh.READ_ONLY_POST_TOOLS},
        )
        self.assertEqual(gh.github_tool_permission("github_list_pull_request_review_threads"), "read")
        for name in gh.WRITE_TOOLS:
            self.assertEqual(gh.github_tool_permission(name), "write")

    def test_git_data_schemas_use_structured_arrays(self):
        tools = {tool["name"]: tool for tool in gh.extended_github_tools()}
        tree = tools["github_create_tree"]["parameters"]["properties"]["tree"]
        parents = tools["github_create_commit"]["parameters"]["properties"]["parents"]
        self.assertEqual(tree["type"], "array")
        self.assertEqual(parents["type"], "array")
        self.assertIn("tree", tools["github_create_tree"]["parameters"]["required"])

    def test_path_validation_rejects_traversal_and_preserves_git_refs(self):
        with self.assertRaises(ValueError):
            gh._safe_segment("../secrets", "path")
        self.assertEqual(gh._safe_segment("feature/ci-fix", "branch"), "feature/ci-fix")


class GitHubParityExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_pr_diff_returns_raw_diff_after_reading_response_body(self):
        class Content:
            async def read(self, limit):
                return b"diff --git a/README.md b/README.md\\n+ok"
            async def iter_chunked(self, chunk_size):
                raw = b"diff --git a/README.md b/README.md\\n+ok"
                for offset in range(0, len(raw), chunk_size):
                    yield raw[offset:offset + chunk_size]
        class Response:
            status = 200
            headers = {"X-GitHub-Request-Id":"DIFF123"}
            content = Content()
        class Context:
            async def __aenter__(self): return Response()
            async def __aexit__(self, *args): return False
        class Session:
            def get(self, url, **kwargs):
                self.url, self.kwargs = url, kwargs
                return Context()
        session = Session()
        with patch.object(gh, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await gh.execute_extended_github_tool(
                123, "github_get_pr_diff", {"repository":"owner/repo","number":7}, session
            )
        self.assertIn("diff --git", result["diff"])
        self.assertEqual(session.kwargs["headers"]["Accept"], "application/vnd.github.diff")

    async def test_download_workflow_artifact_extracts_text_and_keeps_binary_metadata(self):
        archive_bytes = io.BytesIO()
        with zipfile.ZipFile(archive_bytes, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("build.log", "BUILD SUCCESSFUL")
            archive.writestr("app.apk", bytes([0,1])+b"binary")
        raw_zip = archive_bytes.getvalue()
        class Content:
            async def read(self, limit): return raw_zip
        class Response:
            status = 200
            headers = {}
            url = "https://signed.example/artifact.zip"
            content = Content()
        class Context:
            async def __aenter__(self): return Response()
            async def __aexit__(self, *args): return False
        class Session:
            def get(self, url, **kwargs): return Context()
        with patch.object(gh, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await gh.execute_extended_github_tool(
                123, "github_download_workflow_artifact",
                {"repository":"owner/repo","artifact_id":99}, Session()
            )
        by_path = {item["path"]:item for item in result["files"]}
        self.assertEqual(by_path["build.log"]["text"], "BUILD SUCCESSFUL")
        self.assertNotIn("text", by_path["app.apk"])
        self.assertEqual(by_path["app.apk"]["size_bytes"], 8)

    async def test_installed_repository_search_is_scoped_and_filters_results(self):
        class Content:
            async def read(self, limit):
                return json.dumps({"repositories":[
                    {"full_name":"Cluzere/Main-py","name":"Main-py","private":True,
                     "default_branch":"main","description":"Clouzer bot","owner":{"login":"Cluzere"}},
                    {"full_name":"Cluzere/Other","name":"Other","private":True,
                     "default_branch":"main","description":"Other repo","owner":{"login":"Cluzere"}},
                ]}).encode()
        class Response:
            status = 200
            headers = {}
            content = Content()
        class Context:
            async def __aenter__(self): return Response()
            async def __aexit__(self, *args): return False
        class Session:
            def get(self, url, **kwargs):
                self.url = url
                return Context()
        session=Session()
        with patch.object(gh, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result=await gh.execute_extended_github_tool(
                123,"github_search_installed_repositories_v2",
                {"query":"main-py","limit":5,"page":1},session
            )
        self.assertEqual([item["full_name"] for item in result["repositories"]],["Cluzere/Main-py"])
        self.assertIn("/installation/repositories?",session.url)

    async def test_attachment_download_validates_source_and_follows_only_github_redirects(self):
        class Content:
            def __init__(self, raw): self.raw=raw
            async def read(self, limit): return self.raw
        class RedirectResponse:
            status=302
            headers={"Location":"https://private-user-images.githubusercontent.com/assets/file"}
            content=Content(b"")
        class FinalResponse:
            status=200
            headers={"Content-Type":"text/plain"}
            url="https://private-user-images.githubusercontent.com/assets/file"
            content=Content(b"attachment text")
        class Context:
            def __init__(self,response): self.response=response
            async def __aenter__(self): return self.response
            async def __aexit__(self,*args): return False
        class Session:
            def __init__(self): self.responses=[RedirectResponse(),FinalResponse()]; self.urls=[]
            def get(self,url,**kwargs):
                self.urls.append(url)
                return Context(self.responses.pop(0))
        session=Session()
        with patch.object(gh,"_installation_token_with_permissions",new=AsyncMock(return_value="token")):
            with self.assertRaisesRegex(ValueError,"source_url"):
                await gh.execute_extended_github_tool(
                    123,"github_download_user_content",
                    {"url":"https://github.com/user-attachments/assets/asset-id"},session
                )
            result=await gh.execute_extended_github_tool(
                123,"github_download_user_content",
                {"url":"https://github.com/user-attachments/assets/asset-id",
                 "source_url":"https://github.com/Cluzere/Main-py/pull/58"},session
            )
        self.assertEqual(result["content"],"attachment text")
        self.assertEqual(len(session.urls),2)
        self.assertIn("private-user-images.githubusercontent.com",session.urls[1])

    async def test_safe_fetch_rejects_non_github_hosts(self):
        class Session:
            def get(self, *args, **kwargs):
                raise AssertionError("No request should be made to an untrusted host")
        with patch.object(gh, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            with self.assertRaisesRegex(ValueError, "host GitHub"):
                await gh.execute_extended_github_tool(
                    123, "github_fetch", {"url":"https://example.com/secret"}, Session()
                )

    async def test_safe_fetch_reads_allowlisted_github_content(self):
        class Content:
            async def read(self, limit): return b"readme content"
            async def iter_chunked(self, chunk_size):
                yield b"readme content"
        class Response:
            status = 200
            headers = {"Content-Type":"text/plain"}
            url = "https://raw.githubusercontent.com/owner/repo/main/README.md"
            content = Content()
        class Context:
            async def __aenter__(self): return Response()
            async def __aexit__(self, *args): return False
        class Session:
            def get(self, url, **kwargs):
                self.url = url
                return Context()
        session = Session()
        with patch.object(gh, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await gh.execute_extended_github_tool(
                123, "github_fetch", {"url":"https://raw.githubusercontent.com/owner/repo/main/README.md"}, session
            )
        self.assertEqual(result["content"], "readme content")
        self.assertEqual(result["encoding"], "utf-8")

    async def test_update_ref_cannot_move_default_branch(self):
        class Content:
            async def read(self, limit): return json.dumps({"default_branch":"main"}).encode()
        class Response:
            status = 200
            headers = {}
            content = Content()
        class Context:
            async def __aenter__(self): return Response()
            async def __aexit__(self, *args): return False
        class Session:
            def __init__(self): self.patch_called = False
            def get(self, url, **kwargs): return Context()
            def patch(self, url, **kwargs):
                self.patch_called = True
                return Context()
        session = Session()
        with patch.object(gh, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            with self.assertRaisesRegex(ValueError, "branch default"):
                await gh.execute_extended_github_tool(
                    123, "github_update_ref",
                    {"repository":"owner/repo","branch":"main","sha":"a"*40}, session
                )
        self.assertFalse(session.patch_called)

    async def test_graphql_review_thread_call_uses_scoped_installation_token(self):
        class Content:
            async def read(self, limit):
                return b'{"data":{"repository":{"pullRequest":{"reviewThreads":{"nodes":[],"pageInfo":{"hasNextPage":false,"endCursor":null}}}}}}'
        class Response:
            status = 200
            headers = {}
            content = Content()
        class Context:
            async def __aenter__(self): return Response()
            async def __aexit__(self, *args): return False
        class Session:
            def post(self, url, **kwargs):
                self.url, self.kwargs = url, kwargs
                return Context()
        session = Session()
        with patch.object(gh, "_installation_token_with_permissions", new=AsyncMock(return_value="token")):
            result = await gh.execute_extended_github_tool(
                123, "github_list_pull_request_review_threads",
                {"repository":"owner/repo","number":7}, session
            )
        self.assertEqual(session.url, gh.API + "/graphql")
        self.assertIn("reviewThreads", session.kwargs["json"]["query"])
        self.assertIn("data", result)


if __name__ == "__main__":
    unittest.main()
