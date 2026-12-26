"""Model-authored, evidence-aware activity narration for Discord progress messages."""
from __future__ import annotations
import re

ACTIVITY_TOOL_NAME = "clouzer_report_activity"
MAX_ACTIVITY_CHARS = 180
SERVICE_PRESENTATION = {
    "github": ("◉", "GitHub"), "box": ("▣", "Box"),
    "drive": ("🔺", "Google Drive"), "web": ("🌐", "Web"),
    "browser": ("🌐", "Browser"), "file": ("📄", "File"),
    "image": ("🎨", "Image"), "audio": ("🎧", "Audio"),
    "plugin": ("🔌", "Plugin"), "analysis": ("🧠", "Analisis"),
    "general": ("⏳", "CLOUZER"),
}
_SERVICE_ALIASES = {
    "git hub": "github", "gdrive": "drive", "google drive": "drive",
    "internet": "web", "search": "web", "document": "file",
    "dokumen": "file", "gambar": "image", "voice": "audio", "suara": "audio",
    "analisis": "analysis",
}

def activity_tool_definition() -> dict:
    """Private function tool for natural, evidence-aware user-facing progress."""
    return {
        "type": "function",
        "name": ACTIVITY_TOOL_NAME,
        "description": (
            "Kirim satu pembaruan aktivitas singkat ketika benar-benar melakukan pekerjaan "
            "multi-langkah. Tulis progres alami dalam bahasa pengguna, spesifik pada tugas/objek/langkah. Pilih service "
            "yang sedang dipakai: github, box, drive, web, browser, file, image, audio, plugin, "
            "analysis, atau general. Ini status, bukan jawaban akhir. Jangan tampilkan chain-of-thought "
            "atau monolog internal. Jangan mengarang hasil yang belum dibuktikan. Variasikan kalimat, "
            "hindari template generik dan pengulangan. Jangan panggil untuk chat sederhana."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Kalimat progres alami, maksimal 180 karakter."},
                "service": {
                    "type": "string",
                    "enum": ["github", "box", "drive", "web", "browser", "file", "image", "audio", "plugin", "analysis", "general"],
                    "description": "Layanan utama untuk tahap ini.",
                },
            },
            "required": ["message"],
            "additionalProperties": False,
        },
    }

def _infer_service(message: str) -> str:
    low = message.casefold()
    for needle, service in (
        ("github", "github"), ("pull request", "github"), ("workflow", "github"),
        ("repository", "github"), ("repo ", "github"), ("branch ", "github"),
        ("box", "box"), ("google drive", "drive"), ("drive", "drive"),
        ("web", "web"), ("internet", "web"), ("browser", "browser"),
        ("pdf", "file"), ("dokumen", "file"), ("file ", "file"),
        ("gambar", "image"), ("image", "image"), ("audio", "audio"),
    ):
        if needle in low:
            return service
    return "general"

def normalize_activity_message(value: object, service: object = None) -> str | None:
    """Validate model-authored progress and apply the matching service identity."""
    if not isinstance(value, str):
        return None
    message = re.sub(r"\s+", " ", value).strip().strip("*_ ")
    if len(message) < 12:
        return None
    if len(message) > MAX_ACTIVITY_CHARS:
        message = message[: MAX_ACTIVITY_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    key = str(service or "").strip().casefold()
    key = _SERVICE_ALIASES.get(key, key)
    if key not in SERVICE_PRESENTATION:
        key = _infer_service(message)
    icon, label = SERVICE_PRESENTATION.get(key, SERVICE_PRESENTATION["general"])
    safe_message = message.replace("@everyone", "@ everyone").replace("@here", "@ here")
    return f"{icon} **{label}** · *{safe_message}*"

def activity_tool_output(accepted: bool) -> str:
    return '{"displayed":true}' if accepted else '{"displayed":false,"reason":"invalid_status"}'
