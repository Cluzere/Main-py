import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clouzer_github_app as app


def git_blob_sha(raw: bytes) -> str:
    import hashlib
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + bytes([0]) + raw, usedforsecurity=False).hexdigest()


class GitHubAppTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_store = app._store_path
        self.old_pending = dict(app.PENDING)
        self.old_cache = dict(app._TOKEN_CACHE)
        self.old_pat_path = app._pat_store_path
        self.old_pat_cache = dict(app._PAT_CACHE)
        from cryptography.fernet import Fernet
        self.pat_key = Fernet.generate_key().decode("ascii")
        self.pat_env = patch.dict("os.environ", {"GITHUB_PAT_ENCRYPTION_KEY": self.pat_key})
        self.pat_env.start()
        app._pat_store_path = lambda: Path(self.temp.name) / "pat_connections.enc"
        app._github_file_cache_clear()
        app._store_path = lambda: Path(self.temp.name) / "installations.json"
        app.PENDING.clear()
        app._TOKEN_CACHE.clear()

    async def asyncTearDown(self):
        app._store_path = self.old_store
        app._pat_store_path = self.old_pat_path
        app._PAT_CACHE.clear()
        app._PAT_CACHE.update(self.old_pat_cache)
        self.pat_env.stop()
        app.PENDING.clear()
        app.PENDING.update(self.old_pending)
        app._TOKEN_CACHE.clear()
        app._TOKEN_CACHE.update(self.old_cache)
        app._github_file_cache_clear()
        self.temp.cleanup()


    async def test_pat_store_encrypts_tokens_and_isolates_discord_users(self):
        token = "github_pat_" + "A" * 40
        app._save_pat_store({
            "123": {"token": token, "account_login": "first"},
            "456": {"token": "github_pat_" + "B" * 40, "account_login": "second"},
        })
        raw = app._pat_store_path().read_bytes()
        self.assertNotIn(token.encode(), raw)
        self.assertEqual(await app._get_github_pat(123), token)
        self.assertNotEqual(await app._get_github_pat(123), await app._get_github_pat(456))
        self.assertEqual((await app.github_pat_info(123))["account_login"], "first")
        self.assertNotIn("token", await app.github_pat_info(123))

    async def test_pat_is_a_valid_github_connection_and_disconnect_is_per_user(self):
        app._save_pat_store({
            "123": {"token": "github_pat_" + "A" * 40, "account_login": "first"},
            "456": {"token": "github_pat_" + "B" * 40, "account_login": "second"},
        })
        self.assertTrue(await app.github_is_connected(123))
        self.assertTrue(await app.disconnect_github(123))
        self.assertFalse(await app.github_is_connected(123))
        self.assertTrue(await app.github_is_connected(456))

    async def test_pat_and_github_app_share_the_same_repository_tool_catalog(self):
        app_tools = app.github_tools()
        app_names = {item["name"] for item in app_tools}
        with patch.object(app, "github_installation_info", new=AsyncMock(return_value=None)), \
             patch.object(app, "github_pat_info", new=AsyncMock(return_value={"account_login": "user"})):
            pat_tools = await app.github_tools_for_user(123)
        pat_names = {item["name"] for item in pat_tools}
        app_only = app._GITHUB_APP_ONLY_TOOLS

        self.assertTrue({
            "github_read_file", "github_update_file", "github_get_repository_tree",
            "github_list_directory", "github_search_code", "github_dispatch_workflow",
            "github_list_workflow_runs", "github_create_pull_request",
            "github_merge_pull_request", "github_fetch", "github_download_user_content",
        }.issubset(pat_names))
        self.assertEqual(pat_names, app_names - app_only)
        self.assertTrue(app_only.issubset(app_names))
        self.assertTrue(app_only.isdisjoint(pat_names))

        app_by_name = {item["name"]: item for item in app_tools}
        pat_by_name = {item["name"]: item for item in pat_tools}
        for name in pat_names:
            self.assertEqual(pat_by_name[name], app_by_name[name], f"Schema differs for {name}")
    async def test_pat_token_is_used_when_no_github_app_installation_exists(self):
        token = "github_pat_" + "C" * 40
        with patch.object(app, "github_installation_info", new=AsyncMock(return_value=None)), \
             patch.object(app, "_get_github_pat", new=AsyncMock(return_value=token)):
            result = await app._installation_token(123, object(), "read")
        self.assertEqual(result, token)

    async def test_install_url_binds_random_one_time_state_to_discord_user(self):
        with patch.dict("os.environ", {
            "GITHUB_APP_SLUG": "clouzer",
            "GITHUB_APP_SETUP_URL": "https://bot.example.com/github/callback",
        }), patch.object(app, "_private_key", return_value=object()):
            url = await app.create_github_install_url(12345)
        self.assertTrue(url.startswith("https://github.com/apps/clouzer/installations/new?state="))
        state = url.split("state=", 1)[1]
        self.assertIn(state, app.PENDING)
        self.assertEqual(app.PENDING[state][0], "12345")

    async def test_install_callback_consumes_state_and_binds_installation(self):
        state = "one-time-state"
        app.PENDING[state] = ("12345", __import__("time").monotonic())
        class FakeResponse:
            status = 200
            async def json(self, content_type=None):
                return {"account": {"id": 777, "login": "owner", "type": "User"}}
        class FakeSession:
            def get(self, *args, **kwargs):
                return FakeContext(FakeResponse())
        class FakeContext:
            def __init__(self, response): self.response = response
            async def __aenter__(self): return self.response
            async def __aexit__(self, *args): return False
        request = type("Request", (), {
            "query": {"state": state, "installation_id": "9001", "setup_action": "install"},
            "app": {"http": FakeSession()},
        })()
        with patch.object(app, "_mint_installation_token", new=AsyncMock(return_value="short-token")) as mint_token, patch.object(app, "_jwt", return_value="app-jwt"):
            response = await app._github_callback(request)
        self.assertEqual(response.status, 200)
        self.assertFalse(response.text.startswith("Callback"))
        mint_token.assert_not_awaited()
        self.assertEqual((await app.github_installation_info(12345))["installation_id"], 9001)
        self.assertNotIn(state, app.PENDING)

    async def test_persisted_connect_state_survives_process_restart(self):
        import time
        with patch.dict("os.environ", {
            "GITHUB_APP_SLUG": "clouzer-ai",
            "GITHUB_APP_SETUP_URL": "https://bot.example.com/github/callback",
        }), patch.object(app, "_private_key", return_value=object()):
            url = await app.create_github_install_url(12345)
        state = url.split("state=", 1)[1]
        app.PENDING.clear()  # Simulate a Wispbyte process restart before GitHub redirects.

        class FakeResponse:
            status = 200
            async def json(self, content_type=None):
                return {"account": {"id": 777, "login": "Cluzere", "type": "User"}}
        class FakeContext:
            def __init__(self, response): self.response = response
            async def __aenter__(self): return self.response
            async def __aexit__(self, *args): return False
        class FakeSession:
            def get(self, *args, **kwargs): return FakeContext(FakeResponse())
        request = type("Request", (), {
            "query": {"state": state, "installation_id": "9001", "setup_action": "update"},
            "app": {"http": FakeSession()},
        })()
        with patch.object(app, "_jwt", return_value="app-jwt"):
            response = await app._github_callback(request)
        self.assertEqual(response.status, 200)
        self.assertEqual((await app.github_installation_info(12345))["account_login"], "Cluzere")
        self.assertNotIn(state, app._load_pending_store())

    async def test_expired_or_unknown_state_is_rejected(self):
        request = type("Request", (), {
            "query": {"state": "missing", "installation_id": "9001", "setup_action": "install"},
            "app": {"http": object()},
        })()
        response = await app._github_callback(request)
        self.assertEqual(response.status, 400)

    async def test_disconnect_removes_only_selected_discord_user_mapping(self):
        app._save_store({"123": {"installation_id": 1}, "456": {"installation_id": 2}})
        self.assertTrue(await app.disconnect_github(123))
        self.assertEqual((await app.github_installation_info(456))["installation_id"], 2)
        self.assertIsNone(await app.github_installation_info(123))

    async def test_github_file_cache_is_user_scoped_and_reuses_decoded_blob(self):
        app._github_file_cache_clear()
        key = ("12345", "owner/repo", "readme.md", "main")
        app._github_file_cache_set(key, "alpha-beta-gamma", "a" * 40, 16)
        self.assertEqual(
            app._github_file_cache_get(key),
            ("alpha-beta-gamma", "a" * 40, 16),
        )
        self.assertIsNone(
            app._github_file_cache_get(("99999", "owner/repo", "readme.md", "main"))
        )
        self.assertIsNone(
            app._github_file_cache_get(("12345", "owner/repo", "README.md", "main"))
        )
        self.assertGreater(app._GITHUB_FILE_CACHE_BYTES, 0)

    async def test_github_file_cache_clear_releases_memory_accounting(self):
        app._github_file_cache_clear()
        app._github_file_cache_set(("1", "owner/repo", "a.md", "main"), "content", "b" * 40, 7)
        self.assertGreater(app._GITHUB_FILE_CACHE_BYTES, 0)
        app._github_file_cache_clear()
        self.assertEqual(app._GITHUB_FILE_CACHE_BYTES, 0)
        self.assertEqual(len(app._GITHUB_FILE_CACHE), 0)

    async def test_github_read_continuation_uses_cached_snapshot_without_redownloading(self):
        import base64
        import json

        app._github_file_cache_clear()
        payload = {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(b"a" * 1500).decode("ascii"),
            "sha": git_blob_sha(b"a" * 1500),
        }

        class FakeResponse:
            status = 200
            headers = {"Content-Type": "application/json", "X-GitHub-Request-Id": "CACHE1"}
            async def read(self):
                return json.dumps(payload).encode("utf-8")

        class FakeContext:
            async def __aenter__(self): return FakeResponse()
            async def __aexit__(self, *args): return False

        class FakeSession:
            def __init__(self): self.get_count = 0
            def get(self, *args, **kwargs):
                self.get_count += 1
                return FakeContext()

        session = FakeSession()
        args = {"repository": "owner/repo", "path": "README.md", "ref": "main",
                "offset": 0, "max_chars": 1000}
        with patch.object(app, "_installation_token", new=AsyncMock(return_value="installation-token")):
            first = await app.execute_github_tool(12345, "github_read_file", args, session)
            second = await app.execute_github_tool(
                12345, "github_read_file",
                {**args, "offset": 1000, "_cache_continuation": True}, session
            )
        self.assertEqual(first["content"], "a" * 1000)
        self.assertFalse(first["cache_hit"])
        self.assertEqual(second["content"], "a" * 500)
        self.assertTrue(second["cache_hit"])
        self.assertEqual(first["sha"], second["sha"])
        self.assertEqual(session.get_count, 1)

    async def test_read_file_segment_returns_verified_partial_range(self):
        import base64
        import json
        payload = {
            "type":"file","encoding":"base64",
            "content":base64.b64encode(b"a"*3000).decode("ascii"),
            "sha":git_blob_sha(b"a"*3000),
        }
        class FakeResponse:
            status=200
            headers={"Content-Type":"application/json","X-GitHub-Request-Id":"SEGMENT1"}
            async def read(self): return json.dumps(payload).encode("utf-8")
        class FakeContext:
            async def __aenter__(self): return FakeResponse()
            async def __aexit__(self,*args): return False
        class FakeSession:
            def get(self,*args,**kwargs): return FakeContext()
        with patch.object(app,"_installation_token",new=AsyncMock(return_value="installation-token")):
            result=await app.execute_github_tool(
                12345,"github_read_file_segment",
                {"repository":"owner/repo","path":"large.md","ref":"main","offset":1000,"max_chars":1000},
                FakeSession()
            )
        self.assertEqual(result["content"],"a"*1000)
        self.assertEqual(result["offset"],1000)
        self.assertEqual(result["next_offset"],2000)
        self.assertEqual(result["total_chars"],3000)
        self.assertFalse(result["complete"])
        self.assertTrue(result["segment_only"])

    async def test_read_and_write_github_tools_are_exposed(self):
        tools = app.github_tools()
        names = {tool["name"] for tool in tools}
        self.assertEqual(len(tools), 113)
        self.assertEqual(len(names), len(tools), "GitHub tool names must be unique")
        self.assertTrue({
            "github_list_repositories", "github_get_repository", "github_list_branches",
            "github_read_file", "github_read_file_segment", "github_create_branch", "github_create_file", "github_update_file",
            "github_get_repository_tree", "github_list_directory", "github_dispatch_workflow",
            "github_fetch_blob", "github_create_blob", "github_create_tree", "github_create_commit",
            "github_update_ref", "github_list_pull_request_review_threads", "github_enable_auto_merge",
            "github_get_user_login", "github_fetch", "github_download_user_content",
            "github_verify_file_integrity", "github_run_integrity_self_tests",
            "github_list_repositories_by_installation", "github_search_installed_repositories_v2",
            "github_search_installed_repositories_streaming", "github_search_repositories",
            "github_list_workflow_runs", "github_wait_for_workflow_run",
            "github_get_workflow_job_logs", "github_download_workflow_artifact",
            "github_create_pull_request", "github_create_issue", "github_merge_pull_request",
        }.issubset(names))
        update_tool = next(tool for tool in tools if tool["name"] == "github_update_file")
        self.assertIn("sha", update_tool["parameters"]["required"])
        create_tool = next(tool for tool in tools if tool["name"] == "github_create_file")
        self.assertIn("branch", create_tool["parameters"]["required"])

    async def test_write_tool_rejects_unknown_arguments_before_network_access(self):
        with self.assertRaises(ValueError):
            await app.execute_github_tool(
                12345, "github_update_file",
                {"repository": "owner/repo", "path": "README.md", "content": "new",
                 "message": "update", "branch": "work", "sha": "a" * 40, "force": True},
                None,
            )


    async def test_github_tool_rejects_unknown_arguments_before_network_access(self):
        with self.assertRaises(ValueError):
            await app.execute_github_tool(
                12345, "github_list_repositories", {"page": 1, "delete_all": True}, None
            )

    async def test_github_tool_rejects_unknown_tool_before_network_access(self):
        with self.assertRaises(ValueError):
            await app.execute_github_tool(12345, "github_delete_repository", {}, None)



    async def test_expired_state_is_rejected_and_consumed(self):
        import time
        state = "expired-state"
        app.PENDING[state] = ("12345", time.monotonic() - 601)
        request = type("Request", (), {
            "query": {"state": state, "installation_id": "9001", "setup_action": "install"},
            "app": {"http": object()},
        })()
        response = await app._github_callback(request)
        self.assertEqual(response.status, 400)
        self.assertNotIn(state, app.PENDING)

    async def test_callback_rejects_invalid_installation_parameters(self):
        for query in (
            {"state": "x", "installation_id": "../1", "setup_action": "install"},
            {"state": "x", "installation_id": "1", "setup_action": "delete"},
            {"state": "", "installation_id": "1", "setup_action": "install"},
        ):
            request = type("Request", (), {"query": query, "app": {"http": object()}})()
            response = await app._github_callback(request)
            self.assertEqual(response.status, 400)

    async def test_store_path_is_explicit_and_stable_when_configured(self):
        configured = str(Path(self.temp.name) / "persistent" / "github-installations.json")
        with patch.object(app, "_store_path", self.old_store), patch.dict(
            "os.environ", {"GITHUB_APP_INSTALLATIONS_FILE": configured}
        ):
            self.assertEqual(app._store_path(), Path(configured).resolve())

    async def test_corrupt_installation_store_fails_closed(self):
        path = app._store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"not-a-discord-id":{"installation_id":1}}', encoding="utf-8")
        self.assertFalse(await app.github_is_connected(12345))


    async def test_update_file_accepts_github_http_200_and_returns_updated(self):
        class FakeContent:
            def __init__(self, raw): self.raw = raw
            async def read(self, limit):
                return self.raw

        class FakeResponse:
            def __init__(self, status, payload):
                self.status = status
                self.content = FakeContent(__import__("json").dumps(payload).encode("utf-8"))

        class FakeContext:
            def __init__(self, response): self.response = response
            async def __aenter__(self): return self.response
            async def __aexit__(self, *args): return False

        class FakeSession:
            def __init__(self):
                self.put_args = None
            def get(self, *args, **kwargs):
                return FakeContext(FakeResponse(200, {"default_branch": "main"}))
            def put(self, url, **kwargs):
                self.put_args = (url, kwargs)
                return FakeContext(FakeResponse(200, {
                    "commit": {"sha": "b" * 40},
                    "content": {"sha": "c" * 40, "html_url": "https://github.com/owner/repo/blob/work/README.md"},
                }))

        session = FakeSession()
        with patch.object(app, "_installation_token", new=AsyncMock(return_value="installation-token")):
            result = await app.execute_github_tool(
                12345, "github_update_file",
                {"repository": "owner/repo", "path": "README.md", "content": "edited",
                 "message": "Update README", "branch": "work", "sha": "a" * 40},
                session,
            )
        self.assertEqual(result["operation"], "updated")
        self.assertEqual(result["commit_sha"], "b" * 40)
        self.assertEqual(result["content_sha"], "c" * 40)
        self.assertEqual(session.put_args[1]["json"]["branch"], "work")
        self.assertEqual(session.put_args[1]["json"]["sha"], "a" * 40)


    async def test_list_repositories_does_not_require_repository_name(self):
        class FakeContent:
            def __init__(self, raw): self.raw = raw
            async def read(self, limit): return self.raw

        class FakeResponse:
            def __init__(self, status, payload):
                self.status = status
                self.content = FakeContent(__import__("json").dumps(payload).encode("utf-8"))

        class FakeContext:
            def __init__(self, response): self.response = response
            async def __aenter__(self): return self.response
            async def __aexit__(self, *args): return False

        class FakeSession:
            def __init__(self): self.requested = None
            def get(self, url, **kwargs):
                self.requested = (url, kwargs)
                return FakeContext(FakeResponse(200, {
                    "repositories": [
                        {"full_name": "Cluzere/Main-py", "private": True, "default_branch": "main"}
                    ]
                }))

        session = FakeSession()
        with patch.object(app, "_installation_token", new=AsyncMock(return_value="installation-token")), patch.object(
            app, "github_installation_info", new=AsyncMock(return_value={"installation_id": 9001})
        ):
            result = await app.execute_github_tool(12345, "github_list_repositories", {"page": 1}, session)

        self.assertEqual(session.requested[0], app.API + "/installation/repositories?per_page=100&page=1")
        self.assertEqual(result["repositories"][0]["full_name"], "Cluzere/Main-py")



    async def test_pat_repository_listing_uses_user_repos_and_normalizes_response(self):
        import json
        class Content:
            async def read(self, limit): return json.dumps([
                {"full_name":"owner/one","private":False,"default_branch":"main","owner":{"login":"owner"}},
                {"full_name":"owner/two","private":True,"default_branch":"work","owner":{"login":"owner"}},
                {"full_name":"other/three","private":False,"default_branch":"main","owner":{"login":"other"}},
            ]).encode()
        class Response:
            status=200
            headers={"Content-Type":"application/json","X-GitHub-Request-Id":"PAT-LIST"}
            content=Content()
        class Context:
            async def __aenter__(self): return Response()
            async def __aexit__(self,*args): return False
        class Session:
            def __init__(self): self.url=None
            def get(self,url,**kwargs): self.url=url; return Context()
        session=Session()
        with patch.object(app,"_installation_token",new=AsyncMock(return_value="pat-token")), \
             patch.object(app,"github_installation_info",new=AsyncMock(return_value=None)):
            result=await app.execute_github_tool(
                12345,"github_list_repositories",{"page_size":2,"page_offset":1},session
            )
        self.assertIn("/user/repos?",session.url)
        self.assertEqual([item["full_name"] for item in result["repositories"]],["owner/two","other/three"])

    async def test_non_json_github_response_reports_safe_diagnostics(self):
        class Response:
            status = 200
            headers = {"Content-Type": "text/html; charset=utf-8", "X-GitHub-Request-Id": "ABC123"}
        with self.assertRaisesRegex(RuntimeError, "content-type=text/html"):
            app._parse_github_json(b"<html>proxy error</html>", Response(), "github_list_repositories")
        with self.assertRaisesRegex(RuntimeError, "request_id=ABC123"):
            app._parse_github_json(b"<html>proxy error</html>", Response(), "github_list_repositories")

    async def test_repository_list_rejects_unexpected_response_schema(self):
        class FakeContent:
            async def read(self, limit):
                return b'{"items":[]}'
        class FakeResponse:
            status = 200
            headers = {"Content-Type": "application/json", "X-GitHub-Request-Id": "REQ-SCHEMA"}
            content = FakeContent()
        class FakeContext:
            async def __aenter__(self): return FakeResponse()
            async def __aexit__(self, *args): return False
        class FakeSession:
            def get(self, *args, **kwargs): return FakeContext()
        with patch.object(app, "_installation_token", new=AsyncMock(return_value="installation-token")), patch.object(
            app, "github_installation_info", new=AsyncMock(return_value={"installation_id": 9001})
        ):
            with self.assertRaisesRegex(RuntimeError, "request_id=REQ-SCHEMA"):
                await app.execute_github_tool(12345, "github_list_repositories", {"page": 1}, FakeSession())

    async def test_verify_connection_checks_live_installation_repository_endpoint(self):
        import json
        class FakeContent:
            async def read(self, limit):
                return json.dumps({"total_count": 3, "repositories": [{"full_name": "owner/repo"}]}).encode()
        class FakeResponse:
            status = 200
            headers = {"Content-Type": "application/json"}
            content = FakeContent()
        class FakeContext:
            async def __aenter__(self): return FakeResponse()
            async def __aexit__(self, *args): return False
        class FakeSession:
            def get(self, url, **kwargs):
                self.url = url
                return FakeContext()
        session = FakeSession()
        class SessionFactory:
            def __init__(self): return None
            async def __aenter__(self): return session
            async def __aexit__(self, *args): return False
        with patch.object(app, "github_installation_info", new=AsyncMock(return_value={
            "installation_id": 9001, "account_login": "owner"
        })), patch.object(app, "_installation_token_with_permissions", new=AsyncMock(return_value="installation-token")) as mint, patch.object(
            app.aiohttp, "ClientSession", return_value=SessionFactory()
        ):
            result = await app.verify_github_connection(12345)
        self.assertEqual(mint.await_args.args[2], {
            "contents": "write", "actions": "write", "workflows": "write",
            "issues": "write", "pull_requests": "write", "checks": "read",
            "statuses": "read", "administration": "read",
        })
        self.assertTrue(result["connected"])
        self.assertEqual(result["account_login"], "owner")
        self.assertEqual(result["repository_count"], 3)
        self.assertEqual(session.url, app.API + "/installation/repositories?per_page=1&page=1")

    async def test_verify_connection_reports_revoked_or_unavailable_installation(self):
        class FakeContent:
            async def read(self, limit): return b'{"message":"Bad credentials"}'
        class FakeResponse:
            status = 401
            headers = {"Content-Type": "application/json", "X-GitHub-Request-Id": "REQ-401"}
            content = FakeContent()
        class FakeContext:
            async def __aenter__(self): return FakeResponse()
            async def __aexit__(self, *args): return False
        class FakeSession:
            def get(self, *args, **kwargs): return FakeContext()
        class SessionFactory:
            async def __aenter__(self): return FakeSession()
            async def __aexit__(self, *args): return False
        with patch.object(app, "github_installation_info", new=AsyncMock(return_value={
            "installation_id": 9001, "account_login": "owner"
        })), patch.object(app, "_installation_token_with_permissions", new=AsyncMock(return_value="stale-token")), patch.object(
            app.aiohttp, "ClientSession", return_value=SessionFactory()
        ):
            result = await app.verify_github_connection(12345)
        self.assertFalse(result["connected"])
        self.assertEqual(result["status"], "verification_failed")
        self.assertEqual(result["request_id"], "REQ-401")


    async def test_workflow_file_update_requests_workflows_permission_with_leading_slash(self):
        import json
        class FakeContent:
            def __init__(self, payload): self.raw = json.dumps(payload).encode()
            async def read(self, limit): return self.raw
        class FakeResponse:
            def __init__(self, status, payload):
                self.status = status
                self.headers = {"Content-Type": "application/json"}
                self.content = FakeContent(payload)
        class FakeContext:
            def __init__(self, response): self.response = response
            async def __aenter__(self): return self.response
            async def __aexit__(self, *args): return False
        class FakeSession:
            def get(self, *args, **kwargs):
                return FakeContext(FakeResponse(200, {"default_branch": "main"}))
            def put(self, *args, **kwargs):
                return FakeContext(FakeResponse(200, {
                    "commit": {"sha": "b" * 40},
                    "content": {"sha": "c" * 40, "html_url": "https://github.com/owner/repo/blob/work/.github/workflows/ci.yml"},
                }))
        with patch.object(app, "_installation_token_with_permissions", new=AsyncMock(return_value="token")) as mint:
            await app.execute_github_tool(
                12345, "github_update_file",
                {"repository": "owner/repo", "path": "/.github/workflows/ci.yml",
                 "content": "name: CI", "message": "Update workflow",
                 "branch": "work", "sha": "a" * 40},
                FakeSession(),
            )
        self.assertEqual(mint.await_args.args[2]["contents"], "write")
        self.assertEqual(mint.await_args.args[2]["workflows"], "write")


    async def test_file_reader_accepts_transport_whitespace_and_verifies_canonical_blob(self):
        import base64
        raw_content = "GitHub Base64 café payload".encode("utf-8")
        encoded = base64.b64encode(raw_content).decode("ascii")
        wrapped = encoded[:5] + " " + chr(9) + chr(13) + chr(10) + encoded[5:]
        payload = {
            "type": "file", "encoding": "base64", "content": wrapped,
            "sha": git_blob_sha(raw_content),
        }

        class Content:
            async def read(self, limit): return __import__("json").dumps(payload).encode("utf-8")
        class Response:
            status = 200
            headers = {"Content-Type": "application/json"}
            content = Content()
        class Context:
            async def __aenter__(self): return Response()
            async def __aexit__(self, *args): return False
        class Session:
            def get(self, *args, **kwargs): return Context()

        with patch.object(app, "_installation_token", new=AsyncMock(return_value="token")):
            result = await app.execute_github_tool(
                12345, "github_read_file",
                {"repository": "owner/repo", "path": "README.md", "ref": "main", "max_chars": 1000},
                Session(),
            )
        self.assertEqual(result["content"], raw_content.decode("utf-8"))
        self.assertTrue(result["complete"])
        self.assertEqual(result["sha"], git_blob_sha(raw_content))

    async def test_file_reader_rejects_invalid_base64_and_mismatched_blob_sha(self):
        import base64
        raw_content = b"canonical file content"
        valid_payload = {
            "type": "file", "encoding": "base64",
            "content": base64.b64encode(raw_content).decode("ascii"),
            "sha": git_blob_sha(raw_content),
        }

        class Content:
            def __init__(self, payload): self.payload = payload
            async def read(self, limit): return __import__("json").dumps(self.payload).encode("utf-8")
        class Response:
            status = 200
            headers = {"Content-Type": "application/json"}
            def __init__(self, payload): self.content = Content(payload)
        class Context:
            def __init__(self, response): self.response = response
            async def __aenter__(self): return self.response
            async def __aexit__(self, *args): return False
        class Session:
            def __init__(self, payload): self.payload = payload
            def get(self, *args, **kwargs): return Context(Response(self.payload))

        invalid = dict(valid_payload, content=valid_payload["content"][:4] + "!" + valid_payload["content"][4:])
        mismatch = dict(valid_payload, sha="f" * 40)
        for payload in (invalid, mismatch):
            with self.subTest(payload=payload):
                with patch.object(app, "_installation_token", new=AsyncMock(return_value="token")):
                    with self.assertRaises(RuntimeError):
                        await app.execute_github_tool(
                            12345, "github_read_file",
                            {"repository": "owner/repo", "path": "README.md", "ref": "main"},
                            Session(payload),
                        )


if __name__ == "__main__":
    unittest.main()
