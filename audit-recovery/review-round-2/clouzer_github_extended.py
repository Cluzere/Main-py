"""Extended GitHub workspace tools for Clouzer.

The module deliberately exposes a bounded REST surface. It never accepts arbitrary
URLs, methods, or headers from the model. Writes are separately classified so the
Discord dispatcher can require one-shot user approval.
"""
from __future__ import annotations

import json
import base64
import re
import io
import zipfile
import asyncio
import hashlib
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import quote, urlencode, urlsplit, urljoin

import aiohttp

from clouzer_github_app import (
    API, MAX_RESPONSE_BYTES, MAX_FILE_BYTES, _headers, _github_request_id, _parse_github_json,
    _installation_token_with_permissions, _read_complete_response_body as _read_app_complete_response_body,
)

# name: (permission profile, HTTP method, endpoint template, required args, optional args, body args)
# Templates are internal constants; model input is always URL-encoded.
OPS: dict[str, tuple] = {
    "github_get_repository_tree": ({"contents":"read"}, "GET", "/git/trees/{ref}", ("repository","ref"), ("recursive",), ()),
    "github_list_directory": ({"contents":"read"}, "GET", "/contents/{path}", ("repository",), ("path","ref"), ()),
    "github_search_branches": ({"contents":"read"}, "GET", "/branches", ("repository","query"), ("per_page","page"), ()),
    "github_search_commits": ({"contents":"read"}, "GET", "/search/commits", ("query",), ("repository","per_page","page"), ()),
    "github_search_issues": ({"issues":"read"}, "GET", "/search/issues", ("query",), ("repository","per_page","page"), ()),
    "github_search_pull_requests": ({"pull_requests":"read"}, "GET", "/search/issues", ("query",), ("repository","per_page","page"), ()),
    "github_search_code": ({"contents":"read"}, "GET", "/search/code", ("query",), ("repository","per_page","page"), ()),
    "github_list_commits": ({"contents":"read"}, "GET", "/commits", ("repository",), ("branch","per_page","page"), ()),
    "github_get_commit": ({"contents":"read"}, "GET", "/commits/{ref}", ("repository","ref"), (), ()),
    "github_compare_commits": ({"contents":"read"}, "GET", "/compare/{base}...{head}", ("repository","base","head"), (), ()),
    "github_list_workflows": ({"actions":"read"}, "GET", "/actions/workflows", ("repository",), ("per_page","page"), ()),
    "github_get_workflow": ({"actions":"read"}, "GET", "/actions/workflows/{workflow_id}", ("repository","workflow_id"), (), ()),
    "github_dispatch_workflow": ({"actions":"write","contents":"read"}, "POST", "/actions/workflows/{workflow_id}/dispatches", ("repository","workflow_id","ref"), ("inputs",), ("ref","inputs")),
    "github_list_workflow_runs": ({"actions":"read"}, "GET", "/actions/runs", ("repository",), ("branch","event","status","per_page","page"), ()),
    "github_get_workflow_run": ({"actions":"read"}, "GET", "/actions/runs/{run_id}", ("repository","run_id"), (), ()),
    "github_cancel_workflow_run": ({"actions":"write"}, "POST", "/actions/runs/{run_id}/cancel", ("repository","run_id"), (), ()),
    "github_rerun_workflow_run": ({"actions":"write"}, "POST", "/actions/runs/{run_id}/rerun", ("repository","run_id"), (), ()),
    "github_list_workflow_jobs": ({"actions":"read"}, "GET", "/actions/runs/{run_id}/jobs", ("repository","run_id"), ("per_page","page"), ()),
    "github_get_workflow_job_logs": ({"actions":"read"}, "GET", "/actions/jobs/{job_id}/logs", ("repository","job_id"), ("offset","max_chars"), ()),
    "github_list_workflow_artifacts": ({"actions":"read"}, "GET", "/actions/runs/{run_id}/artifacts", ("repository","run_id"), ("per_page","page"), ()),
    "github_download_workflow_artifact": ({"actions":"read"}, "GET", "/actions/artifacts/{artifact_id}/zip", ("repository","artifact_id"), (), ()),
    "github_wait_for_workflow_run": ({"actions":"read"}, "GET", "/actions/runs/{run_id}", ("repository","run_id"), ("timeout_seconds",), ()),
    "github_list_pull_requests": ({"pull_requests":"read"}, "GET", "/pulls", ("repository",), ("state","head","base","per_page","page"), ()),
    "github_get_pull_request": ({"pull_requests":"read"}, "GET", "/pulls/{number}", ("repository","number"), (), ()),
    "github_get_pull_request_files": ({"pull_requests":"read"}, "GET", "/pulls/{number}/files", ("repository","number"), ("per_page","page"), ()),
    "github_list_pull_request_reviews": ({"pull_requests":"read"}, "GET", "/pulls/{number}/reviews", ("repository","number"), ("per_page","page"), ()),
    "github_list_pull_request_review_comments": ({"pull_requests":"read"}, "GET", "/pulls/{number}/comments", ("repository","number"), ("per_page","page"), ()),
    "github_create_pull_request_review": ({"pull_requests":"write"}, "POST", "/pulls/{number}/reviews", ("repository","number","event"), ("body","commit_id"), ("event","body","commit_id")),
    "github_request_pull_request_reviewers": ({"pull_requests":"write"}, "POST", "/pulls/{number}/requested_reviewers", ("repository","number","reviewers"), ("team_reviewers",), ("reviewers","team_reviewers")),
    "github_list_issue_comments": ({"issues":"read"}, "GET", "/issues/{number}/comments", ("repository","number"), ("per_page","page"), ()),
    "github_add_issue_labels": ({"issues":"write"}, "POST", "/issues/{number}/labels", ("repository","number","labels"), (), ("labels",)),
    "github_list_repository_labels": ({"issues":"read"}, "GET", "/labels", ("repository",), ("per_page","page"), ()),
    "github_list_check_runs": ({"checks":"read"}, "GET", "/commits/{ref}/check-runs", ("repository","ref"), ("per_page","page"), ()),
    "github_get_combined_status": ({"statuses":"read"}, "GET", "/commits/{ref}/status", ("repository","ref"), (), ()),
    "github_rerun_failed_workflow_run": ({"actions":"write"}, "POST", "/actions/runs/{run_id}/rerun-failed-jobs", ("repository","run_id"), (), ()),
    "github_create_tag_ref": ({"contents":"write"}, "POST", "/git/refs", ("repository","tag","sha"), (), ("tag","sha")),
    "github_delete_branch": ({"contents":"write"}, "DELETE", "/git/refs/heads/{branch}", ("repository","branch"), (), ()),
    "github_create_pull_request": ({"pull_requests":"write","contents":"read"}, "POST", "/pulls", ("repository","title","head","base"), ("body","draft","maintainer_can_modify"), ("title","head","base","body","draft","maintainer_can_modify")),
    "github_update_pull_request": ({"pull_requests":"write"}, "PATCH", "/pulls/{number}", ("repository","number"), ("title","body","state","base","maintainer_can_modify"), ("title","body","state","base","maintainer_can_modify")),
    "github_merge_pull_request": ({"pull_requests":"write","contents":"write"}, "PUT", "/pulls/{number}/merge", ("repository","number"), ("merge_method","commit_title","commit_message"), ("merge_method","commit_title","commit_message")),
    "github_list_issues": ({"issues":"read"}, "GET", "/issues", ("repository",), ("state","labels","assignee","per_page","page"), ()),
    "github_get_issue": ({"issues":"read"}, "GET", "/issues/{number}", ("repository","number"), (), ()),
    "github_create_issue": ({"issues":"write"}, "POST", "/issues", ("repository","title"), ("body","labels","assignees","milestone"), ("title","body","labels","assignees","milestone")),
    "github_update_issue": ({"issues":"write"}, "PATCH", "/issues/{number}", ("repository","number"), ("title","body","state","labels","assignees","milestone"), ("title","body","state","labels","assignees","milestone")),
    "github_comment_issue": ({"issues":"write"}, "POST", "/issues/{number}/comments", ("repository","number","body"), ("",), ("body",)),
    "github_list_releases": ({"contents":"read"}, "GET", "/releases", ("repository",), ("per_page","page"), ()),
    "github_get_latest_release": ({"contents":"read"}, "GET", "/releases/latest", ("repository",), (), ()),
    "github_create_release": ({"contents":"write"}, "POST", "/releases", ("repository","tag_name"), ("name","body","draft","prerelease","target_commitish"), ("tag_name","name","body","draft","prerelease","target_commitish")),
    "github_list_tags": ({"contents":"read"}, "GET", "/tags", ("repository",), ("per_page","page"), ()),
    "github_list_collaborators": ({"administration":"read"}, "GET", "/collaborators", ("repository",), ("per_page","page"), ()),
    "github_get_rate_limit": ({"metadata":"read"}, "GET", "/rate_limit", (), (), ()),
    "github_delete_file": ({"contents":"write"}, "DELETE", "/contents/{path}", ("repository","path","sha","message","branch"), (), ("message","sha","branch")),


    # Additional GitHub workspace capabilities: Git Data API, PR review operations,
    # issue collaboration, profile lookup and richer Actions diagnostics.
    "github_fetch_blob": ({"contents":"read"}, "GET", "/git/blobs/{sha}", ("repository","sha"), (), ()),
    "github_verify_file_integrity": ({"contents":"read"}, "GET", "/contents/{path}", ("repository","path"), ("ref",), ()),
    "github_audit_file_integrity": ({"contents":"read"}, "GET", "/contents/{path}", ("repository","path"), ("ref",), ()),
    "github_run_integrity_self_tests": ({}, "GET", "/rate_limit", (), (), ()),
    "github_create_blob": ({"contents":"write"}, "POST", "/git/blobs", ("repository","content"), ("encoding",), ("content","encoding")),
    "github_create_tree": ({"contents":"write"}, "POST", "/git/trees", ("repository","tree"), ("base_tree",), ("tree","base_tree")),
    "github_create_commit": ({"contents":"write"}, "POST", "/git/commits", ("repository","message","tree","parents"), (), ("message","tree","parents")),
    "github_update_ref": ({"contents":"write"}, "PATCH", "/git/refs/heads/{branch}", ("repository","branch","sha"), ("force",), ("sha","force")),
    "github_get_pr_diff": ({"pull_requests":"read"}, "GET", "/pulls/{number}", ("repository","number"), ("offset","max_chars"), ()),
    "github_fetch_pr_patch": ({"pull_requests":"read"}, "GET", "/pulls/{number}", ("repository","number"), ("offset","max_chars"), ()),
    "github_fetch_pr_file_patch": ({"pull_requests":"read"}, "GET", "/pulls/{number}/files", ("repository","number"), ("per_page","page"), ()),
    "github_remove_pull_request_reviewers": ({"pull_requests":"write"}, "DELETE", "/pulls/{number}/requested_reviewers", ("repository","number","reviewers"), ("team_reviewers",), ("reviewers","team_reviewers")),
    "github_mark_pull_request_ready_for_review": ({"pull_requests":"write"}, "POST", "/pulls/{number}/ready_for_review", ("repository","number"), (), ()),
    "github_convert_pull_request_to_draft": ({"pull_requests":"write"}, "POST", "/pulls/{number}/convert_to_draft", ("repository","number"), (), ()),
    "github_dismiss_pull_request_review": ({"pull_requests":"write"}, "PUT", "/pulls/{number}/reviews/{review_id}/dismissals", ("repository","number","review_id","message"), (), ("message",)),
    "github_reply_to_review_comment": ({"pull_requests":"write"}, "POST", "/pulls/{number}/comments/{comment_id}/replies", ("repository","number","comment_id","body"), (), ("body",)),
    "github_update_review_comment": ({"pull_requests":"write"}, "PATCH", "/pulls/comments/{comment_id}", ("repository","comment_id","body"), (), ("body",)),
    "github_add_reaction_to_pr": ({"issues":"write"}, "POST", "/issues/{number}/reactions", ("repository","number","content"), (), ("content",)),
    "github_add_reaction_to_issue_comment": ({"issues":"write"}, "POST", "/issues/comments/{comment_id}/reactions", ("repository","comment_id","content"), (), ("content",)),
    "github_add_reaction_to_pr_review_comment": ({"pull_requests":"write"}, "POST", "/pulls/comments/{comment_id}/reactions", ("repository","comment_id","content"), (), ("content",)),
    "github_remove_issue_assignees": ({"issues":"write"}, "DELETE", "/issues/{number}/assignees", ("repository","number","assignees"), (), ("assignees",)),
    "github_add_issue_assignees": ({"issues":"write"}, "POST", "/issues/{number}/assignees", ("repository","number","assignees"), (), ("assignees",)),
    "github_remove_issue_label": ({"issues":"write"}, "DELETE", "/issues/{number}/labels/{label}", ("repository","number","label"), (), ()),
    "github_lock_issue_conversation": ({"issues":"write"}, "PUT", "/issues/{number}/lock", ("repository","number"), ("lock_reason",), ()),
    "github_unlock_issue_conversation": ({"issues":"write"}, "DELETE", "/issues/{number}/lock", ("repository","number"), (), ()),
    "github_update_issue_comment": ({"issues":"write"}, "PATCH", "/issues/comments/{comment_id}", ("repository","comment_id","body"), (), ("body",)),
    "github_rerun_workflow_job": ({"actions":"write"}, "POST", "/actions/jobs/{job_id}/rerun", ("repository","job_id"), (), ()),
    "github_fetch_workflow_job_steps": ({"actions":"read"}, "GET", "/actions/jobs/{job_id}", ("repository","job_id"), (), ()),
    "github_fetch_commit_workflow_runs": ({"actions":"read"}, "GET", "/actions/runs", ("repository","head_sha"), ("per_page","page"), ()),
    "github_get_repo_collaborator_permission": ({"administration":"read"}, "GET", "/collaborators/{username}/permission", ("repository","username"), (), ()),
    "github_get_profile": ({"metadata":"read"}, "GET", "/users/{username}", ("username",), (), ()),
    "github_list_recent_issues": ({"issues":"read"}, "GET", "/issues", ("repository",), ("state","sort","direction","per_page","page"), ()),
    "github_fetch_issue_comments": ({"issues":"read"}, "GET", "/issues/{number}/comments", ("repository","number"), ("per_page","page"), ()),
    "github_fetch_pr_comments": ({"pull_requests":"read"}, "GET", "/pulls/{number}/comments", ("repository","number"), ("per_page","page"), ()),

    "github_get_pr_reactions": ({"issues":"read"}, "GET", "/issues/{number}/reactions", ("repository","number"), ("per_page","page"), ()),
    "github_get_issue_comment_reactions": ({"issues":"read"}, "GET", "/issues/comments/{comment_id}/reactions", ("repository","comment_id"), ("per_page","page"), ()),
    "github_get_pr_review_comment_reactions": ({"pull_requests":"read"}, "GET", "/pulls/comments/{comment_id}/reactions", ("repository","comment_id"), ("per_page","page"), ()),

    "github_get_users_recent_prs_in_repo": ({"pull_requests":"read"}, "GET", "/pulls", ("repository",), ("state","sort","direction","per_page","page"), ()),
    "github_list_user_orgs": ({"metadata":"read"}, "GET", "/users/{username}/orgs", ("username",), ("per_page","page"), ()),

    "github_list_pull_request_review_threads": ({"pull_requests":"read"}, "POST", "/graphql", ("repository","number"), ("cursor",), ()),
    "github_resolve_review_thread": ({"pull_requests":"write"}, "POST", "/graphql", ("thread_id",), (), ()),
    "github_unresolve_review_thread": ({"pull_requests":"write"}, "POST", "/graphql", ("thread_id",), (), ()),
    "github_enable_auto_merge": ({"pull_requests":"write"}, "POST", "/graphql", ("pull_request_id",), ("merge_method",), ()),
    "github_remove_reaction_from_issue_comment": ({"issues":"write"}, "DELETE", "/issues/comments/{comment_id}/reactions/{reaction_id}", ("repository","comment_id","reaction_id"), (), ()),
    "github_remove_reaction_from_pr": ({"issues":"write"}, "DELETE", "/issues/{number}/reactions/{reaction_id}", ("repository","number","reaction_id"), (), ()),
    "github_remove_reaction_from_pr_review_comment": ({"pull_requests":"write"}, "DELETE", "/pulls/comments/{comment_id}/reactions/{reaction_id}", ("repository","comment_id","reaction_id"), (), ()),

    "github_fetch": ({"contents":"read"}, "GET", "/__safe_fetch__", ("url",), ("max_bytes","offset","max_chars"), ()),
    "github_download_user_content": ({"contents":"read"}, "GET", "/__safe_download__", ("url",), ("source_url","max_bytes"), ()),

    "github_list_repositories_by_installation": ({"metadata":"read"}, "GET", "/installation/repositories", (), ("per_page","page"), ()),
    "github_search_installed_repositories_v2": ({"metadata":"read"}, "GET", "/installation/repositories", (), ("query","limit","page","owner_prefix","include_archived"), ()),
    "github_search_installed_repositories_streaming": ({"metadata":"read"}, "GET", "/installation/repositories", (), ("query","limit","next_token"), ()),
    "github_search_repositories": ({"metadata":"read"}, "GET", "/search/repositories", ("query",), ("org","per_page","page"), ()),
}

