"""Deterministic, validated chunk reader for GitHub text files."""
from __future__ import annotations

from typing import Any, Awaitable, Callable


CHUNK_CHARS = 300_000
MAX_CHUNKS = 128


async def read_complete_github_file(
    execute_tool: Callable[..., Awaitable[dict[str, Any]]],
    discord_user_id: int,
    arguments: dict[str, Any],
    session: Any,
    *,
    progress_callback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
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
    start_offset = arguments.get("offset", 0)
    if isinstance(start_offset, bool) or not isinstance(start_offset, int) or start_offset < 0:
        raise ValueError("Offset awal pembacaan GitHub tidak valid.")

    ref = arguments.get("ref")
    offset = start_offset
    chunks: list[str] = []
    expected_sha: str | None = None
    expected_total: int | None = None
    first_result: dict[str, Any] | None = None
    chunk_count = 0

    while chunk_count < MAX_CHUNKS:
        request = {
            "repository": repository,
            "path": path,
            "offset": offset,
            "max_chars": CHUNK_CHARS,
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
        complete = result.get("complete")
        if not isinstance(content, str):
            raise RuntimeError("GitHub tidak mengembalikan konten teks untuk potongan file.")
        if isinstance(returned_offset, bool) or returned_offset != offset:
            raise RuntimeError("Offset respons GitHub tidak cocok; pembacaan dihentikan agar tidak ada bagian terlewat.")
        if isinstance(total_chars, bool) or not isinstance(total_chars, int) or total_chars < 0:
            raise RuntimeError("Ukuran total file dari GitHub tidak valid.")
        if not isinstance(sha, str) or not sha:
            raise RuntimeError("GitHub tidak mengembalikan blob SHA untuk verifikasi konsistensi.")
        if expected_sha is None:
            expected_sha = sha
            expected_total = total_chars
            first_result = dict(result)
        elif sha != expected_sha or total_chars != expected_total:
            raise RuntimeError("File GitHub berubah saat sedang dibaca; hasil parsial tidak akan dianggap lengkap.")
        if len(content) == 0 and not complete:
            raise RuntimeError("GitHub mengembalikan potongan kosong sebelum akhir file.")
        chunks.append(content)
        chunk_count += 1
        read_chars = sum(len(part) for part in chunks)
        if progress_callback is not None:
            await progress_callback({
                "repository": repository,
                "path": path,
                "chunk": chunk_count,
                "read_chars": read_chars,
                "total_chars": total_chars,
                "complete": complete is True,
            })
        if complete is True:
            if next_offset is not None:
                raise RuntimeError("GitHub menandai file selesai tetapi masih mengirim next_offset.")
            if offset + len(content) != total_chars:
                raise RuntimeError("Panjang konten akhir tidak cocok dengan total_chars; file belum terverifikasi lengkap.")
            final = first_result or {}
            final.update({
                "content": "".join(chunks),
                "offset": start_offset,
                "next_offset": None,
                "complete": True,
                "truncated": False,
                "chunks_read": chunk_count,
                "total_chars": total_chars,
                "sha": expected_sha,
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
        offset = next_offset

    raise RuntimeError(f"Pembacaan GitHub melewati batas aman {MAX_CHUNKS} potongan; file tidak dinyatakan lengkap.")
