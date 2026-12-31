"""Deterministic, validated chunk reader for GitHub text files."""
from __future__ import annotations

from typing import Any, Awaitable, Callable
import hashlib
import json
import re


CHUNK_CHARS = 300_000
MIN_CHUNK_CHARS = 1_000
# One tool invocation may read the entire accepted file. The cumulative ceiling
# is also the single-attempt ceiling, so users do not need repeated manual Resume
# clicks for files that remain within the 1.5M-character safety budget.
# 1,500,000 chars / the enforced 1,000-char minimum chunk = 1,500 chunks.
MAX_TOTAL_CHUNKS = 1500
MAX_CHUNKS_PER_ATTEMPT = MAX_TOTAL_CHUNKS
MAX_CHUNKS = MAX_CHUNKS_PER_ATTEMPT
# Full UTF-8 text is read in verified chunks. The orchestration layer separately
# enforces a lower, model-context-aware budget before forwarding it to Responses.
MAX_READ_CHARS = 1_500_000


def _git_blob_sha1_from_text_chunks(chunks: list[str], expected_size_bytes: int) -> tuple[str, int]:
    """Hash Git blob text incrementally without allocating one full UTF-8 byte copy."""
    digest = hashlib.sha1(
        b"blob " + str(expected_size_bytes).encode("ascii") + b"\0",
        usedforsecurity=False,
    )
    actual_size_bytes = 0
    for chunk in chunks:
        if not isinstance(chunk, str):
            raise TypeError("Konten chunk Git harus berupa teks.")
        encoded = chunk.encode("utf-8")
        actual_size_bytes += len(encoded)
        digest.update(encoded)
    return digest.hexdigest(), actual_size_bytes