# GraphQL queries use HTTP POST too; classify the validated operation, not its transport verb.
READ_ONLY_POST_TOOLS = {"github_list_pull_request_review_threads"}
WRITE_TOOLS = {name for name, spec in OPS.items() if spec[1] != "GET" and name not in READ_ONLY_POST_TOOLS}

_TEXT_RESPONSE_CACHE: OrderedDict[tuple, tuple[float, str, dict[str, Any], int]] = OrderedDict()
_TEXT_RESPONSE_CACHE_BYTES = 0
_TEXT_RESPONSE_CACHE_LIMIT = 16 * 1024 * 1024
_TEXT_RESPONSE_CACHE_TTL = 120.0


def _decode_canonical_base64_blob(encoded_content: Any) -> tuple[bytes, str]:
    """Decode GitHub's Base64 blob while tolerating transport whitespace only."""
    encoded_blob = str(encoded_content or "")
    # GitHub may wrap Base64 with literal escaped newlines or ASCII whitespace.
    encoded_blob = encoded_blob.replace("\\n", "").translate(
        str.maketrans("", "", " \t\r\n")
    )
    decoded = base64.b64decode(encoded_blob, validate=True)
    return decoded, decoded.decode("utf-8", errors="strict")


def _text_cache_get(key: tuple):
    global _TEXT_RESPONSE_CACHE_BYTES
    item = _TEXT_RESPONSE_CACHE.get(key)
    if item is None:
        return None
    expires_at, content, metadata, weight = item
    if expires_at <= time.monotonic():
        _TEXT_RESPONSE_CACHE.pop(key, None)
        _TEXT_RESPONSE_CACHE_BYTES = max(0, _TEXT_RESPONSE_CACHE_BYTES - weight)
        return None
    _TEXT_RESPONSE_CACHE.move_to_end(key)
    return content, metadata


