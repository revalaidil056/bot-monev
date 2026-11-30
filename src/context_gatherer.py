"""Context gatherer: collects daily activity from Telegram, GitHub, and templates,
then formats it into formal logbook entries via Gemini API."""

import json
import logging
import os
import random
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

from src.telegram_client import get_today_notes

logger = logging.getLogger(__name__)

load_dotenv()

WIB = ZoneInfo("Asia/Jakarta")

# Paths relative to project root
PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_PATH = PROJECT_ROOT / "config" / "templates.json"

# Gemini model fallback chain & logbook schema constraints
CUSTOM_NOTE = os.environ.get("CUSTOM_NOTE", "").strip()
GEMINI_MODELS = (
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-2.5-flash-lite",
    "gemini-3.8-flash",
)
MIN_FIELD_LENGTH = 120
REQUIRED_FIELDS = ("uraian_aktivitas", "pembelajaran", "kendala")

_FIELD_ELABORATIONS = {
    "uraian_aktivitas": (
        "Seluruh rangkaian aktivitas tersebut dilaksanakan secara terstruktur "
        "sesuai arahan mentor, prosedur kerja tim, dan target operasional harian."
    ),
    "pembelajaran": (
        "Pemahaman serta keterampilan praktis yang diperoleh dari kegiatan ini "
        "menjadi bekal penting untuk meningkatkan kualitas pengerjaan tugas berikutnya."
    ),
    "kendala": (
        "Secara keseluruhan tidak terdapat hambatan kritis selama pengerjaan tugas; "
        "hanya dilakukan penyesuaian teknis rutin yang berhasil diatasi dengan baik."
    ),
}


def get_today_wib() -> str:
    """Return today's date as 'YYYY-MM-DD' in Asia/Jakarta timezone."""
    return datetime.now(WIB).strftime("%Y-%m-%d")


def get_today_weekday() -> str:
    """Return today's weekday name (e.g. 'Monday') in Asia/Jakarta timezone."""
    return datetime.now(WIB).strftime("%A")


def _ensure_min_length(
    text: str, field_name: str, min_length: int = MIN_FIELD_LENGTH
) -> str:
    """Ensure a logbook field meets the minimum character length requirement."""
    cleaned = text.strip()
    if len(cleaned) >= min_length:
        return cleaned

    elaboration = _FIELD_ELABORATIONS[field_name]
    if not cleaned:
        return elaboration

    if cleaned[-1] not in ".!?":
        cleaned = f"{cleaned}."
    return f"{cleaned} {elaboration}"


# ---------------------------------------------------------------------------
# Priority 1: Telegram notes
# ---------------------------------------------------------------------------

def gather_telegram_notes() -> str:
    """Gather today's user notes from Telegram.

    Returns:
        Concatenated text of today's Telegram notes, or empty string if none.
    """
    today = get_today_wib()
    notes = get_today_notes(today)
    if notes:
        return "\n".join(notes)
    return ""


# ---------------------------------------------------------------------------
# Priority 2: GitHub activity
# ---------------------------------------------------------------------------

