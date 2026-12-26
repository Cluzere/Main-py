"""Model-authored, evidence-aware activity narration for Discord progress messages."""
from __future__ import annotations

import re

ACTIVITY_TOOL_NAME = "clouzer_report_activity"
MAX_ACTIVITY_CHARS = 180


def activity_tool_definition() -> dict:
    """A private function tool that lets the model narrate real work in natural language."""
    return {
        "type": "function",
        "name": ACTIVITY_TOOL_NAME,
        "description": (
            "Kirim satu pembaruan aktivitas singkat kepada pengguna saat kamu benar-benar "
            "sedang melakukan pekerjaan multi-langkah. Tulis kalimat alami dalam bahasa "
            "pengguna, spesifik pada objek/berkas/tugas yang sedang dikerjakan. Ini hanya "
            "pembaruan status, bukan jawaban akhir. Jangan mengarang bahwa suatu aksi sudah "
            "berhasil; gunakan bentuk proses seperti 'Sedang memeriksa...' sebelum hasil "
            "tersedia. Jangan panggil untuk chat sederhana, jangan mengulang status yang "
            "sama, dan jangan lebih dari satu kali per tahap kerja yang bermakna."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": (
                        "Satu kalimat progres alami, maksimal 180 karakter. Contoh gaya: "
                        "'Sedang mencari pustaka yang cocok untuk membaca PDF ini.' "
                        "Jangan gunakan template generik."
                    ),
                }
            },
            "required": ["message"],
            "additionalProperties": False,
        },
    }


def normalize_activity_message(value: object) -> str | None:
    """Validate and normalize model-authored progress without inventing a message."""
    if not isinstance(value, str):
        return None
    message = re.sub(r"\s+", " ", value).strip()
    message = message.strip("*_ ")
    if len(message) < 12:
        return None
    if len(message) > MAX_ACTIVITY_CHARS:
        message = message[: MAX_ACTIVITY_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    if not message:
        return None
    return "⏳ *" + message.replace("@everyone", "@ everyone").replace("@here", "@ here") + "*"


def activity_tool_output(accepted: bool) -> str:
    """Return the function result so the model knows whether its status was displayed."""
    return '{"displayed":true}' if accepted else '{"displayed":false,"reason":"invalid_status"}'