def _text_cache_set(key: tuple, content: str, metadata: dict[str, Any]) -> None:
    global _TEXT_RESPONSE_CACHE_BYTES
    weight = len(content.encode("utf-8"))
    if not weight or weight > _TEXT_RESPONSE_CACHE_LIMIT:
        return
    old = _TEXT_RESPONSE_CACHE.pop(key, None)
    if old is not None:
        _TEXT_RESPONSE_CACHE_BYTES = max(0, _TEXT_RESPONSE_CACHE_BYTES - old[3])
    while _TEXT_RESPONSE_CACHE and _TEXT_RESPONSE_CACHE_BYTES + weight > _TEXT_RESPONSE_CACHE_LIMIT:
        _, removed = _TEXT_RESPONSE_CACHE.popitem(last=False)
        _TEXT_RESPONSE_CACHE_BYTES = max(0, _TEXT_RESPONSE_CACHE_BYTES - removed[3])
    _TEXT_RESPONSE_CACHE[key] = (time.monotonic() + _TEXT_RESPONSE_CACHE_TTL, content, dict(metadata), weight)
    _TEXT_RESPONSE_CACHE_BYTES += weight


async def _read_complete_response_body(response: Any, limit: int, operation: str) -> bytes:
    """Shared bounded EOF reader; Content-Length is compared only for identity bodies."""
    return await _read_app_complete_response_body(response, limit, operation)


def _text_response_segment(name: str, content: str, metadata: dict[str, Any],
                           offset: int, max_chars: int) -> dict[str, Any]:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0 or offset > len(content):
        raise ValueError("Offset respons GitHub harus berada dalam rentang konten.")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 1000 <= max_chars <= 25000:
        raise ValueError("max_chars harus integer 1.000–25.000.")
    end = min(len(content), offset + max_chars)
    segment = content[offset:end]
    return {
        "operation": name,
        "logs" if name == "github_get_workflow_job_logs" else "diff": segment,
        "offset": offset, "next_offset": end if end < len(content) else None,
        "returned_chars": len(segment), "total_chars": len(content),
        "complete": end >= len(content), "truncated": end < len(content),
        "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        **metadata,
    }

def _schema_for(name: str, spec: tuple) -> dict[str, Any]:
    _, method, endpoint, required, optional, body = spec
    props: dict[str, Any] = {}
    for key in set(required + tuple(x for x in optional if x)):
        if key in {"recursive","draft","maintainer_can_modify","prerelease"}:
            props[key] = {"type":"boolean"}
        elif key == "timeout_seconds":
            props[key] = {"type":"integer","minimum":15,"maximum":300}
        elif key == "offset":
            props[key] = {"type":"integer","minimum":0}
        elif key == "max_chars":
            props[key] = {"type":"integer","minimum":1000,"maximum":25000}
        elif key == "max_bytes":
            props[key] = {"type":"integer","minimum":0,"maximum":4 * 1024 * 1024,"description":"0 uses the default limit; values 1–1023 normalize to 1024 bytes."}
        elif key in {"page","per_page","number","run_id","job_id","milestone","limit"}:
            props[key] = {"type":"integer","minimum":1,"maximum":100 if key in {"per_page","limit"} else 2147483647}
        elif key == "workflow_id":
            # GitHub accepts either a numeric workflow ID or a workflow filename such as android.yml.
            props[key] = {"type":"string","minLength":1,"maxLength":200}
        elif key == "next_token":
            props[key] = {
                "type":"string","minLength":1,"maxLength":64,
                "pattern":r"^(?:p[1-9][0-9]*:o(?:0|[1-9][0-9]*)|[1-9][0-9]*)$",
                "description":"Opaque continuation token returned by github_search_installed_repositories_streaming. Omit on the first call; on later calls pass the exact non-empty value returned. Stop when the response next_token is null. Keep query and limit unchanged between pages."
            }
        elif key in {"inputs"}:
            props[key] = {"type":"object","additionalProperties":{"type":"string"}}
        elif key == "tree":
            props[key] = {"type":"array","items":{"type":"object","properties":{
                "path":{"type":"string"},"mode":{"type":"string","enum":["100644","100755","040000","160000","120000"]},
                "type":{"type":"string","enum":["blob","tree","commit"]},"sha":{"type":"string"},"content":{"type":"string"}
            },"required":["path","mode","type"]}}
        elif key == "parents":
            props[key] = {"type":"array","items":{"type":"string","minLength":40,"maxLength":40}}
        elif key in {"labels","assignees","reviewers","team_reviewers"}:
            props[key] = {"type":"array","items":{"type":"string"}}
        elif key == "force":
            props[key] = {"type":"boolean"}
        elif key == "lock_reason":
            props[key] = {"type":"string","enum":["off-topic","too heated","resolved","spam"]}
        elif key == "direction":
            props[key] = {"type":"string","enum":["asc","desc"]}
        elif key == "sort":
            props[key] = {"type":"string","enum":["created","updated","comments"]}
        elif key == "merge_method":
            if name == "github_enable_auto_merge":
                # GraphQL PullRequestMergeMethod is an uppercase enum; unlike REST.
                props[key] = {"type":"string","enum":["MERGE","SQUASH","REBASE"],"default":"SQUASH"}
            else:
                props[key] = {"type":"string","enum":["merge","squash","rebase"],"default":"merge"}
        else:
            max_len = 10000 if key in {"body","query","message"} else 500
            props[key] = {"type":"string","minLength":1,"maxLength":max_len}
    description = f"GitHub {method} {endpoint}. Gunakan untuk operasi {name.removeprefix('github_').replace('_',' ')}. Operasi tulis perlu persetujuan eksplisit."
    if name in {"github_get_pr_diff", "github_fetch_pr_patch", "github_get_workflow_job_logs"}:
        description = (
            "Baca konten GitHub secara bertahap. Respons berisi offset, next_offset, "
            "total_chars, content_sha256, complete, dan truncated. Lanjutkan dengan "
            "offset=next_offset sampai complete=true; jangan menyimpulkan dari satu segmen."
        )
    elif name == "github_verify_file_integrity":
        description = "Ambil blob langsung dari GitHub Contents/Git Blob API tanpa memakai cache chunk, lalu hitung ulang UTF-8 byte length dan Git blob SHA-1 secara independen."
    elif name == "github_audit_file_integrity":
        description = "WAJIB gunakan tool ini untuk audit integritas file setelah pembacaan chunk. Satu pemanggilan menjalankan self-test adversarial reader produksi dan mengambil blob kanonis langsung dari GitHub tanpa cache chunk, lalu menghitung ulang UTF-8 byte length serta Git blob SHA-1. Read-only; tidak mengubah repository."
    elif name == "github_run_integrity_self_tests":
        description = "Jalankan self-test adversarial lokal pada reader GitHub produksi: tamper konten, byte UTF-8, SHA antar-chunk, chunk terlewat, EOF prematur, next_offset hilang, dan offset tidak maju. Tidak mengubah repository."
    elif name == "github_search_branches":
        description = "Cari nama branch di satu repository. Wajib isi repository dan query; hasil mendukung pagination."
    elif name == "github_get_repository_tree":
        description = (
            "Temukan file dan folder dalam repository. WAJIB gunakan saat user meminta mencari file "
            "tetapi belum memberi path. Isi repository=owner/name dan ref=branch/tag/SHA; gunakan "
            "recursive=true untuk inventaris file repository. Hasil memuat path setiap file/folder. "
            "Tool ini read-only dan tersedia untuk GitHub App maupun PAT."
        )
    elif name == "github_list_directory":
        description = (
            "Daftar isi direktori GitHub (termasuk root dengan path kosong) untuk menemukan path file "
            "yang belum diketahui. Isi repository=owner/name; path opsional; ref opsional. Gunakan "
            "sebelum meminta user menebak atau mengirim path. Tool ini read-only."
        )
    elif name == "github_search_code":
        description = (
            "Cari kode atau nama file pada repository yang diizinkan. Gunakan untuk menemukan file "
            "berdasarkan nama, fungsi, atau frasa saat path belum diketahui. Read-only."
        )
    elif name == "github_search_installed_repositories_streaming":
        description = (
            "Cari repository yang dapat diakses melalui instalasi GitHub dengan pagination streaming. "
            "Pada pemanggilan pertama, hilangkan next_token. Untuk melanjutkan, kirim ulang query dan limit "
            "yang sama serta teruskan nilai next_token persis seperti yang dikembalikan tool; jangan membuat "
            "atau mengubah token. Format cursor internal adalah p<page>:o<offset>. Hentikan saat next_token=null."
        )
    elif name == "github_fetch":
        description = ("Read-only fetch for allowlisted GitHub HTTPS endpoints. Actions job/run log redirects are "
                        "restricted to approved log-storage hosts, read to EOF, and returned in bounded "
                        "segments with offset/next_offset/complete metadata; pass offset to continue.")
    elif name == "github_download_user_content":
        description = "Download bounded content from allowlisted GitHub attachment hosts only. Returns UTF-8 text or base64 for small binary payloads; redirects and arbitrary hosts are blocked."
    return {"type":"function","name":name,
            "description":description,
            "parameters":{"type":"object","properties":props,"required":list(required)}}