def serialize_github_tool_output(
    tool_name: str, output_text: str, max_chars: int = 30_000
) -> str:
    """Keep tool output valid JSON without advancing past hidden repositories."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 512:
        raise ValueError("Batas output GitHub tidak valid.")
    try:
        envelope = json.loads(output_text)
    except (TypeError, ValueError):
        return json.dumps(
            {"success": False, "reason": "GitHub menghasilkan output non-JSON; hasil tidak diteruskan.", "truncated": True},
            ensure_ascii=False,
        )
    encoded = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) <= max_chars:
        return encoded
    if (
        tool_name != "github_search_installed_repositories_streaming"
        or not isinstance(envelope, dict)
        or envelope.get("success") is not True
        or not isinstance(envelope.get("data"), dict)
    ):
        return json.dumps(
            {"success": False, "reason": "Output GitHub melebihi batas konteks; gunakan pembacaan bertahap.", "truncated": True},
            ensure_ascii=False,
        )
    source = envelope["data"]
    repositories = source.get("repositories")
    if not isinstance(repositories, list):
        repositories = []
    compact_data = {
        "next_token": source.get("next_token"),
        "has_more": source.get("has_more") is True,
        "count": source.get("count", len(repositories)),
        "scanned": source.get("scanned", 0),
        "page": source.get("page", 1),
        "returned_count": 0,
        "repositories_truncated": bool(repositories),
        "repositories": [],
    }
    compact = {"success": True, "data": compact_data}

    # First preserve useful metadata, but never return a partial repository page
    # with the original cursor: that cursor points beyond the entire fetched page.
    rich_repositories = []
    for repository in repositories:
        if not isinstance(repository, dict):
            continue
        rich_repositories.append({
            "full_name": str(repository.get("full_name") or "")[:220],
            "name": str(repository.get("name") or "")[:160],
            "private": repository.get("private"),
            "default_branch": str(repository.get("default_branch") or "")[:160],
            "description": str(repository.get("description") or "")[:500],
            "owner": str(repository.get("owner") or "")[:120],
            "archived": repository.get("archived"),
        })
    compact_data["repositories"] = rich_repositories
    compact_data["returned_count"] = len(rich_repositories)
    compact_data["repositories_truncated"] = len(rich_repositories) < len(repositories)
    result = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(result) <= max_chars:
        return result

    # Descriptions and redundant owner/name fields are expendable; repository
    # identity is not. Keep every valid full_name so the preserved cursor cannot
    # skip results that were hidden only by output compaction.
    minimal_repositories = []
    for repository in repositories:
        if not isinstance(repository, dict):
            continue
        full_name = str(repository.get("full_name") or "")[:220]
        if not full_name:
            continue
        item = {"full_name": full_name}
        if isinstance(repository.get("private"), bool):
            item["private"] = repository["private"]
        if isinstance(repository.get("archived"), bool):
            item["archived"] = repository["archived"]
        minimal_repositories.append(item)
    compact_data["repositories"] = minimal_repositories
    compact_data["returned_count"] = len(minimal_repositories)
    compact_data["repositories_truncated"] = len(minimal_repositories) < len(repositories)
    result = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if len(result) > max_chars:
        return json.dumps(
            {"success": False, "reason": "Daftar repository tidak muat dalam batas output; kecilkan limit pencarian.", "truncated": True},
            ensure_ascii=False,
        )
    return result


class GitHubReadContextBudgetExceeded(RuntimeError):
    """A file is larger than the remaining per-turn model-context allowance."""

    def __init__(self, total_chars: int, remaining_chars: int):
        self.total_chars = total_chars
        self.remaining_chars = remaining_chars
        super().__init__(
            f"File berisi {total_chars:,} karakter, melebihi sisa anggaran konteks "
            f"{remaining_chars:,} karakter. File ditunda tanpa mengunduh seluruh isinya."
        )


def normalize_github_read_resume_state(raw: object) -> dict[str, Any] | None:
    """Validate a persisted prefix before continuing a chunked file read."""
    if not isinstance(raw, dict):
        return None
    content = raw.get("content")
    offset = raw.get("offset")
    total_chars = raw.get("total_chars")
    size_bytes = raw.get("size_bytes")
    sha = raw.get("sha")
    chunks_read = raw.get("chunks_read")
    repository = raw.get("repository")
    path = raw.get("path")
    ref = raw.get("ref")
    if not isinstance(repository, str) or not repository.strip():
        return None
    if not isinstance(path, str) or not path.strip():
        return None
    if ref is not None and not isinstance(ref, str):
        return None
    if not isinstance(content, str):
        return None
    if any(isinstance(value, bool) or not isinstance(value, int) for value in (
        offset, total_chars, size_bytes, chunks_read
    )):
        return None
    if offset < 0 or total_chars < 0 or size_bytes < 0 or chunks_read < 1:
        return None
    if len(content) != offset or offset > total_chars:
        return None
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
        return None
    if len(content.encode("utf-8")) > size_bytes:
        return None
    if chunks_read > MAX_TOTAL_CHUNKS:
        return None
    return {
        "content": content,
        "repository": repository,
        "path": path,
        "ref": ref,
        "offset": offset,
        "total_chars": total_chars,
        "size_bytes": size_bytes,
        "sha": sha.casefold(),
        "chunks_read": chunks_read,
    }


def mark_github_segment_promotion_for_resume(pending_call: dict[str, Any]) -> dict[str, Any]:
    """Persist that a segment tool call was promoted to a verified whole-file read."""
    if not isinstance(pending_call, dict) or pending_call.get("name") != "github_read_file_segment":
        raise ValueError("Checkpoint promosi GitHub harus berasal dari github_read_file_segment.")
    raw_arguments = pending_call.get("arguments")
    try:
        arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
    except (TypeError, ValueError) as exc:
        raise ValueError("Argumen checkpoint promosi GitHub tidak valid.") from exc
    if not isinstance(arguments, dict):
        raise ValueError("Argumen checkpoint promosi GitHub harus berupa objek.")
    repository = arguments.get("repository")
    path = arguments.get("path")
    if not isinstance(repository, str) or not repository.strip():
        raise ValueError("Repository checkpoint promosi GitHub tidak valid.")
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Path checkpoint promosi GitHub tidak valid.")
    normalized_path = path.replace(chr(92), "/").strip("/")
    if not normalized_path or any(part in {"", ".", ".."} for part in normalized_path.split("/")):
        raise ValueError("Path checkpoint promosi GitHub tidak menunjuk file yang valid.")
    promoted = dict(pending_call)
    promoted["resume_as_full_file"] = True
    return promoted


def github_resume_call_requires_full_read(pending_call: object) -> bool:
    """Recognize direct full reads and segment calls explicitly promoted to full reads."""
    if not isinstance(pending_call, dict):
        return False
    name = pending_call.get("name")
    return name == "github_read_file" or (
        name == "github_read_file_segment" and pending_call.get("resume_as_full_file") is True
    )

async def read_complete_github_file(
    execute_tool: Callable[..., Awaitable[dict[str, Any]]],
    discord_user_id: int,
    arguments: dict[str, Any],
    session: Any,
    *,
    progress_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    max_total_chars: int | None = None,
    resume_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read every chunk sequentially and return only after EOF is verified.

    The model chooses the repository/path/ref, but it does not control pagination.
    Each response must prove its exact offset, length, stable blob SHA and total size.
    """
    if not isinstance(arguments, dict):
        raise ValueError("Argumen pembacaan GitHub harus berupa objek.")
    repository = arguments.get("repository")
    path = arguments.get("path")
    if not isinstance(repository, str) or not repository.strip():
        raise ValueError("Repository GitHub tidak valid.")
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Path file GitHub tidak valid.")
    # Model-supplied offsets are ignored. Only a validated, persisted checkpoint
    # may resume a full read from a non-zero offset.
    saved = normalize_github_read_resume_state(resume_state) if resume_state is not None else None
    if resume_state is not None and saved is None:
        raise RuntimeError("Checkpoint pembacaan GitHub tidak valid; pembacaan tidak dilanjutkan.")
    if saved and (
        saved["repository"] != repository.strip()
        or saved["path"] != path.strip()
        or saved["ref"] != arguments.get("ref")
    ):
        raise RuntimeError("Checkpoint GitHub tidak cocok dengan repository/path/ref yang diminta.")
    start_offset = int(saved["offset"]) if saved else 0

    ref = arguments.get("ref")
    requested_chunk_chars = arguments.get("max_chars", CHUNK_CHARS)
    if isinstance(requested_chunk_chars, bool) or not isinstance(requested_chunk_chars, int):
        requested_chunk_chars = CHUNK_CHARS
    requested_chunk_chars = max(1000, min(requested_chunk_chars, 300000))
    chunk_chars = max(MIN_CHUNK_CHARS, min(requested_chunk_chars, CHUNK_CHARS))
    if max_total_chars is not None and (
        isinstance(max_total_chars, bool) or not isinstance(max_total_chars, int) or max_total_chars < 0
    ):
        raise ValueError("Sisa anggaran konteks GitHub tidak valid.")
    if max_total_chars is not None:
        if saved and saved["total_chars"] > max_total_chars:
            raise GitHubReadContextBudgetExceeded(saved["total_chars"], max_total_chars)
        if max_total_chars < 1_000:
            raise GitHubReadContextBudgetExceeded(1_000, max_total_chars)
        # Never fetch a first chunk larger than the remaining model-context budget.
        chunk_chars = min(chunk_chars, max_total_chars)
    offset = start_offset
    chunks: list[str] = [saved["content"]] if saved and saved["content"] else []
    expected_sha: str | None = saved["sha"] if saved else None
    expected_total: int | None = saved["total_chars"] if saved else None
    expected_size_bytes: int | None = saved["size_bytes"] if saved else None
    first_result: dict[str, Any] | None = None
    chunk_count = int(saved["chunks_read"]) if saved else 0
    read_chars = start_offset

    if saved and start_offset == expected_total:
        computed_blob_sha, actual_size_bytes = _git_blob_sha1_from_text_chunks(
            [saved["content"]], expected_size_bytes
        )
        if actual_size_bytes != expected_size_bytes:
            raise RuntimeError("Checkpoint EOF tidak cocok dengan ukuran byte GitHub.")
        if computed_blob_sha.casefold() != str(expected_sha).casefold():
            raise RuntimeError("Checkpoint EOF gagal verifikasi Git blob SHA-1.")
        return {
            "content": saved["content"], "offset": 0, "next_offset": None,
            "complete": True, "truncated": False, "chunks_read": chunk_count,
            "total_chars": expected_total, "sha": expected_sha, "size_bytes": expected_size_bytes,
        }

    attempt_chunks = 0
    while attempt_chunks < MAX_CHUNKS_PER_ATTEMPT and chunk_count < MAX_TOTAL_CHUNKS:
        request = {
            "repository": repository,
            "path": path,
            "offset": offset,
            "max_chars": chunk_chars,
            "_cache_continuation": chunk_count > 0,
        }
        if ref is not None:
            request["ref"] = ref
        result = await execute_tool(discord_user_id, "github_read_file", request, session)
        if not isinstance(result, dict):
            raise RuntimeError("GitHub mengembalikan hasil pembacaan dengan format tidak valid.")
        content = result.get("content")
        returned_offset = result.get("offset")
        total_chars = result.get("total_chars")
        next_offset = result.get("next_offset")
        sha = result.get("sha")
        size_bytes = result.get("size_bytes")
        complete = result.get("complete")
        if not isinstance(content, str):
            raise RuntimeError("GitHub tidak mengembalikan konten teks untuk potongan file.")
        if isinstance(returned_offset, bool) or returned_offset != offset:
            raise RuntimeError("Offset respons GitHub tidak cocok; pembacaan dihentikan agar tidak ada bagian terlewat.")
        if isinstance(total_chars, bool) or not isinstance(total_chars, int) or total_chars < 0:
            raise RuntimeError("Ukuran total file dari GitHub tidak valid.")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            raise RuntimeError("GitHub tidak mengembalikan Git blob SHA-1 valid untuk verifikasi integritas.")
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
            raise RuntimeError("Ukuran byte file dari GitHub tidak valid untuk verifikasi integritas.")
        # Check the per-turn allowance before the larger absolute file ceiling.
        # This makes every over-budget file a controlled deferral, even if it also
        # exceeds MAX_READ_CHARS, instead of a fatal orchestration exception.
        if max_total_chars is not None and total_chars > max_total_chars:
            raise GitHubReadContextBudgetExceeded(total_chars, max_total_chars)
        if total_chars > MAX_READ_CHARS:
            raise RuntimeError(
                f"File berisi {total_chars:,} karakter, melewati batas analisis aman {MAX_READ_CHARS:,}. "
                "Tidak akan dipotong atau ditandai complete; gunakan github_read_file_segment untuk membaca rentang terpilih secara berurutan."
            )
        if expected_sha is None:
            expected_sha = sha
            expected_total = total_chars
            expected_size_bytes = size_bytes
            first_result = dict(result)
        elif sha != expected_sha or total_chars != expected_total or size_bytes != expected_size_bytes:
            raise RuntimeError("File GitHub berubah saat sedang dibaca; hasil parsial tidak akan dianggap lengkap.")
        if len(content) == 0 and not complete:
            raise RuntimeError("GitHub mengembalikan potongan kosong sebelum akhir file.")
        if len(content) > chunk_chars:
            raise RuntimeError("Ukuran potongan GitHub melebihi batas chunk yang diminta.")
        chunks.append(content)
        chunk_count += 1
        attempt_chunks += 1
        read_chars += len(content)
        truncated = result.get("truncated")
        if not isinstance(truncated, bool) or truncated is complete:
            raise RuntimeError("Flag truncated tidak konsisten dengan complete dari GitHub.")
        if complete is True:
            if next_offset is not None:
                raise RuntimeError("GitHub menandai file selesai tetapi masih mengirim next_offset.")
            if offset + len(content) != total_chars:
                raise RuntimeError("Panjang konten akhir tidak cocok dengan total_chars; file belum terverifikasi lengkap.")
            final_content = "".join(chunks)
            computed_blob_sha, actual_size_bytes = _git_blob_sha1_from_text_chunks(
                chunks, expected_size_bytes
            )
            if actual_size_bytes != expected_size_bytes:
                raise RuntimeError(
                    "Ukuran byte konten yang terkumpul tidak cocok dengan metadata GitHub; "
                    "file tidak boleh ditandai complete."
                )
            if computed_blob_sha.casefold() != str(expected_sha).casefold():
                raise RuntimeError(
                    "Git blob SHA-1 hasil perhitungan ulang tidak cocok dengan SHA GitHub; "
                    "konten yang diterima tidak identik dengan blob kanonis."
                )
            if progress_callback is not None:
                await progress_callback({
                    "repository": repository, "path": path, "chunk": chunk_count,
                    "read_chars": read_chars, "total_chars": total_chars, "complete": True,
                    "chunk_content": content, "offset": offset, "next_offset": None,
                    "sha": sha, "size_bytes": size_bytes, "chunks_read": chunk_count,
                })
            final = first_result or {}
            final.update({
                "content": final_content,
                "offset": 0,
                "next_offset": None,
                "complete": True,
                "truncated": False,
                "chunks_read": chunk_count,
                "total_chars": total_chars,
                "sha": expected_sha,
                "size_bytes": expected_size_bytes,
            })
            return final
        if complete is not False:
            raise RuntimeError("Flag complete dari GitHub tidak valid.")
        if isinstance(next_offset, bool) or not isinstance(next_offset, int):
            raise RuntimeError("GitHub tidak memberikan next_offset untuk file yang belum lengkap.")
        if next_offset <= offset or next_offset > total_chars:
            raise RuntimeError("next_offset GitHub tidak maju atau melewati ukuran file.")
        if offset + len(content) != next_offset:
            raise RuntimeError("Panjang potongan tidak cocok dengan next_offset; ada risiko bagian file terlewat.")
        if progress_callback is not None:
            await progress_callback({
                "repository": repository, "path": path, "chunk": chunk_count,
                "read_chars": read_chars, "total_chars": total_chars, "complete": False,
                "chunk_content": content, "offset": offset, "next_offset": next_offset,
                "sha": sha, "size_bytes": size_bytes, "chunks_read": chunk_count,
            })
        offset = next_offset

    if chunk_count >= MAX_TOTAL_CHUNKS:
        raise RuntimeError(
            f"Pembacaan GitHub mencapai batas kumulatif aman {MAX_TOTAL_CHUNKS} potongan; "
            "file tidak dinyatakan lengkap dan checkpoint tidak boleh di-reset."
        )
    raise RuntimeError(
        f"Pembacaan GitHub mencapai batas kumulatif aman {MAX_TOTAL_CHUNKS} potongan; "
        "file tidak dinyatakan lengkap dan checkpoint tetap dipertahankan."
    )


