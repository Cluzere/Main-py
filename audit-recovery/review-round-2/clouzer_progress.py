"""Pure helpers for bounded file-generation deadlines and truthful Discord progress."""
from __future__ import annotations

SIMPLE_TEXT_FORMATS = frozenset({"txt", "md", "csv", "json", "yaml", "xml", "html", "rtf"})

def is_lightweight_file_format(format_name: str | None) -> bool:
    """Whether a file format is cheap enough to bypass exclusive heavy-work slots."""
    return str(format_name or "").lower().lstrip(".") in SIMPLE_TEXT_FORMATS


_GITHUB_PROGRESS_LABELS = {
    "github_list_repositories": "Memeriksa repository GitHub",
    "github_get_repository_tree": "Membaca struktur repository",
    "github_list_directory": "Membuka direktori repository",
    "github_read_file": "Membaca file di GitHub",
    "github_read_file_segment": "Membaca rentang file di GitHub",
    "github_search_code": "Mencari kode di GitHub",
    "github_search_branches": "Memeriksa branch GitHub",
    "github_search_commits": "Memeriksa riwayat commit GitHub",
    "github_list_workflows": "Memeriksa daftar workflow",
    "github_get_workflow": "Membaca konfigurasi workflow",
    "github_dispatch_workflow": "Menjalankan workflow GitHub",
    "github_list_workflow_runs": "Memeriksa proses CI/workflow",
    "github_get_workflow_run": "Membaca status workflow",
    "github_list_workflow_jobs": "Memeriksa job CI",
    "github_get_workflow_job_logs": "Membaca log CI",
    "github_download_workflow_artifact": "Mengunduh artifact workflow",
    "github_wait_for_workflow_run": "Menunggu workflow selesai",
    "github_create_branch": "Membuat branch GitHub",
    "github_create_file": "Menyiapkan file baru di GitHub",
    "github_update_file": "Memperbarui file di GitHub",
    "github_create_pull_request": "Membuat pull request",
    "github_merge_pull_request": "Menggabungkan pull request",
}


def file_generation_timeout_values(
    format_name: str | None,
    total_timeout_seconds: float,
    sock_read_seconds: float,
) -> dict[str, float]:
    """Return bounded aiohttp timeout values; simple text files have a 120s ceiling."""
    total = max(1.0, float(total_timeout_seconds))
    sock_read = max(1.0, float(sock_read_seconds))
    if str(format_name or "").lower().lstrip(".") in SIMPLE_TEXT_FORMATS:
        return {
            "total": min(120.0, total),
            "connect": 15.0,
            "sock_connect": 15.0,
            "sock_read": min(60.0, sock_read),
        }
    return {
        "total": total,
        "connect": 20.0,
        "sock_connect": 20.0,
        "sock_read": sock_read,
    }


def github_tool_progress_text(
    tool_name: str,
    arguments: dict | None = None,
    index: int = 1,
    total: int = 1,
) -> str:
    """Build an honest user-facing progress label from the operation actually invoked."""
    args = arguments if isinstance(arguments, dict) else {}
    label = _GITHUB_PROGRESS_LABELS.get(str(tool_name), "Menjalankan operasi GitHub")
    repository = str(args.get("repository") or args.get("repository_full_name") or args.get("repo_full_name") or args.get("repo") or "").strip()
    detail = " · " + repository if repository else ""
    return f"◉ **GitHub** · *{label}*{detail}"