def _normalize_merge_method(value: Any) -> str:
    """Normalize legacy uppercase merge-method arguments to GitHub REST casing."""
    normalized = str(value or "merge").strip().lower()
    if normalized not in {"merge", "squash", "rebase"}:
        raise ValueError("merge_method harus merge, squash, atau rebase.")
    return normalized

def extended_github_tools() -> list[dict[str, Any]]:
    return [_schema_for(name, spec) for name, spec in OPS.items()]

def is_extended_github_tool(name: str) -> bool:
    return name in OPS

def github_tool_permission(name: str) -> str:
    return "write" if name in WRITE_TOOLS else "read"

def _repo_base(value: Any) -> str:
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}",value) or ".." in value:
        raise ValueError("Nama repository harus owner/repository yang valid.")
    owner, repo = value.split("/",1)
    return f"{API}/repos/{quote(owner,safe='')}/{quote(repo,safe='')}"

def _safe_segment(value: Any, label: str) -> str:
    if isinstance(value,bool) or not isinstance(value,(str,int)) or not str(value).strip():
        raise ValueError(f"{label} tidak valid.")
    raw=str(value).strip()
    if len(raw)>500 or any(ord(ch)<32 for ch in raw) or raw in {".",".."}:
        raise ValueError(f"{label} tidak valid.")
    # Git refs and repository paths legitimately contain slashes (feature/foo).
    # Preserve those separators while rejecting traversal and empty path segments.
    if label in {"path", "branch", "ref", "base", "head", "tag"}:
        if any(part in {"", ".", ".."} for part in raw.split("/")):
            raise ValueError(f"{label} tidak valid.")
        return quote(raw, safe="/-._")
    return quote(raw, safe="-._")

async def _fetch_directory_entries_with_retry(
    session: aiohttp.ClientSession, url: str, headers: dict[str, str]
) -> list[dict[str, Any]]:
    """Retry one safe directory GET when GitHub returns an invalid JSON body with HTTP 200."""
    last_error: Exception | None = None
    for attempt in range(2):
        retry_body = False
        try:
            async with session.get(
                url, headers=headers, timeout=aiohttp.ClientTimeout(total=45),
                allow_redirects=False,
            ) as response:
                raw = await _read_complete_response_body(response, MAX_RESPONSE_BYTES, "github_list_directory")
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise RuntimeError("Respons daftar direktori GitHub melewati batas ukuran.")
                if response.status != 200:
                    raise RuntimeError(
                        f"GitHub github_list_directory gagal: HTTP {response.status}; "
                        f"request_id={_github_request_id(response)}"
                    )
                try:
                    data = _parse_github_json(raw, response, "github_list_directory")
                except RuntimeError as exc:
                    if attempt == 0 and any(
                        marker in str(exc)
                        for marker in ("non-JSON", "JSON tidak valid", "encoding bukan UTF-8")
                    ):
                        last_error = exc
                        retry_body = True
                    else:
                        raise
                if not retry_body:
                    if not isinstance(data, list):
                        raise RuntimeError("Path bukan direktori; gunakan github_read_file untuk file.")
                    return [
                        {"name": item.get("name"), "path": item.get("path"),
                         "type": item.get("type"), "size": item.get("size"),
                         "sha": item.get("sha")}
                        for item in data[:200] if isinstance(item, dict)
                    ]
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            if attempt != 0:
                raise RuntimeError(
                    "GitHub gagal membaca direktori setelah satu retry koneksi."
                ) from exc
            last_error = exc
            retry_body = True
        if retry_body:
            await asyncio.sleep(0.25)
            continue
    raise RuntimeError("GitHub directory read gagal setelah satu retry respons.") from last_error