# Only these GitHub functions are exposed during a forced read-recovery pass.
# This prevents a required tool call from selecting a mutation or unrelated action.
GITHUB_READ_RECOVERY_TOOLS = frozenset({
    "github_list_repositories",
    "github_search_installed_repositories_streaming",
    "github_get_repository_tree",
    "github_list_directory",
    "github_read_file",
    "github_read_file_segment",
})


def github_read_request_metadata(request_text: str) -> tuple[bool, set[str]]:
    """Identify positive GitHub read intent and only the files positively requested."""
    import re

    text = request_text if isinstance(request_text, str) else str(request_text or "")
    # Remove explicitly negated clauses before intent/path extraction. This matters
    # when a user says "read A.md, but do not read B.md" in the same request.
    positive_text = re.sub(
        r"\b(?:jangan|tidak|dilarang|do not|don't|never)\b.*?(?=,|[.;\n]|\b(?:tapi|tetapi|but|however|melainkan)\b|$)",
        " ",
        text,
        flags=re.I,
    )
    repository_path_mentioned = bool(re.search(
        r"\b[A-Za-z0-9_.-]*[A-Za-z][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]*[A-Za-z][A-Za-z0-9_.-]*\b",
        positive_text,
    ))
    has_github_target = bool(re.search(
        r"\b(github|repo|repository|branch|project|proyek|codebase)\b|master[\s_-]*memory",
        positive_text,
        re.I,
    )) or repository_path_mentioned
    has_content_target = bool(re.search(
        r"\b(repo|repository|project|proyek|codebase|file|berkas|isi|content|source|kode)\b|master[\s_-]*memory|[A-Za-z0-9_.-]+\.(?:md|py|json|ya?ml|toml|txt|csv|xml|ini|log|sql|sh)\b",
        positive_text,
        re.I,
    )) or repository_path_mentioned
    has_read_action = bool(re.search(
        r"\b(audit|auditing|analisis|analisa|inspeksi|inspect|examine|scan|telusuri|baca|membaca|read|isi|konten|content|pahami|memuat|muat|load|cek|periksa|lihat|open|fetch|ambil|akses|retrieve|summarize|summarise|ringkas|rangkum|review)\b",
        positive_text,
        re.I,
    ))
    read_intent = has_github_target and has_content_target and has_read_action
    requested_files = {
        match.group(0).replace("\\", "/").strip("/").casefold()
        for match in re.finditer(
            r"(?<![A-Za-z0-9_])(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.(?:md|py|json|ya?ml|toml|txt|csv|xml|ini|log|sql|sh)\b",
            positive_text,
            re.I,
        )
    }
    return read_intent, requested_files