def gather_github_activity() -> str:
    """Gather today's GitHub activity (commit messages, PR titles, issue titles).

    Returns:
        Concatenated text describing today's GitHub activity, or empty string.
    """
    username = os.environ.get("GH_USERNAME") or os.environ.get("GITHUB_USERNAME", "")
    if not username:
        logger.info("GITHUB_USERNAME not set, skipping GitHub context.")
        return ""

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
    headers = {"Accept": "application/vnd.github.v3+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    url = f"https://api.github.com/users/{username}/events"

    try:
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("GitHub API request failed: %s", exc)
        return ""

    events = resp.json()
    today = get_today_wib()
    activities: list[str] = []

    for event in events:
        created_at = event.get("created_at", "")
        if not created_at:
            continue
        try:
            event_dt = datetime.fromisoformat(
                created_at.replace("Z", "+00:00")
            ).astimezone(WIB)
        except (ValueError, TypeError):
            continue

        if event_dt.strftime("%Y-%m-%d") != today:
            continue

        event_type = event.get("type", "")
        payload = event.get("payload", {})

        if event_type == "PushEvent":
            commits = payload.get("commits", [])
            for commit in commits:
                msg = commit.get("message", "").split("\n")[0]
                if msg:
                    activities.append(f"Commit: {msg}")

        elif event_type == "PullRequestEvent":
            pr = payload.get("pull_request", {})
            title = pr.get("title", "")
            action = payload.get("action", "")
            if title:
                activities.append(f"PR {action}: {title}")

        elif event_type == "IssuesEvent":
            issue = payload.get("issue", {})
            title = issue.get("title", "")
            action = payload.get("action", "")
            if title:
                activities.append(f"Issue {action}: {title}")

    if activities:
        result = "\n".join(activities)
        logger.info("Found %d GitHub activity item(s) for %s", len(activities), today)
        return result

    logger.info("No GitHub activity found for %s", today)
    return ""


# ---------------------------------------------------------------------------
# AI Formalization via Gemini API
# ---------------------------------------------------------------------------

def format_with_gemini(raw_context: str) -> dict | None:
    """Use Gemini API to format raw context into formal 3-field logbook entry.

    Args:
        raw_context: Raw activity text from Telegram or GitHub.

    Returns:
        Dict with 'uraian_aktivitas', 'pembelajaran', and 'kendala' keys
        (each >= 120 chars), or None on failure.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        logger.warning("GEMINI_API_KEY not set, skipping Gemini formatting.")
        return None

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        system_instruction = (
            "Kamu adalah asisten yang membantu menulis logbook magang formal dalam Bahasa Indonesia. "
            "Berdasarkan catatan mentah aktivitas harian berikut, buatlah tiga field JSON:\n"
            "1. 'uraian_aktivitas': Deskripsi formal, jelas, dan rinci mengenai aktivitas kerja yang "
            "dilakukan hari ini (WAJIB minimal 120 karakter, sekitar 2-3 kalimat).\n"
            "2. 'pembelajaran': Hal teknis, konsep, atau keterampilan baru yang dipelajari dari aktivitas "
            "hari ini (WAJIB minimal 120 karakter, sekitar 2-3 kalimat).\n"
            "3. 'kendala': Kendala yang dihadapi beserta penyelesaiannya. Jika tidak ada kendala khusus pada "
            "catatan mentah, buatlah kalimat formal yang menjelaskan penyesuaian teknis rutin yang berhasil "
            "diatasi dengan baik (WAJIB minimal 120 karakter, sekitar 2-3 kalimat).\n\n"
            "ATURAN WAJIB: Panjang teks untuk MASING-MASING dari ketiga key ('uraian_aktivitas', "
            "'pembelajaran', dan 'kendala') harus minimal 120 karakter (termasuk spasi) karena portal "
            "menolak input di bawah 100 karakter. Gunakan bahasa Indonesia formal dan profesional. "
            "Jawab HANYA dalam format JSON dengan key 'uraian_aktivitas', 'pembelajaran', dan 'kendala'."
        )

        response_schema = {
            "type": "object",
            "properties": {
                "uraian_aktivitas": {"type": "string"},
                "pembelajaran": {"type": "string"},
                "kendala": {"type": "string"},
            },
            "required": ["uraian_aktivitas", "pembelajaran", "kendala"],
        }

        for index, model in enumerate(GEMINI_MODELS):
            try:
                logger.info(
                    "Calling Gemini model %s (%d/%d) for dynamic logbook generation.",
                    model,
                    index + 1,
                    len(GEMINI_MODELS),
                )
                response = client.models.generate_content(
                    model=model,
                    contents=raw_context,
                    config=genai.types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        response_schema=response_schema,
                    ),
                )
                result = json.loads(response.text)
                if not all(
                    field in result and isinstance(result[field], str)
                    for field in REQUIRED_FIELDS
                ):
                    raise ValueError(f"Gemini response missing required fields: {result}")
                if not all(result[field].strip() for field in REQUIRED_FIELDS):
                    raise ValueError("Gemini returned an empty logbook field")

                formatted = {
                    field: _ensure_min_length(result[field], field)
                    for field in REQUIRED_FIELDS
                }
                logger.info("Gemini API formatting successful with model %s.", model)
                return formatted
            except Exception as exc:
                error_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
                error_text = str(exc)
                is_retryable = error_code in (429, 503) or "429" in error_text or "503" in error_text
                logger.warning(
                    "Gemini model %s failed (code=%s, retryable=%s): %s",
                    model,
                    error_code,
                    is_retryable,
                    exc,
                )
                if is_retryable and index < len(GEMINI_MODELS) - 1:
                    logger.info("Waiting 2 seconds before trying the next Gemini model.")
                    time.sleep(2)

        logger.error("All Gemini models failed; using the configured local fallback.")
        return None
    except Exception as exc:
        logger.exception("Gemini client initialization failed; falling back: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Priority 3: Fallback templates
# ---------------------------------------------------------------------------

def get_fallback_template() -> dict:
    """Pick a template entry from config/templates.json based on today's weekday.

    Falls back to general_pool if no weekday-specific template exists.

    Returns:
        Dict with 'uraian_aktivitas', 'pembelajaran', and 'kendala' keys
        (each >= 120 chars).
    """
    if CUSTOM_NOTE:
        note = CUSTOM_NOTE.rstrip(" .!?;:")
        smart_note = {
            "uraian_aktivitas": (
                f"Melaksanakan kegiatan utama berupa {note}. "
                "Aktivitas dilakukan secara terstruktur melalui penyiapan langkah kerja, pelaksanaan teknis, "
                "pemeriksaan hasil, dan penyusunan dokumentasi agar setiap temuan serta keputusan dapat "
                "ditelusuri dan menjadi dasar tindak lanjut pekerjaan berikutnya."
            ),
            "pembelajaran": (
                f"Dari kegiatan {note}, memperoleh pemahaman yang lebih baik mengenai penerapan proses kerja "
                "teknis secara sistematis, pentingnya memvalidasi hasil berdasarkan bukti, serta cara "
                "mendokumentasikan analisis dan rekomendasi dengan bahasa profesional agar mudah dipahami "
                "oleh mentor maupun anggota tim terkait."
            ),
            "kendala": (
                f"Dalam pelaksanaan {note}, perhatian utama diarahkan pada kemungkinan perbedaan hasil "
                "pengujian, kelengkapan data, dan ketepatan interpretasi temuan. Penyesuaian dilakukan dengan "
                "memeriksa ulang konfigurasi, mencatat bukti pendukung, serta mengomunikasikan hasil secara "
                "bertahap sehingga kendala teknis dapat dikendalikan dengan baik."
            ),
        }
        return {
            field: _ensure_min_length(smart_note[field], field)
            for field in REQUIRED_FIELDS
        }

    chosen = None
    if TEMPLATES_PATH.exists():
        with open(TEMPLATES_PATH, "r", encoding="utf-8") as f:
            templates = json.load(f)

        weekday = get_today_weekday()
        weekday_entries = templates.get("weekday_templates", {}).get(weekday, [])
        if weekday_entries:
            chosen = random.choice(weekday_entries)
        else:
            general = templates.get("general_pool", [])
            if general:
                chosen = random.choice(general)

    if chosen is None:
        chosen = {
            "uraian_aktivitas": (
                "Melaksanakan tugas pengembangan serta pemeliharaan sistem harian secara terstruktur "
                "sesuai arahan mentor, spesifikasi teknis proyek, dan target kerja mingguan yang telah disepakati."
            ),
            "pembelajaran": (
                "Memperdalam pemahaman mengenai alur kerja pengembangan perangkat lunak secara kolaboratif, "
                "penerapan standar kualitas kode yang baik, serta peningkatan ketelitian dalam pengujian."
            ),
            "kendala": (
                "Secara umum seluruh rangkaian kegiatan harian berjalan lancar tanpa hambatan besar; "
                "hanya dilakukan penyesuaian teknis rutin terhadap detail implementasi yang berhasil diatasi dengan baik."
            ),
        }

    return {
        field: _ensure_min_length(chosen.get(field, ""), field)
        for field in REQUIRED_FIELDS
    }


# ---------------------------------------------------------------------------
# Main context gathering pipeline
# ---------------------------------------------------------------------------

def gather_context(previous_entries: list[str] | str | None = None) -> dict:
    """Execute the full context-gathering pipeline.

    Priority chain:
    1. Explicit CUSTOM_NOTE from Telegram/workflow input
    2. Telegram notes from today
    3. GitHub activity from today
    4. Previous Monev logbook entries, used as continuity/style context
    5. Fallback template

    If raw context is found from any dynamic source, it is formatted via Gemini API.
    If Gemini fails, the configured fallback template is used.

    Returns:
        Dict with keys: 'uraian_aktivitas', 'pembelajaran', 'kendala', 'source'.
    """
    history_context = ""
    if previous_entries:
        entries = [previous_entries] if isinstance(previous_entries, str) else previous_entries
        history_context = "\n".join(
            f"- Entri logbook sebelumnya: {entry.strip()}"
            for entry in entries if entry and entry.strip()
        )

    # Priority 1: explicit short note. This avoids getUpdates and guarantees
    # a manually supplied note wins over stale Telegram/GitHub activity.
    if CUSTOM_NOTE:
        raw_context = (
            "Catatan singkat kegiatan hari ini dari Telegram:\n"
            f"{CUSTOM_NOTE}"
        )
        source = f'Telegram Note: "{CUSTOM_NOTE}"'
    else:
        # Priority 2: Telegram notes
        raw_context = gather_telegram_notes()
        source = "Telegram Note"

    # Priority 3: GitHub activity
    if not raw_context:
        raw_context = gather_github_activity()
        source = "GitHub Activity"

    # History is reference context, not a replacement for today's activity.
    if raw_context and history_context:
        raw_context = f"Aktivitas hari ini:\n{raw_context}\n\nKonteks kesinambungan:\n{history_context}"

    if not raw_context and history_context:
        raw_context = (
            "Tidak ada catatan Telegram atau commit GitHub hari ini. Gunakan riwayat berikut "
            "sebagai konteks proyek, tugas magang, dan gaya penulisan untuk menyusun laporan "
            "hari ini secara berkesinambungan:\n" + history_context
        )
        source = "Monev History"

    # If we have raw context, try Gemini formatting
    if raw_context:
        formatted = format_with_gemini(raw_context)
        if formatted:
            return {
                "uraian_aktivitas": formatted["uraian_aktivitas"],
                "pembelajaran": formatted["pembelajaran"],
                "kendala": formatted["kendala"],
                "source": source,
            }

    # Priority 5: Fallback template
    template = get_fallback_template()
    return {
        "uraian_aktivitas": template["uraian_aktivitas"],
        "pembelajaran": template["pembelajaran"],
        "kendala": template["kendala"],
        "source": (
            f'Smart Note Expansion (Telegram Note: "{CUSTOM_NOTE}")'
            if CUSTOM_NOTE else "Fallback Template"
        ),
    }