async def execute_extended_github_tool(discord_user_id: int, name: str, args: dict[str,Any], session: aiohttp.ClientSession) -> dict[str,Any]:
    if name == "github_audit_file_integrity":
        if not isinstance(args, dict) or set(args) - {"repository", "path", "ref"}:
            raise ValueError("Argumen audit integritas GitHub tidak valid.")
        if not isinstance(args.get("repository"), str) or not args["repository"].strip():
            raise ValueError("Repository wajib diisi untuk audit integritas GitHub.")
        if not isinstance(args.get("path"), str) or not args["path"].strip():
            raise ValueError("Path wajib diisi untuk audit integritas GitHub.")
        from clouzer_github_read import run_github_integrity_self_tests
        self_tests = await run_github_integrity_self_tests()
        canonical = await execute_extended_github_tool(
            discord_user_id, "github_verify_file_integrity", dict(args), session
        )
        all_passed = bool(self_tests.get("all_passed") is True and canonical.get("sha_match") is True
                          and canonical.get("complete") is True and canonical.get("utf8_valid") is True)
        return {
            "repository": args["repository"], "path": args["path"],
            "canonical_verification": canonical,
            "reader_self_tests": self_tests,
            "self_tests_executed": self_tests.get("executed", 0),
            "self_tests_passed": self_tests.get("passed", 0),
            "self_tests_failed": self_tests.get("failed", 0),
            "all_passed": all_passed,
            "mutations": 0,
        }
    if name == "github_run_integrity_self_tests":
        from clouzer_github_read import run_github_integrity_self_tests
        return await run_github_integrity_self_tests()
    # Normalize legacy model/tool-call casing before validation and REST serialization.
    # GitHub REST accepts only lowercase merge, squash, or rebase.
    if name == "github_merge_pull_request" and isinstance(args, dict):
        args = {**args, "merge_method": _normalize_merge_method(args.get("merge_method"))}
    spec=OPS[name]
    permissions, method, endpoint, required, optional, body_fields=spec
    if not isinstance(args,dict) or set(args)-set(required)-{x for x in optional if x}:
        raise ValueError("Argumen GitHub memuat field yang tidak diizinkan.")
    missing=[key for key in required if key not in args or args[key] is None or args[key]==""]
    if missing:
        raise ValueError("Argumen wajib belum ada: "+", ".join(missing))
    token_permissions = dict(permissions)
    if name == "github_download_user_content":
        token_permissions.update({"issues":"read","pull_requests":"read"})
    if name == "github_fetch":
        fetch_path = urlsplit(str(args.get("url") or "")).path
        if "/issues" in fetch_path:
            token_permissions["issues"] = "read"
        elif "/pulls" in fetch_path:
            token_permissions["pull_requests"] = "read"
        elif "/actions" in fetch_path:
            token_permissions["actions"] = "read"
        elif "/check-runs" in fetch_path:
            token_permissions["checks"] = "read"
        elif "/status" in fetch_path:
            token_permissions["statuses"] = "read"
    if name == "github_delete_file" and str(args.get("path") or "").lstrip("/").startswith(".github/workflows/"):
        token_permissions["workflows"] = "write"
    token=await _installation_token_with_permissions(discord_user_id,session,token_permissions)
    headers=_headers(token)
    if name == "github_search_branches":
        repository_url = _repo_base(args["repository"])
        query_text = str(args["query"]).strip().casefold()
        if not query_text:
            raise ValueError("Query pencarian branch tidak boleh kosong.")
        page = args.get("page", 1)
        per_page = args.get("per_page", 100)
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("page branch harus integer positif.")
        if isinstance(per_page, bool) or not isinstance(per_page, int) or not 1 <= per_page <= 100:
            raise ValueError("per_page branch harus integer 1–100.")
        branch_url = repository_url + "/branches?" + urlencode({"per_page": per_page, "page": page})
        async with session.get(branch_url, headers=headers, timeout=aiohttp.ClientTimeout(total=25),
                               allow_redirects=False) as response:
            raw = await _read_complete_response_body(response, MAX_RESPONSE_BYTES, name)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise RuntimeError("Daftar branch GitHub melewati batas respons.")
            if response.status != 200:
                raise RuntimeError(
                    f"GitHub gagal mencari branch (HTTP {response.status}; "
                    f"request_id={_github_request_id(response)})."
                )
            data = _parse_github_json(raw, response, name)
            link_header = str(response.headers.get("Link", ""))

        if not isinstance(data, list):
            raise RuntimeError("GitHub mengembalikan daftar branch dengan schema tidak valid.")
        branches = [
            {"name": item.get("name"), "protected": item.get("protected"),
             "commit_sha": (item.get("commit") or {}).get("sha")}
            for item in data if isinstance(item, dict)
            and query_text in str(item.get("name") or "").casefold()
        ]
        has_more = 'rel="next"' in link_header or (not link_header and len(data) == per_page)
        return {"repository": args["repository"], "query": args["query"], "branches": branches,
                "count": len(branches), "page": page, "per_page": per_page,
                "source_count": len(data), "has_more": has_more}
    if name in {"github_list_repositories_by_installation","github_search_installed_repositories_v2",
                "github_search_installed_repositories_streaming"}:
        page = args.get("page", 1)
        limit = args.get("limit", args.get("per_page", 100))
        start_offset = 0
        if name == "github_search_installed_repositories_streaming":
            raw_token = args.get("next_token")
            # None/omitted means the first page. Empty strings and non-strings are
            # malformed cursors and must not silently restart the search.
            if raw_token is not None:
                if not isinstance(raw_token, str) or not raw_token or len(raw_token) > 64:
                    raise ValueError("next_token repository tidak valid.")
                match = re.fullmatch(r"p([1-9][0-9]*):o(0|[1-9][0-9]*)", raw_token)
                if match:
                    page, start_offset = int(match.group(1)), int(match.group(2))
                    if page > 2147483647 or start_offset >= 100:
                        raise ValueError("next_token repository tidak valid.")
                elif raw_token.isascii() and raw_token.isdigit() and int(raw_token) > 0:
                    # Keep compatibility with legacy page-only cursors.
                    page = int(raw_token)
                    if page > 2147483647:
                        raise ValueError("next_token repository tidak valid.")
                else:
                    raise ValueError("next_token repository tidak valid.")
        if isinstance(page, bool) or not isinstance(page, int) or page < 1:
            raise ValueError("page repository harus integer positif.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("limit repository harus integer 1–100.")
        matches = []
        scanned = 0
        next_token = None
        max_pages = 10 if name != "github_list_repositories_by_installation" else 1
        for page_index in range(page, page + max_pages):
            list_url = API + f"/installation/repositories?per_page=100&page={page_index}"
            async with session.get(list_url, headers=headers, timeout=aiohttp.ClientTimeout(total=25),
                                   allow_redirects=False) as response:
                raw = await _read_complete_response_body(response, MAX_RESPONSE_BYTES, name)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise RuntimeError("Daftar repository instalasi melewati batas respons.")
                if response.status != 200:
                    raise RuntimeError(
                        f"GitHub gagal membaca repository instalasi (HTTP {response.status}; "
                        f"request_id={_github_request_id(response)})."
                    )
                data = _parse_github_json(raw, response, name)
                link_header = str(response.headers.get("Link", ""))
            if not isinstance(data, dict) or not isinstance(data.get("repositories"), list):
                raise RuntimeError("GitHub mengembalikan daftar repository dengan schema tidak valid.")
            items = data["repositories"]
            if name == "github_search_installed_repositories_streaming":
                total_count = data.get("total_count")
                if 'rel="next"' in link_header:
                    page_has_more = True
                elif link_header:
                    page_has_more = False
                elif isinstance(total_count, int) and not isinstance(total_count, bool) and total_count >= 0:
                    page_has_more = page_index * 100 < total_count
                else:
                    # Older/mocked API responses may omit both Link and total_count.
                    page_has_more = len(items) == 100
            else:
                page_has_more = len(items) == 100
            scanned += len(items)
            query = str(args.get("query") or "").casefold()
            owner_prefix = str(args.get("owner_prefix") or "").casefold()
            for item_index, item in enumerate(items):
                if page_index == page and item_index < start_offset:
                    continue
                if not isinstance(item, dict):
                    continue
                full_name = str(item.get("full_name") or "")
                owner = str((item.get("owner") or {}).get("login") or "")
                haystack = (full_name + " " + str(item.get("description") or "") + " " + owner).casefold()
                if query and query not in haystack:
                    continue
                if owner_prefix and not owner.startswith(owner_prefix):
                    continue
                if args.get("include_archived") is False and item.get("archived") is True:
                    continue
                matches.append({"full_name": full_name, "name": item.get("name"), "private": item.get("private"),
                                "default_branch": item.get("default_branch"), "description": item.get("description"),
                                "owner": owner, "archived": item.get("archived")})
                if len(matches) >= limit:
                    if name == "github_search_installed_repositories_streaming":
                        if item_index + 1 < len(items):
                            next_token = f"p{page_index}:o{item_index + 1}"
                        elif page_has_more:
                            next_token = f"p{page_index + 1}:o0"
                    break
            if len(matches) >= limit:
                break
            if not page_has_more:
                break
            if name == "github_search_installed_repositories_streaming":
                next_token = f"p{page_index + 1}:o0"
        return {"repositories": matches[:limit], "count": len(matches[:limit]), "scanned": scanned,
                "next_token": next_token if name == "github_search_installed_repositories_streaming" else None,
                "has_more": next_token is not None, "page": page}
    if name in {"github_fetch","github_download_user_content"}:
        current_url = str(args["url"])
        parsed = urlsplit(current_url)
        allowed_hosts = (
            {"api.github.com","raw.githubusercontent.com"}
            if name == "github_fetch"
            else {"github.com","raw.githubusercontent.com","user-images.githubusercontent.com",
                  "objects.githubusercontent.com","private-user-images.githubusercontent.com"}
        )
        def _valid_github_url(candidate):
            part = urlsplit(candidate)
            return (part.scheme == "https" and part.hostname in allowed_hosts
                    and not part.username and not part.password and part.port in (None,443)
                    and part.path.startswith("/"))
        if not _valid_github_url(current_url):
            raise ValueError("URL harus HTTPS dan berasal dari host GitHub yang diizinkan.")
        if name == "github_fetch" and parsed.hostname == "api.github.com":
            if not (parsed.path.startswith(("/repos/","/search/","/users/")) or parsed.path == "/rate_limit"):
                raise ValueError("github_fetch hanya mengizinkan endpoint REST baca yang aman.")
        if name == "github_download_user_content" and parsed.hostname == "github.com":
            if not parsed.path.startswith("/user-attachments/assets/"):
                raise ValueError("URL github.com harus berupa user-attachments/assets.")
            source = urlsplit(str(args.get("source_url") or ""))
            if (source.scheme != "https" or source.hostname != "github.com"
                    or not ("/pull/" in source.path or "/issues/" in source.path)):
                raise ValueError("source_url wajib berupa tautan PR atau issue GitHub asal attachment.")
        limit_default = 512 * 1024
        hard_limit = 4 * 1024 * 1024
        limit = args.get("max_bytes",limit_default)
        if limit is None:
            limit = limit_default
        if isinstance(limit,bool) or not isinstance(limit,int) or limit < 0:
            raise ValueError("max_bytes harus bilangan bulat non-negatif.")
        # Older model/tool schemas allowed values below 1 KiB. Normalize those
        # requests instead of failing an otherwise valid read at runtime.
        limit = limit_default if limit == 0 else max(1024, min(limit, hard_limit))
        response = None
        original_path = parsed.path
        actions_log_endpoint = (
            name == "github_fetch"
            and parsed.hostname == "api.github.com"
            and re.fullmatch(
                r"/repos/[^/]+/[^/]+/actions/(?:jobs|runs)/[0-9]+/logs",
                original_path,
            ) is not None
        )
        request_headers = dict(headers)
        for redirect_count in range(4):
            context = session.get(current_url,headers=request_headers,timeout=aiohttp.ClientTimeout(total=45),
                                  allow_redirects=False)
            async with context as response:
                if response.status in {301,302,303,307,308}:
                    location = response.headers.get("Location")
                    if not location or redirect_count >= 3:
                        raise RuntimeError("Redirect GitHub tidak valid atau melebihi batas.")
                    next_url = urljoin(current_url,location)
                    next_parts = urlsplit(next_url)
                    if name == "github_download_user_content":
                        redirect_valid = _valid_github_url(next_url)
                    elif actions_log_endpoint:
                        redirect_host = (next_parts.hostname or "").lower()
                        redirect_valid = (
                            next_parts.scheme == "https"
                            and not next_parts.username and not next_parts.password
                            and next_parts.port in (None,443)
                            and (
                                redirect_host.endswith(".blob.core.windows.net")
                                or redirect_host.endswith(".actions.githubusercontent.com")
                            )
                        )
                    else:
                        redirect_valid = False
                    if not redirect_valid:
                        raise RuntimeError("Redirect GitHub menuju host/endpoint di luar allowlist.")
                    # Never forward the GitHub installation token to signed external log storage.
                    if (urlsplit(current_url).hostname or "").lower() != (next_parts.hostname or "").lower():
                        request_headers.pop("Authorization", None)
                        request_headers.pop("authorization", None)
                    current_url = next_url
                    continue
                if response.status != 200:
                    raise RuntimeError(f"GitHub fetch gagal (HTTP {response.status}; request_id={_github_request_id(response)}).")
                # github_fetch's max_bytes is a hint, not a reason to abort a valid
                # read. API trees, diffs, and search pages can exceed the default
                # estimate. Expand only within a strict 4 MiB ceiling; attachments
                # continue to honor their explicit caller-supplied limit.
                effective_limit = limit
                if name == "github_fetch":
                    hard_limit = 4 * 1024 * 1024
                    try:
                        advertised_size = int(response.headers.get("Content-Length") or 0)
                    except (TypeError, ValueError):
                        advertised_size = 0
                    content_encoding = str(response.headers.get("Content-Encoding") or "identity").strip().lower()
                    if content_encoding not in {"", "identity"}:
                        # aiohttp yields decompressed bytes, while Content-Length describes
                        # the compressed wire body. Do not under-budget a valid decoded response.
                        advertised_size = 0
                    effective_limit = min(hard_limit, max(limit, advertised_size or hard_limit))
                    if advertised_size > hard_limit:
                        raise RuntimeError(
                            "Respons GitHub lebih besar dari batas aman 4 MiB; gunakan endpoint "
                            "lebih spesifik atau paginasi agar hasil tidak terpotong."
                        )
                raw = await _read_complete_response_body(response, effective_limit, name)
                if len(raw) > effective_limit:
                    raise RuntimeError(
                        f"Konten GitHub melebihi batas aman {effective_limit:,} byte; "
                        "gunakan endpoint lebih spesifik atau paginasi."
                    )
                content_type = str(response.headers.get("Content-Type","application/octet-stream"))[:120]
                try:
                    decoded = raw.decode("utf-8")
                    if actions_log_endpoint:
                        metadata = {"url": str(response.url), "content_type": content_type,
                                    "source_bytes": len(raw), "source_complete": True, "encoding": "utf-8"}
                        return _text_response_segment("github_get_workflow_job_logs", decoded, metadata,
                                                      args.get("offset", 0), args.get("max_chars", 12000))
                    return {"url":str(response.url),"content_type":content_type,"content":decoded,"encoding":"utf-8"}
                except UnicodeDecodeError:
                    import base64 as _base64
                    encoded = _base64.b64encode(raw).decode("ascii")
                    if actions_log_endpoint:
                        metadata = {"url": str(response.url), "content_type": content_type,
                                    "source_bytes": len(raw), "source_complete": True, "encoding": "base64"}
                        return _text_response_segment("github_get_workflow_job_logs", encoded, metadata,
                                                      args.get("offset", 0), args.get("max_chars", 12000))
                    return {"url":str(response.url),"content_type":content_type,
                            "content":encoded,"encoding":"base64"}
        raise RuntimeError("Unduhan attachment GitHub tidak selesai.")
    if name in {"github_list_pull_request_review_threads","github_resolve_review_thread",
                "github_unresolve_review_thread","github_enable_auto_merge"}:
        owner_repo = str(args.get("repository") or "").split("/", 1)
        if name == "github_list_pull_request_review_threads":
            if len(owner_repo) != 2:
                raise ValueError("Repository harus owner/repository.")
            query_text = """query($owner:String!,$name:String!,$number:Int!,$cursor:String){
              repository(owner:$owner,name:$name){pullRequest(number:$number){
                reviewThreads(first:100,after:$cursor){nodes{id,isResolved,path,line,comments(first:100){nodes{id,body,author{login},createdAt,updatedAt,originalLine}}}
                pageInfo{hasNextPage,endCursor}}}}}"""
            variables = {"owner":owner_repo[0],"name":owner_repo[1],"number":int(args["number"]),
                         "cursor":args.get("cursor")}
        elif name in {"github_resolve_review_thread","github_unresolve_review_thread"}:
            action = "resolveReviewThread" if name == "github_resolve_review_thread" else "unresolveReviewThread"
            query_text = f"""mutation($threadId:ID!){{{action}(input:{{threadId:$threadId}}){{thread{{id,isResolved}}}}}}"""
            variables = {"threadId":args["thread_id"]}
        else:
            query_text = """mutation($pullRequestId:ID!,$mergeMethod:PullRequestMergeMethod!){
              enablePullRequestAutoMerge(input:{pullRequestId:$pullRequestId,mergeMethod:$mergeMethod}){
                pullRequest{autoMergeRequest{enabledAt,mergeMethod}}}}"""
            variables = {"pullRequestId":args["pull_request_id"],
                         "mergeMethod":args.get("merge_method","SQUASH")}
        async with session.post(API + "/graphql", headers={**headers,"Content-Type":"application/json"},
                                json={"query":query_text,"variables":variables},
                                timeout=aiohttp.ClientTimeout(total=45),allow_redirects=False) as response:
            raw = await _read_complete_response_body(response, MAX_RESPONSE_BYTES, name)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise RuntimeError("Respons GraphQL GitHub melewati batas ukuran.")
            if response.status != 200:
                raise RuntimeError(f"GitHub GraphQL gagal (HTTP {response.status}; request_id={_github_request_id(response)}).")
            data = _parse_github_json(raw,response,name)
            if not isinstance(data,dict) or data.get("errors"):
                errors = data.get("errors") if isinstance(data,dict) else None
                raise RuntimeError("GitHub GraphQL mengembalikan error: " + json.dumps(errors,ensure_ascii=False)[:1000])
            return {"operation":name,"data":data.get("data")}
    if name in {"github_delete_file", "github_delete_branch", "github_update_ref"}:
        repository_url = _repo_base(args["repository"])
        async with session.get(
            repository_url, headers=headers, timeout=aiohttp.ClientTimeout(total=25),
            allow_redirects=False,
        ) as repository_response:
            repository_raw = await _read_complete_response_body(repository_response, MAX_RESPONSE_BYTES, "default branch")
            if len(repository_raw) > MAX_RESPONSE_BYTES:
                raise RuntimeError("Respons metadata repository GitHub melewati batas ukuran.")
            if repository_response.status != 200:
                raise RuntimeError(
                    f"Gagal memeriksa default branch sebelum penghapusan (HTTP {repository_response.status}; "
                    f"request_id={_github_request_id(repository_response)})."
                )
            repository_info = _parse_github_json(repository_raw, repository_response, "default branch")
        default_branch = repository_info.get("default_branch") if isinstance(repository_info, dict) else None
        target_branch = args.get("branch")
        if not isinstance(default_branch, str) or not default_branch:
            raise RuntimeError("GitHub tidak mengembalikan default branch yang valid; penghapusan dibatalkan.")
        if target_branch == default_branch:
            raise ValueError("Clouzer tidak boleh menghapus atau memindahkan ref branch default repository.")
    if name=="github_wait_for_workflow_run":
        timeout_seconds=args.get("timeout_seconds",180)
        if isinstance(timeout_seconds,bool) or not isinstance(timeout_seconds,int) or not 15<=timeout_seconds<=300:
            raise ValueError("timeout_seconds harus antara 15 dan 300.")
        base=_repo_base(args["repository"])
        deadline=asyncio.get_running_loop().time()+timeout_seconds
        last={}
        while asyncio.get_running_loop().time() < deadline:
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            if remaining <= 0:
                break
            async with session.get(
                base + "/actions/runs/" + _safe_segment(args["run_id"], "run_id"),
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=min(25.0, remaining)),
                allow_redirects=False,
            ) as response:
                raw = await _read_complete_response_body(response, MAX_RESPONSE_BYTES, name)
                if response.status != 200:
                    raise RuntimeError(
                        f"GitHub gagal membaca workflow run (HTTP {response.status}; request_id={_github_request_id(response)})."
                    )
                last = _parse_github_json(raw, response, name)
            if not isinstance(last, dict):
                raise RuntimeError("GitHub workflow run response tidak sesuai schema.")
            if last.get("status") == "completed":
                return {
                    "run_id": last.get("id"), "status": last.get("status"),
                    "conclusion": last.get("conclusion"), "html_url": last.get("html_url"),
                    "workflow_name": last.get("name"), "head_branch": last.get("head_branch"),
                    "head_sha": last.get("head_sha"), "completed": True,
                }
            await asyncio.sleep(min(8.0, max(0.0, deadline - asyncio.get_running_loop().time())))
        return {"run_id":last.get("id"),"status":last.get("status"),"conclusion":last.get("conclusion"),
                "html_url":last.get("html_url"),"completed":False,"timed_out":True}
    base=API if name in {"github_get_rate_limit","github_get_profile","github_list_user_orgs","github_fetch","github_download_user_content","github_search_code","github_search_branches","github_search_commits","github_search_issues","github_search_pull_requests","github_search_repositories"} else _repo_base(args.get("repository"))
    path=endpoint
    for key in re.findall(r"\{([a-z_]+)\}",endpoint):
        if key=="path" and not args.get("path"):
            path=path.replace("/{"+key+"}","")
        else:
            path=path.replace("{"+key+"}",_safe_segment(args[key],key))
    url=base+path
    query={}
    for key in optional:
        if not key or key in body_fields or key not in args or args[key] is None: continue
        if name == "github_get_repository_tree" and key == "recursive" and args[key] is False:
            # Git Trees API requests recursion only with recursive=1; omit false.
            continue
        value=args[key]
        if isinstance(value,bool):
            value="1" if value else "0"
        elif isinstance(value, list):
            # GitHub REST accepts comma-separated values for labels/assignees.
            if any(not isinstance(item, (str, int)) or isinstance(item, bool) for item in value):
                raise ValueError(f"Nilai {key} harus berupa daftar teks/angka.")
            value=",".join(str(item) for item in value)
        if isinstance(value,(str,int)):
            query[key]=str(value)
    if name=="github_list_commits" and args.get("branch"):
        query["sha"]=str(args["branch"])
        query.pop("branch",None)
    if name == "github_fetch_commit_workflow_runs":
        query["head_sha"] = str(args["head_sha"])
    if name in {"github_search_code","github_search_branches","github_search_commits","github_search_issues","github_search_pull_requests","github_search_repositories"}:
        q=str(args["query"])
        if name == "github_search_repositories" and args.get("org"):
            q += " org:" + str(args["org"])
        if args.get("repository"): q += " repo:"+str(args["repository"])
        if name=="github_search_pull_requests" and "is:pr" not in q: q += " is:pr"
        if name=="github_search_issues" and "is:issue" not in q: q += " is:issue"
        query["q"]=q
    if query: url += "?"+urlencode(query)
    text_cache_key = (
        int(discord_user_id), name, str(args.get("repository") or "").casefold(),
        str(args.get("number") or args.get("job_id") or ""),
    )
    if name in {"github_get_pr_diff", "github_fetch_pr_patch", "github_get_workflow_job_logs"}:
        cached_text = _text_cache_get(text_cache_key)
        if cached_text is not None:
            cached_content, cached_metadata = cached_text
            return _text_response_segment(
                name, cached_content, cached_metadata,
                args.get("offset", 0), args.get("max_chars", 25000),
            )
    if name == "github_list_directory":
        return {"entries": await _fetch_directory_entries_with_retry(session, url, headers)}
    payload={key:args[key] for key in body_fields if key in args and key}
    if method=="POST" and name=="github_dispatch_workflow":
        payload={"ref":args["ref"],"inputs":args.get("inputs") or {}}
    if method=="POST" and name=="github_create_tag_ref":
        payload={"ref":"refs/tags/"+str(args["tag"]).removeprefix("refs/tags/"),"sha":args["sha"]}
    if method=="POST" and name=="github_create_pull_request":
        payload={k:v for k,v in payload.items() if v is not None}
    if method=="DELETE":
        payload={k:args[k] for k in body_fields if k in args}
    if name in {"github_get_pr_diff","github_fetch_pr_patch"}:
        headers = {**headers, "Accept": "application/vnd.github.diff" if name == "github_get_pr_diff" else "application/vnd.github.patch"}
    req=getattr(session,method.lower())
    response_limit = (
        20 * 1024 * 1024 if name in {"github_download_workflow_artifact", "github_get_workflow_job_logs"}
        else (8 * 1024 * 1024 if name in {"github_get_pr_diff", "github_fetch_pr_patch"} else MAX_RESPONSE_BYTES)
    )
    if name in {"github_get_workflow_job_logs", "github_download_workflow_artifact"}:
        current_url = url
        request_headers = dict(headers)
        for redirect_count in range(4):
            async with session.get(
                current_url, headers=request_headers, timeout=aiohttp.ClientTimeout(total=45),
                allow_redirects=False,
            ) as response:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location or redirect_count >= 3:
                        raise RuntimeError("Redirect GitHub Actions tidak valid atau melebihi batas.")
                    next_url = urljoin(current_url, location)
                    next_parts = urlsplit(next_url)
                    next_host = (next_parts.hostname or "").lower()
                    redirect_valid = (
                        next_parts.scheme == "https"
                        and not next_parts.username and not next_parts.password
                        and next_parts.port in (None, 443)
                        and (
                            next_host.endswith(".blob.core.windows.net")
                            or next_host.endswith(".actions.githubusercontent.com")
                        )
                    )
                    if not redirect_valid:
                        raise RuntimeError("Redirect GitHub Actions menuju host di luar allowlist.")
                    if (urlsplit(current_url).hostname or "").lower() != next_host:
                        request_headers.pop("Authorization", None)
                        request_headers.pop("authorization", None)
                    current_url = next_url
                    continue
                if response.status != 200:
                    raise RuntimeError(f"GitHub {name} gagal (HTTP {response.status}; request_id={_github_request_id(response)}).")
                raw = await _read_complete_response_body(response, response_limit, name)
                break
        else:
            raise RuntimeError("Unduhan GitHub Actions tidak selesai setelah redirect.")
    else:
        async with req(
            url, headers={**headers, **({"Content-Type": "application/json"} if payload else {})},
            json=payload if payload else None, timeout=aiohttp.ClientTimeout(total=45),
            allow_redirects=False,
        ) as response:
            raw = await _read_complete_response_body(response, response_limit, name)
    if name in {"github_get_pr_diff", "github_fetch_pr_patch"}:
        if response.status != 200:
            raise RuntimeError(
                f"GitHub gagal mengambil diff PR (HTTP {response.status}; "
                f"request_id={_github_request_id(response)})."
            )
        try:
            full_text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise RuntimeError(
                f"Diff PR bukan UTF-8 valid (byte_offset={exc.start}; "
                f"request_id={_github_request_id(response)})."
            ) from exc
        metadata = {"source_bytes": len(raw), "source_complete": True}
        _text_cache_set(text_cache_key, full_text, metadata)
        return _text_response_segment(
            name, full_text, metadata, args.get("offset", 0), args.get("max_chars", 25000)
        )
    if name == "github_download_workflow_artifact":
        if response.status != 200:
            raise RuntimeError(f"GitHub gagal mengunduh artifact (HTTP {response.status}; request_id={_github_request_id(response)}).")
        files = []
        total_uncompressed = 0
        text_budget = 500_000
        text_exts = {".txt",".log",".json",".xml",".yaml",".yml",".md",".csv",".html",".js",".py",".kt",".java",".gradle",".toml",".ini",".properties",".sh"}
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                for item in archive.infolist()[:100]:
                    if item.is_dir():
                        continue
                    total_uncompressed += max(0, int(item.file_size or 0))
                    record = {"path":item.filename[:500],"size_bytes":int(item.file_size or 0)}
                    suffix = item.filename.rsplit(".",1)[-1].lower() if "." in item.filename else ""
                    if "." + suffix in text_exts and item.file_size <= 2 * 1024 * 1024 and text_budget > 0:
                        content = archive.read(item)
                        decoded = content.decode("utf-8",errors="replace")
                        preview = decoded[:min(100_000,text_budget)]
                        record["text"] = preview
                        record["truncated"] = len(decoded) > len(preview)
                        text_budget -= len(preview)
                    files.append(record)
                    if len(files) >= 100 or total_uncompressed >= 20 * 1024 * 1024:
                        break
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            raise RuntimeError("Artifact GitHub bukan ZIP valid atau gagal diekstrak dengan aman.") from exc
        return {"artifact_id":args["artifact_id"],"download_url":str(response.url),
                "archive_bytes":len(raw),"files":files,
                "truncated":len(files) >= 100 or total_uncompressed >= 20 * 1024 * 1024,
                "note":"File teks diekstrak terbatas untuk inspeksi; file biner ditampilkan sebagai metadata."}
    if name == "github_dispatch_workflow":
        expected_status = {204}
    elif name == "github_cancel_workflow_run":
        expected_status = {202}
    elif name in {"github_rerun_workflow_run", "github_rerun_failed_workflow_run", "github_rerun_workflow_job"}:
        expected_status = {201}
    elif name == "github_lock_issue_conversation":
        expected_status = {204}
    elif method == "GET":
        expected_status = {200}
    elif method == "DELETE":
        expected_status = {200, 204}
    else:
        expected_status = {200, 201}
    if response.status not in expected_status:
        try: detail=str(json.loads(raw.decode("utf-8")).get("message") or "")[:180]
        except Exception: detail=""
        raise RuntimeError(f"GitHub {name} gagal: HTTP {response.status}; request_id={_github_request_id(response)}"+(f"; {detail}" if detail else ""))
    if not raw:
        return {"success":True,"operation":name,"http_status":response.status}
    if name == "github_get_workflow_job_logs":
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = [item for item in archive.infolist() if not item.is_dir()]
                if len(entries) > 100:
                    raise RuntimeError("Arsip log memiliki lebih dari 100 file; ekstraksi dibatalkan agar tidak diam-diam parsial.")
                total_uncompressed = sum(max(0, int(item.file_size or 0)) for item in entries)
                if total_uncompressed > 32 * 1024 * 1024:
                    raise RuntimeError("Log terkompresi melebihi batas ekstraksi aman 32 MiB.")
                chunks = []
                for item in entries:
                    if item.file_size > 8 * 1024 * 1024:
                        raise RuntimeError("Satu file log melebihi batas ekstraksi aman 8 MiB.")
                    with archive.open(item, "r") as source:
                        chunk = source.read(8 * 1024 * 1024 + 1)
                    if len(chunk) > 8 * 1024 * 1024:
                        raise RuntimeError("Satu file log melewati batas ekstraksi aman.")
                    chunks.append(
                        f"===== {item.filename[:300]} =====\\n"
                        + chunk.decode("utf-8", errors="replace")
                    )
                joined = "\\n".join(chunks)
        except zipfile.BadZipFile as exc:
            raise RuntimeError("GitHub mengembalikan arsip log yang bukan ZIP valid.") from exc
        metadata = {"archive_bytes": len(raw), "log_files": len(entries), "source_complete": True}
        _text_cache_set(text_cache_key, joined, metadata)
        return _text_response_segment(
            name, joined, metadata, args.get("offset", 0), args.get("max_chars", 25000)
        )
    data=_parse_github_json(raw,response,name)
    if name == "github_verify_file_integrity":
        if not isinstance(data, dict) or data.get("type") != "file":
            raise RuntimeError("GitHub Contents API tidak mengembalikan file biasa.")
        expected_sha = data.get("sha")
        if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", expected_sha):
            raise RuntimeError("GitHub Contents API tidak memberikan blob SHA kanonis.")
        blob_data = data
        if blob_data.get("encoding") != "base64" or not blob_data.get("content"):
            async with session.get(
                _repo_base(args["repository"]) + "/git/blobs/" + quote(expected_sha, safe=""),
                headers=headers, timeout=aiohttp.ClientTimeout(total=60), allow_redirects=False,
            ) as blob_response:
                blob_raw = await _read_complete_response_body(
                    blob_response, MAX_RESPONSE_BYTES, "github_verify_file_integrity_blob"
                )
                if blob_response.status != 200:
                    raise RuntimeError(
                        f"GitHub Blob API gagal (HTTP {blob_response.status}; "
                        f"request_id={_github_request_id(blob_response)})."
                    )
                blob_data = _parse_github_json(blob_raw, blob_response, "github_verify_file_integrity_blob")
        if not isinstance(blob_data, dict) or blob_data.get("encoding") != "base64":
            raise RuntimeError("GitHub Blob API tidak mengembalikan base64 blob yang utuh.")
        try:
            verified_bytes, verified_text = _decode_canonical_base64_blob(
                blob_data.get("content")
            )
        except Exception as exc:
            raise RuntimeError("Blob kanonis bukan base64/UTF-8 valid; verifikasi dihentikan.") from exc
        if len(verified_bytes) > MAX_FILE_BYTES:
            raise RuntimeError("Blob melewati batas verifikasi file.")
        blob_response_sha = str(blob_data.get("sha") or expected_sha)
        if blob_response_sha.casefold() != expected_sha.casefold():
            raise RuntimeError("SHA pada respons Git Blob API berbeda dari Contents API.")
        git_header = b"blob " + str(len(verified_bytes)).encode("ascii") + b"\0"
        actual_sha = hashlib.sha1(git_header + verified_bytes, usedforsecurity=False).hexdigest()
        if actual_sha.casefold() != expected_sha.casefold():
            raise RuntimeError("Git blob SHA-1 hasil hitung independen tidak cocok dengan SHA kanonis.")
        declared_size = blob_data.get("size", data.get("size"))
        if isinstance(declared_size, bool) or not isinstance(declared_size, int) or declared_size != len(verified_bytes):
            raise RuntimeError("Ukuran byte blob tidak cocok dengan ukuran yang dinyatakan GitHub.")
        return {
            "repository": args["repository"], "path": args["path"],
            "ref": args.get("ref"), "source": "github_git_blob_api",
            "independent_from_chunk_cache": True,
            "expected_blob_sha": expected_sha, "computed_blob_sha": actual_sha,
            "sha_match": True, "byte_length": len(verified_bytes),
            "character_length": len(verified_text), "utf8_valid": True,
            "complete": True,
        }
    if name=="github_get_repository_tree":
        if not isinstance(data,dict) or not isinstance(data.get("tree"),list):
            raise RuntimeError("GitHub tree response tidak sesuai schema.")
        return {"sha": data.get("sha"),
                "truncated": bool(data.get("truncated", False) or len(data["tree"]) > 500),
                "total_entries": len(data["tree"]),
                "returned_entries": min(len(data["tree"]), 500),
                "entries": [{"path": x.get("path"), "type": x.get("type"), "size": x.get("size"), "sha": x.get("sha")}
                            for x in data["tree"][:500] if isinstance(x, dict)]}
    if name=="github_list_directory":
        if not isinstance(data,list):
            raise RuntimeError("Path bukan direktori; gunakan github_read_file untuk file.")
        return {"entries":[{"name":x.get("name"),"path":x.get("path"),"type":x.get("type"),"size":x.get("size"),"sha":x.get("sha")} for x in data[:200] if isinstance(x,dict)]}
    if name == "github_list_workflow_runs" and isinstance(data, dict):
        runs = data.get("workflow_runs")
        if isinstance(runs, list):
            total = data.get("total_count")
            page_number = args.get("page", 1)
            per_page = args.get("per_page", 30)
            return {
                "operation": name, "total_count": total, "returned_count": len(runs),
                "workflow_runs": runs, "page": page_number, "per_page": per_page,
                "has_more": isinstance(total, int) and total > ((page_number - 1) * per_page + len(runs)),
                "count_mismatch": isinstance(total, int) and total > 0 and len(runs) == 0,
                "filters": {key: args.get(key) for key in ("branch", "event", "status") if key in args},
            }
    if isinstance(data,(dict,list)):
        return {"operation":name,"data":data}
    return {"operation":name,"data":str(data)[:25000]}