def github_read_is_explicit_full_file_request(request_text: str) -> bool:
    """Return true only for an affirmative, non-negated whole-file request."""
    text = request_text if isinstance(request_text, str) else str(request_text or "")
    positive_text = re.sub(
        r"\b(?:jangan|tidak|dilarang|do not|don't|never|without|tanpa)\b.*?(?=,|[.;\n]|\b(?:tapi|tetapi|but|however|melainkan)\b|$)",
        " ",
        text,
        flags=re.I,
    )
    patterns = (
        r"\b(?:entire|whole|full|complete)\s+(?:the\s+)?file\b",
        r"\b(?:seluruh|segenap)\s+file\b",
        r"\bfile\s+(?:secara\s+)?(?:lengkap|penuh)\b",
        r"\bfull[\s-]*file\s+(?:read|reading|content|source)\b",
        r"\b(?:read|baca|membaca)\s+(?:the\s+)?(?:entire|whole|full|complete)\s+file\b",
        r"\b(?:baca|membaca)\s+(?:seluruh|segenap)\s+file\b",
    )
    return any(re.search(pattern, positive_text, re.I) for pattern in patterns)


def github_read_is_selective_request(request_text: str) -> bool:
    """True when the user asks for bounded content or explicitly forbids a full read."""
    text = request_text if isinstance(request_text, str) else str(request_text or "")
    if re.search(
        r"\b(?:jangan|tidak|dilarang|do not|don't|never|without|tanpa)\b.{0,140}\b(?:EOF|full[\s-]*file|entire file|whole file|seluruh file|full read)\b",
        text, re.I,
    ):
        return True
    if github_read_is_explicit_full_file_request(text):
        return False
    patterns = (
        r"\b(?:selective(?:ly)?|specific|particular|relevant|targeted)\b.{0,100}\b(?:section|part|function|method|class|line|range|snippet|block|blok)\b",
        r"\b(?:function|method|class|fungsi|metode|kelas)\s+[A-Za-z_][A-Za-z0-9_]*",
        r"\b(?:definition|definisi)\s+(?:of\s+)?(?:function|method|class|fungsi|metode|kelas)\b.{0,80}\b(?:related|relevant|terkait|tertentu|specific)\b",
        r"\b(?:lines?|baris)\s*#?\s*\d+(?:\s*(?:-|–|to|sampai)\s*#?\s*\d+)?",
        r"\b(?:section|part|bagian|rentang|range|snippet|potongan|cuplikan|block|blok)\b",
        r"\b(?:minimum|minimal)\s+(?:context|konteks)\b|\b(?:context|konteks)\s+(?:minimum|minimal)\b",
        r"\b(?:only|hanya|cuma)\b.{0,80}\b(?:function|method|class|section|part|lines?|baris|bagian|block|blok)\b",
    )
    return any(re.search(pattern, text, re.I) for pattern in patterns)


def github_read_is_contextual_selective_request(
    request_text: str, requested_paths: set[str] | None = None
) -> bool:
    """Prefer bounded reads for investigative work unless the user asks for the whole file.

    A file path alone is not evidence that the entire file is needed. Audit,
    debugging, diagnosis, explanation and code-tracing requests normally need
    only the relevant definitions and their immediate dependencies.
    """
    text = request_text if isinstance(request_text, str) else str(request_text or "")
    paths = requested_paths or set()
    if not paths or github_read_is_explicit_full_file_request(text):
        return False
    if github_read_is_selective_request(text):
        return True
    investigative_action = re.search(
        r"\\b(?:audit|review|debug|diagnos(?:e|is)|trace|locate|find|explain|"
        r"why|investigate|inspect|check|verify|fix|repair|optimi[sz]e|"
        r"anal(?:y[sz]e|isis)|periksa|cek|telusuri|jelaskan|analisis|"
        r"debugging|troubleshoot)\\b",
        text,
        re.I,
    )
    return bool(investigative_action)


def github_read_tool_choice(request_text: str, requested_paths: set[str] | None = None) -> str | dict[str, str]:
    """Choose the narrowest read tool that matches the user's intent."""
    paths = requested_paths or set()
    if github_read_is_explicit_full_file_request(request_text):
        return {"type": "function", "name": "github_read_file"}
    if github_read_is_contextual_selective_request(request_text, paths):
        return {"type": "function", "name": "github_read_file_segment"}
    if paths and all("/" in str(path) for path in paths):
        return {"type": "function", "name": "github_read_file"}
    return "required"


def github_requested_file_matches(requested_path: str, actual_path: str) -> bool:
    """Match a requested basename or repository-relative suffix to an actual file path."""
    import os

    requested = str(requested_path or "").replace("\\", "/").strip("/").casefold()
    actual = str(actual_path or "").replace("\\", "/").strip("/").casefold()
    if not requested or not actual:
        return False
    if "/" in requested:
        return actual == requested or actual.endswith("/" + requested)
    return os.path.basename(actual) == requested


def select_github_read_recovery_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return a minimal read-only catalog for deterministic tool-call recovery."""
    return [
        tool for tool in tools
        if isinstance(tool, dict) and tool.get("name") in GITHUB_READ_RECOVERY_TOOLS
    ]


async def run_github_integrity_self_tests() -> dict[str, Any]:
    """Execute deterministic adversarial checks against the production chunk reader."""
    cases: list[dict[str, Any]] = []

    async def run_case(name: str, responses: list[dict[str, Any]], should_reject: bool) -> None:
        position = 0

        async def fake_execute(user_id: int, tool_name: str, args: dict[str, Any], session: Any) -> dict[str, Any]:
            nonlocal position
            if position >= len(responses):
                raise AssertionError("Reader requested an unexpected extra chunk.")
            item = dict(responses[position])
            position += 1
            return item

        rejected = False
        error = None
        try:
            await read_complete_github_file(
                fake_execute, 1, {"repository": "self-test/repo", "path": "fixture.txt", "max_chars": 1000},
                object(),
            )
        except Exception as exc:
            rejected = True
            error = f"{type(exc).__name__}: {str(exc)[:180]}"
        passed = rejected is should_reject
        cases.append({
            "name": name,
            "passed": passed,
            "expected_rejection": should_reject,
            "rejected": rejected,
            "error": error,
        })

    def response(content: str, offset: int, total: int, sha: str, size: int,
                 complete: bool, next_offset: int | None) -> dict[str, Any]:
        return {
            "content": content, "offset": offset, "total_chars": total, "sha": sha,
            "size_bytes": size, "complete": complete, "truncated": not complete,
            "next_offset": next_offset,
        }

    valid = "café-integrity"
    valid_raw = valid.encode("utf-8")
    valid_sha = hashlib.sha1(b"blob " + str(len(valid_raw)).encode("ascii") + b"\0" + valid_raw, usedforsecurity=False).hexdigest()
    await run_case("valid_utf8_blob", [response(valid, 0, len(valid), valid_sha, len(valid_raw), True, None)], False)

    canonical = "original-data"
    altered = "tampered-data"
    canonical_raw = canonical.encode("utf-8")
    canonical_sha = hashlib.sha1(b"blob " + str(len(canonical_raw)).encode("ascii") + b"\0" + canonical_raw, usedforsecurity=False).hexdigest()
    await run_case("same_length_content_tamper", [response(altered, 0, len(canonical), canonical_sha, len(canonical_raw), True, None)], True)

    unicode_text = "café"
    unicode_raw = unicode_text.encode("utf-8")
    unicode_sha = hashlib.sha1(b"blob " + str(len(unicode_raw)).encode("ascii") + b"\0" + unicode_raw, usedforsecurity=False).hexdigest()
    await run_case("utf8_byte_length_mismatch", [response(unicode_text, 0, len(unicode_text), unicode_sha, len(unicode_raw) - 1, True, None)], True)

    multi = "A" * 1001
    multi_raw = multi.encode("utf-8")
    multi_sha = hashlib.sha1(b"blob " + str(len(multi_raw)).encode("ascii") + b"\0" + multi_raw, usedforsecurity=False).hexdigest()
    await run_case("sha_changed_between_chunks", [
        response(multi[:1000], 0, len(multi), multi_sha, len(multi_raw), False, 1000),
        response(multi[1000:], 1000, len(multi), "f" * 40, len(multi_raw), True, None),
    ], True)

    gap = "abcdef"
    gap_raw = gap.encode("utf-8")
    gap_sha = hashlib.sha1(b"blob " + str(len(gap_raw)).encode("ascii") + b"\0" + gap_raw, usedforsecurity=False).hexdigest()
    await run_case("skipped_chunk_offset", [response("abc", 0, len(gap), gap_sha, len(gap_raw), False, 4)], True)

    premature = "abcdef"
    premature_raw = premature.encode("utf-8")
    premature_sha = hashlib.sha1(b"blob " + str(len(premature_raw)).encode("ascii") + b"\0" + premature_raw, usedforsecurity=False).hexdigest()
    await run_case("premature_eof", [response("abc", 0, len(premature), premature_sha, len(premature_raw), True, None)], True)

    await run_case("missing_next_offset", [response("abc", 0, 6, "a" * 40, 6, False, None)], True)
    await run_case("non_advancing_offset", [response("abc", 0, 6, "a" * 40, 6, False, 0)], True)

    promoted_call = {
        "type": "function_call",
        "name": "github_read_file_segment",
        "call_id": "segment-call-1",
        "arguments": json.dumps({
            "repository": "self-test/repo",
            "path": "nested/fixture.txt",
            "offset": 1200,
            "max_chars": 25000,
        }),
    }
    marked_call = mark_github_segment_promotion_for_resume(promoted_call)
    cases.append({
        "name": "promoted_segment_resume_preserves_full_read_mode",
        "passed": (
            marked_call.get("resume_as_full_file") is True
            and marked_call.get("name") == "github_read_file_segment"
            and marked_call.get("call_id") == "segment-call-1"
            and json.loads(marked_call.get("arguments") or "{}").get("path") == "nested/fixture.txt"
            and github_resume_call_requires_full_read(marked_call)
            and not github_resume_call_requires_full_read(promoted_call)
        ),
        "expected_rejection": False,
        "rejected": False,
        "error": None,
    })
    malformed_call = {
        "name": "github_read_file_segment",
        "arguments": json.dumps({"repository": "self-test/repo", "path": "nested/../"}),
    }
    try:
        mark_github_segment_promotion_for_resume(malformed_call)
        malformed_rejected = False
    except ValueError:
        malformed_rejected = True
    cases.append({
        "name": "promoted_segment_resume_rejects_invalid_path",
        "passed": malformed_rejected,
        "expected_rejection": True,
        "rejected": malformed_rejected,
        "error": None if malformed_rejected else "invalid path accepted",
    })
    return {
        "executed": len(cases),
        "passed": sum(1 for item in cases if item["passed"]),
        "failed": sum(1 for item in cases if not item["passed"]),
        "all_passed": all(item["passed"] for item in cases),
        "cases": cases,
        "execution": "production_read_complete_github_file_with_deterministic_fake_GitHub_responses",
    }
