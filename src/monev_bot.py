"""Monev MagangHub Attendance & Logbook Bot — CLI entrypoint and Playwright automation."""

import argparse
import base64
import json
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

# Ensure the project root is on sys.path so `src` is importable when running
# this file directly (e.g. `python src/monev_bot.py`).
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from dotenv import load_dotenv

# Load .env for local development (no-op if file doesn't exist)
load_dotenv()

from src.context_gatherer import gather_context, get_today_wib
from src.holiday_checker import check_holiday
from src.telegram_client import (
    build_preview_keyboard,
    build_reminder_keyboard,
    get_today_notes,
    send_message,
    send_photo,
)

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SELECTORS_PATH = PROJECT_ROOT / "config" / "selectors.json"
BASE_URL = os.environ.get(
    "MONEV_BASE_URL", "https://monev.maganghub.kemnaker.go.id"
).rstrip("/")
DASHBOARD_URL = f"{BASE_URL}/dashboard"
RIWAYAT_URL = f"{BASE_URL}/dashboard/riwayat"
RIWAYAT_EDIT_URL_TEMPLATE = (
    f"{BASE_URL}/dashboard/riwayat?date={{date}}&view=edit"
)
STATE_DIR = PROJECT_ROOT / ".monev_state"

BULAN_ID = [
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]


def load_selectors() -> dict:
    """Load DOM selectors from config/selectors.json."""
    with open(SELECTORS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def get_riwayat_edit_url(date_str: str | None = None) -> str:
    """Build the Monev riwayat edit URL for the given or today's WIB date."""
    target_date = date_str or get_today_wib()
    return RIWAYAT_EDIT_URL_TEMPLATE.format(date=target_date)


def get_previous_workday(today_str: str) -> str:
    """Find the most recent workday (Mon-Fri) before today_str (YYYY-MM-DD)."""
    dt = datetime.strptime(today_str, "%Y-%m-%d") - timedelta(days=1)
    while dt.weekday() >= 5:  # 5 = Saturday, 6 = Sunday
        dt -= timedelta(days=1)
    return dt.strftime("%Y-%m-%d")


def _format_tanggal_id(target_date: str) -> str:
    """Format YYYY-MM-DD menjadi '30 November 2026' sesuai tampilan portal Monev."""
    dt = datetime.strptime(target_date, "%Y-%m-%d")
    return f"{dt.day} {BULAN_ID[dt.month]} {dt.year}"


def _draft_path(target_date: str | None = None) -> Path:
    """Return the local draft state path for a WIB date."""
    return STATE_DIR / f"draft_{target_date or get_today_wib()}.json"


def _load_draft(target_date: str) -> dict | None:
    path = _draft_path(target_date)
    try:
        with path.open("r", encoding="utf-8") as handle:
            draft = json.load(handle)
        if all(draft.get(field) for field in ("uraian_aktivitas", "pembelajaran", "kendala")):
            return draft
    except (OSError, json.JSONDecodeError):
        logger.info("No usable saved draft at %s.", path)
    return None


def _save_draft(target_date: str, context: dict, telegram_notes: list[str]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        **{field: context[field] for field in ("uraian_aktivitas", "pembelajaran", "kendala")},
        "source": context.get("source", "unknown"),
        "custom_note": os.environ.get("CUSTOM_NOTE", "").strip(),
        "date": target_date,
        "telegram_notes": telegram_notes,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
    with _draft_path(target_date).open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


def _history_entries(page, limit: int = 5) -> list[str]:
    """Extract the latest logbook entries from the authenticated riwayat page."""
    page.goto(RIWAYAT_URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    entries: list[str] = []
    for row in page.locator("table tr").all_inner_texts():
        cleaned = " ".join(row.split())
        if cleaned and len(cleaned) > 30:
            entries.append(cleaned)
    if not entries:
        body = page.inner_text("body")
        entries = [" ".join(line.split()) for line in body.splitlines() if len(line.strip()) > 60]
    # Keep the context bounded and avoid returning navigation boilerplate.
    return entries[-limit:]


def _fill_logbook_form(page, selectors: dict, context: dict) -> None:
    att_sel = selectors["attendance"]
    textareas = page.locator("textarea")
    fields = (
        (att_sel.get("uraian_aktivitas_textarea") or att_sel.get("uraian_aktivitas"), "uraian_aktivitas"),
        (att_sel.get("pembelajaran_textarea") or att_sel.get("pembelajaran"), "pembelajaran"),
        (att_sel.get("kendala_textarea") or att_sel.get("kendala"), "kendala"),
    )
    for index, (selector, field) in enumerate(fields):
        if selector and page.locator(selector).count() > 0:
            page.fill(selector, context[field])
        else:
            textareas.nth(index).fill(context[field])
    page.check(att_sel["agreement_checkbox"])


def _context_for_today(page=None, selectors: dict | None = None, target_date: str | None = None) -> dict:
    """Load a matching draft unless new Telegram notes require regeneration."""
    target_date = target_date or get_today_wib()
    custom_note = os.environ.get("CUSTOM_NOTE", "").strip()
    # CUSTOM_NOTE is the explicit highest-priority source; avoid getUpdates
    # entirely when it is present.
    notes = [] if custom_note else get_today_notes(target_date)
    draft = _load_draft(target_date)
    if draft and not custom_note and (
        draft.get("custom_note") or draft.get("telegram_notes", []) == notes
    ):
        logger.info("Using saved preview draft for %s; Telegram notes unchanged.", target_date)
        return {field: draft[field] for field in ("uraian_aktivitas", "pembelajaran", "kendala", "source")}

    history = _history_entries(page) if page is not None else []
    if page is not None:
        page.goto(get_riwayat_edit_url(target_date), wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
    context = gather_context(previous_entries=history)
    _save_draft(target_date, context, notes)
    return context


def get_geolocation_context_options() -> dict:
    """Build Playwright browser context options with geolocation, locale, and saved session."""
    options: dict = {
        "locale": "id-ID",
        "timezone_id": "Asia/Jakarta",
        "viewport": {"width": 1366, "height": 768},
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
    }

    lat_str = os.environ.get("MAGANG_LAT", "").strip()
    lon_str = os.environ.get("MAGANG_LON", "").strip()
    if lat_str and lon_str:
        options["permissions"] = ["geolocation"]
        options["geolocation"] = {
            "latitude": float(lat_str),
            "longitude": float(lon_str),
        }
    else:
        logger.warning(
            "MAGANG_LAT or MAGANG_LON not set; browser context created without geolocation."
        )

    session_b64 = os.environ.get("MONEV_SESSION_B64", "").strip()
    if session_b64:
        try:
            decoded_json = base64.b64decode(session_b64).decode("utf-8")
            options["storage_state"] = json.loads(decoded_json)
            logger.info("Loaded MONEV_SESSION_B64 storage state.")
        except Exception as exc:
            logger.warning("Failed to decode MONEV_SESSION_B64: %s", exc)

    return options


def check_already_filled(page, selectors: dict) -> bool:
    """Check if attendance is already filled on the currently loaded portal page.

    Args:
        page: Playwright page object.
        selectors: Loaded selectors dict.

    Returns:
        True if already filled, False otherwise.
    """
    try:
        body_text = page.inner_text("body")
        if "Tambah laporan" in body_text:
            return False

        # Jika ada textarea dan masih kosong -> belum terisi
        textareas = page.locator("textarea")
        if textareas.count() > 0:
            return len(textareas.first.input_value().strip()) > 0

        # Jika tidak ada form Tambah laporan dan sudah muncul rincian Uraian Aktivitas -> sudah terisi
        if "Uraian Aktivitas" in body_text and (
            "Hadir disetujui" in body_text
            or "Izin disetujui" in body_text
            or "Menunggu Tindakan Mentor" in body_text
            or "Perlu Tindakan Anda" in body_text
            or "Kehadiran Ditolak" in body_text
        ):
            return True

        indicator = selectors.get("attendance", {}).get("already_filled_indicator", "")
        if indicator:
            return page.locator(indicator).count() > 0
        return False
    except Exception:
        return False


def _is_logged_in(page) -> bool:
    """Return True if the current page is on the authenticated Monev portal."""
    url = page.url
    parsed_url = urlparse(url)
    production_host = "monev.maganghub.kemnaker.go.id"
    allowed_host = parsed_url.hostname == production_host
    if os.environ.get("MONEV_BASE_URL", "").strip():
        configured = urlparse(BASE_URL)
        allowed_host = (
            parsed_url.scheme == configured.scheme
            and parsed_url.netloc == configured.netloc
        )

    if allowed_host and "/login" not in url and "account.kemnaker.go.id" not in url:
        try:
            if page.locator("text=Halo,").count() > 0 or page.locator("text=Riwayat").count() > 0:
                return True
        except Exception:
            pass
    return False


def login_to_portal(page, selectors: dict):
    """Ensure an authenticated session on the Monev portal (via saved cookies or SSO login).

    Args:
        page: Playwright page object.
        selectors: Loaded selectors dict.
    """
    has_session = bool(os.environ.get("MONEV_SESSION_B64", "").strip())

    if has_session:
        page.goto(DASHBOARD_URL, wait_until="domcontentloaded")
        try:
            page.locator("text=Halo,").wait_for(state="visible", timeout=45000)
        except Exception:
            pass

        if _is_logged_in(page):
            logger.info("Authenticated via saved session cookies (%s).", page.url)
            return
        logger.warning("Saved session expired or redirected to login (%s).", page.url)

    # An explicit local base URL is authoritative for local mock testing.
    # With MONEV_BASE_URL unset, preserve the existing production login target.
    monev_url = (
        DASHBOARD_URL
        if os.environ.get("MONEV_BASE_URL", "").strip()
        else os.environ.get("MONEV_URL", "")
    )
    username = os.environ.get("MONEV_USERNAME", "")
    password = os.environ.get("MONEV_PASSWORD", "")

    page.goto(monev_url, wait_until="domcontentloaded")
    try:
        page.locator("text=Halo,").wait_for(state="visible", timeout=15000)
    except Exception:
        pass

    if _is_logged_in(page):
        logger.info("Redirected directly to authenticated dashboard (%s).", page.url)
        return

    page_html = page.content()
    if "Verify you are human" in page_html or "Performing security verification" in page_html:
        raise RuntimeError(
            "Terblokir verifikasi Cloudflare Turnstile di account.kemnaker.go.id. "
            "Jalankan scripts/save_session.py di lokal dan perbarui secret MONEV_SESSION_B64."
        )

    login_sel = selectors["login"]
    page.wait_for_selector(login_sel["username_input"], timeout=15000)
    page.fill(login_sel["username_input"], username)
    page.fill(login_sel["password_input"], password)
    page.click(login_sel["submit_button"])
    page.wait_for_timeout(3000)

    if "Terjadi kesalahan pada server" in page.content():
        raise RuntimeError(
            "Login SSO SIAPkerja ditolak server ('Terjadi kesalahan pada server'). "
            "Perbarui secret MONEV_SESSION_B64 dari lokal."
        )

    page.locator("text=Halo,").wait_for(state="visible", timeout=45000)


def _detect_approval_label(text: str) -> str:
    """Parse exact approval status labels from the Monev portal."""
    lowered = text.lower()
    if any(k in lowered for k in ["hadir disetujui", "izin disetujui", "disetujui", "approved"]):
        return "✅ Sudah disetujui"
    if any(k in lowered for k in ["kehadiran ditolak", "ditolak", "rejected"]):
        return "❌ Ditolak"
    if any(k in lowered for k in ["perlu tindakan anda", "revisi", "revision"]):
        return "🔄 Perlu revisi"
    if "menunggu tindakan mentor" in lowered:
        return "⏳ Menunggu tindakan mentor"
    return "⏳ Belum disetujui"


def _check_date_attendance_and_approval(page, selectors: dict, target_date: str) -> dict:
    """Check whether target_date (YYYY-MM-DD) is filled and its approval status."""
    edit_url = get_riwayat_edit_url(target_date)
    page.goto(edit_url, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)

    body_text = page.inner_text("body")

    # 1. Cek apakah form masih kosong ("Tambah laporan" atau textarea kosong)
    if "Tambah laporan" in body_text:
        return {"filled": False, "approval": "-"}

    textareas = page.locator("textarea")
    if textareas.count() > 0 and len(textareas.first.input_value().strip()) == 0:
        return {"filled": False, "approval": "-"}

    # 2. Ambil teks mulai dari judul tanggal (misal "27 November 2026") agar tidak tercampur legenda kalender
    tanggal_id = _format_tanggal_id(target_date)
    detail_text = body_text
    if tanggal_id in body_text:
        detail_text = body_text.split(tanggal_id, 1)[1]

    return {
        "filled": True,
        "approval": _detect_approval_label(detail_text),
    }


def run_status(dry_run: bool = False):
    """Execute the 'status' mode: inspect today & previous workday attendance + approval."""
    today_str = get_today_wib()
    prev_workday_str = get_previous_workday(today_str)
    is_holiday, holiday_reason = check_holiday()
    selectors = load_selectors()

    if dry_run:
        logger.info("[DRY-RUN] Mode: status")
        logger.info("[DRY-RUN] Today: %s (holiday=%s)", today_str, is_holiday)
        logger.info("[DRY-RUN] Previous workday: %s", prev_workday_str)
        print(f"[DRY-RUN] Status check for today={today_str}, prev={prev_workday_str}")
        return

    from playwright.sync_api import sync_playwright

    context_options = get_geolocation_context_options()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        browser_context = browser.new_context(**context_options)
        page = browser_context.new_page()

        try:
            login_to_portal(page, selectors)

            prev_status = _check_date_attendance_and_approval(page, selectors, prev_workday_str)
            if prev_status["filled"]:
                prev_line = (
                    "• Pengisian: ✅ Selesai (Sudah absen)\n"
                    f"• Persetujuan: {prev_status['approval']}"
                )
            else:
                prev_line = (
                    "• Pengisian: ⚠️ Belum selesai (Belum absen)\n"
                    "• Persetujuan: -"
                )

            if is_holiday:
                status_text = (
                    "📊 *Status Absensi Monev MagangHub*\n\n"
                    f"📅 *Hari Ini ({today_str}):*\n"
                    f"• Status: 🏖️ Hari ini libur ({holiday_reason})\n\n"
                    f"🗓️ *Absen Sebelumnya ({prev_workday_str}):*\n"
                    f"{prev_line}"
                )
            else:
                today_status = _check_date_attendance_and_approval(page, selectors, today_str)
                if today_status["filled"]:
                    today_line = (
                        "• Pengisian: ✅ Sudah absen\n"
                        f"• Persetujuan: {today_status['approval']}"
                    )
                else:
                    today_line = (
                        "• Pengisian: ⏳ Belum absen\n"
                        "• Persetujuan: -"
                    )

                status_text = (
                    "📊 *Status Absensi Monev MagangHub*\n\n"
                    f"📅 *Hari Ini ({today_str}):*\n"
                    f"{today_line}\n\n"
                    f"🗓️ *Absen Sebelumnya ({prev_workday_str}):*\n"
                    f"{prev_line}"
                )

            send_message(status_text)
            logger.info("Status report sent to Telegram.")
            print("📊 Laporan status berhasil dikirim ke Telegram.")

        except Exception as exc:
            logger.error("Error during status mode: %s", exc)
            _handle_error(page, exc)
            sys.exit(1)
        finally:
            browser_context.close()
            browser.close()


def run_remind(dry_run: bool = False):
    """Execute the 'remind' mode: check attendance and send reminder if needed.

    Args:
        dry_run: If True, skip browser automation and simulate the check.
    """
    monev_url = os.environ.get("MONEV_URL", "")
    edit_url = get_riwayat_edit_url()
    selectors = load_selectors()

    if dry_run:
        logger.info("[DRY-RUN] Mode: remind")
        logger.info("[DRY-RUN] Would login to %s", monev_url)
        logger.info("[DRY-RUN] Would navigate to %s", edit_url)
        logger.info("[DRY-RUN] Geolocation options: %s", get_geolocation_context_options())
        logger.info("[DRY-RUN] Would check if attendance is already filled.")
        logger.info("[DRY-RUN] Simulating: attendance NOT yet filled.")

        reminder_text = (
            "⏰ *Pengingat Absensi Monev MagangHub*\n\n"
            "Absensi hari ini belum terisi!\n\n"
            "💡 Kamu bisa membalas chat ini dengan catatan singkat kegiatan hari ini "
            "(misal: _\"hari ini fixing bug auth dan meeting sprint\"_), "
            "lalu bot akan mengisi absensi secara otomatis saat jadwal auto-fill.\n\n"
            "Atau gunakan tombol di bawah:"
        )
        keyboard = build_reminder_keyboard(monev_url or edit_url)
        logger.info("[DRY-RUN] Reminder text:\n%s", reminder_text)
        logger.info("[DRY-RUN] Keyboard: %s", json.dumps(keyboard, indent=2))
        print("[DRY-RUN] Reminder would be sent to Telegram.")
        return

    # Real execution with Playwright
    from playwright.sync_api import sync_playwright

    context_options = get_geolocation_context_options()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        browser_context = browser.new_context(**context_options)
        page = browser_context.new_page()

        try:
            login_to_portal(page, selectors)

            page.goto(edit_url, wait_until="domcontentloaded")
            page.wait_for_timeout(2000)

            if check_already_filled(page, selectors):
                logger.info("Attendance already filled for today. Exiting.")
                print("✅ Absensi hari ini sudah terisi.")
                return

            # Not yet filled — send reminder
            reminder_text = (
                "⏰ *Pengingat Absensi Monev MagangHub*\n\n"
                "Absensi hari ini belum terisi!\n\n"
                "💡 Kamu bisa membalas chat ini dengan catatan singkat kegiatan hari ini "
                "(misal: _\"hari ini fixing bug auth dan meeting sprint\"_), "
                "lalu bot akan mengisi absensi secara otomatis saat jadwal auto-fill.\n\n"
                "Atau gunakan tombol di bawah:"
            )
            keyboard = build_reminder_keyboard(monev_url or edit_url)
            send_message(reminder_text, reply_markup=keyboard)
            logger.info("Reminder sent to Telegram.")
            print("📨 Pengingat telah dikirim ke Telegram.")

        except Exception as exc:
            logger.error("Error during remind mode: %s", exc)
            _handle_error(page, exc)
            sys.exit(1)
        finally:
            browser_context.close()
            browser.close()


def _send_context_details(context: dict, heading: str) -> str:
    return (
        f"{heading}\n\n"
        f"📋 *Uraian Aktivitas:*\n{context['uraian_aktivitas']}\n\n"
        f"📚 *Pembelajaran:*\n{context['pembelajaran']}\n\n"
        f"🛠️ *Kendala:*\n{context['kendala']}\n\n"
        f"📌 *Sumber:* `{context.get('source', '-')}`"
    )


def run_preview(dry_run: bool = False):
    """Generate and display a draft without clicking the portal save button."""
    target_date = get_today_wib()
    edit_url = get_riwayat_edit_url(target_date)
    selectors = load_selectors()
    if dry_run:
        logger.info("[DRY-RUN] Mode: preview; would login, check attendance, fill form, and screenshot without saving.")
        context = _context_for_today()
        print("[DRY-RUN] Preview payload:")
        print(json.dumps(context, indent=2, ensure_ascii=False))
        return

    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        browser_context = browser.new_context(**get_geolocation_context_options())
        page = browser_context.new_page()
        try:
            login_to_portal(page, selectors)
            page.goto(edit_url, wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            if check_already_filled(page, selectors):
                logger.info("Attendance already filled for today; preview stopped.")
                send_message(
                    f"✅ Absensi hari ini ({target_date}) sudah tersimpan di portal Monev. "
                    "Pratinjau baru tidak dibuat."
                )
                print("✅ Absensi hari ini sudah terisi.")
                return

            context = _context_for_today(page, selectors, target_date)
            _fill_logbook_form(page, selectors, context)
            preview_path = "preview.png"
            page.screenshot(path=preview_path, full_page=True)
            details = _send_context_details(context, "📝 *Pratinjau Logbook Monev*")
            keyboard = build_preview_keyboard(os.environ.get("MONEV_URL") or edit_url)
            send_photo(preview_path, caption="📝 *Pratinjau form sudah diisi; belum disimpan.*")
            send_message(details + "\n\nPilih *Konfirmasi Simpan & Kirim* atau balas dengan revisi.", reply_markup=keyboard)
            logger.info("Preview generated and sent; save button was not clicked.")
            print("📝 Preview berhasil dibuat dan dikirim ke Telegram.")
        except Exception as exc:
            logger.error("Error during preview mode: %s", exc)
            _handle_error(page, exc)
            sys.exit(1)
        finally:
            browser_context.close()
            browser.close()


def run_autofill(dry_run: bool = False):
    """Execute the 'autofill' mode: gather context, fill attendance form.

    Args:
        dry_run: If True, run context gathering but skip browser automation.
    """
    edit_url = get_riwayat_edit_url()
    selectors = load_selectors()

    if dry_run:
        logger.info("[DRY-RUN] Mode: autofill")
        logger.info("[DRY-RUN] Target URL: %s", edit_url)
        logger.info("[DRY-RUN] Geolocation options: %s", get_geolocation_context_options())
        logger.info("[DRY-RUN] Gathering context...")

        context = _context_for_today()
        logger.info("[DRY-RUN] Context gathered:")
        logger.info("[DRY-RUN]   Source: %s", context["source"])
        logger.info(
            "[DRY-RUN]   Uraian Aktivitas (%d chars): %s",
            len(context["uraian_aktivitas"]),
            context["uraian_aktivitas"],
        )
        logger.info(
            "[DRY-RUN]   Pembelajaran (%d chars): %s",
            len(context["pembelajaran"]),
            context["pembelajaran"],
        )
        logger.info(
            "[DRY-RUN]   Kendala (%d chars): %s",
            len(context["kendala"]),
            context["kendala"],
        )

        print("[DRY-RUN] Auto-fill payload:")
        print(json.dumps(context, indent=2, ensure_ascii=False))
        return

    # Real execution with Playwright
    from playwright.sync_api import sync_playwright

    context_options = get_geolocation_context_options()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        browser_context = browser.new_context(**context_options)
        page = browser_context.new_page()

        try:
            login_to_portal(page, selectors)

            # Open today's riwayat edit URL directly
            logger.info("Navigating directly to %s", edit_url)
            page.goto(edit_url, wait_until="domcontentloaded")
            page.wait_for_timeout(2000)

            if check_already_filled(page, selectors):
                logger.info("Attendance already filled for today. Exiting.")
                print("✅ Absensi hari ini sudah terisi.")
                return

            # Reuse preview draft when Telegram notes have not changed; otherwise regenerate.
            context = _context_for_today(page, selectors)
            logger.info(
                "Context gathered — Source: %s, lengths: uraian=%d, pembelajaran=%d, kendala=%d",
                context["source"],
                len(context["uraian_aktivitas"]),
                len(context["pembelajaran"]),
                len(context["kendala"]),
            )

            _fill_logbook_form(page, selectors, context)
            att_sel = selectors["attendance"]
            page.click(att_sel["save_button"])
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(3000)

            # Take proof screenshot
            proof_path = "proof.png"
            page.screenshot(path=proof_path, full_page=True)

            # Send proof to Telegram (respect Telegram's 1024-char caption limit)
            detail_text = (
                "✅ *Absensi Monev Berhasil Diisi!*\n\n"
                f"📋 *Uraian Aktivitas:*\n{context['uraian_aktivitas']}\n\n"
                f"📚 *Pembelajaran:*\n{context['pembelajaran']}\n\n"
                f"🛠️ *Kendala:*\n{context['kendala']}\n\n"
                f"📌 *Sumber:* `{context['source']}`"
            )
            if len(detail_text) <= 1024:
                send_photo(proof_path, caption=detail_text)
            else:
                send_photo(
                    proof_path,
                    caption=(
                        "✅ *Absensi Monev Berhasil Diisi!*\n"
                        f"📌 *Sumber:* `{context['source']}`"
                    ),
                )
                send_message(detail_text)

            logger.info("Proof screenshot sent to Telegram.")
            print("✅ Absensi berhasil diisi dan bukti dikirim ke Telegram.")

            # Clean up screenshot
            if os.path.exists(proof_path):
                os.remove(proof_path)

        except Exception as exc:
            logger.error("Error during autofill mode: %s", exc)
            _handle_error(page, exc)
            sys.exit(1)
        finally:
            browser_context.close()
            browser.close()


def _handle_error(page, exc: Exception):
    """Capture error screenshot and send alert to Telegram.

    Args:
        page: Playwright page object.
        exc: The exception that occurred.
    """
    error_path = "error.png"
    try:
        page.screenshot(path=error_path, full_page=True)
        error_msg = (
            "❌ *Error pada Bot Monev!*\n\n"
            f"`{type(exc).__name__}: {exc}`\n\n"
            "Screenshot error terlampir."
        )
        send_photo(error_path, caption=error_msg)
    except Exception as send_exc:
        logger.error("Failed to send error alert to Telegram: %s", send_exc)
        try:
            send_message(f"❌ *Error pada Bot Monev!*\n\n`{type(exc).__name__}: {exc}`")
        except Exception:
            pass
    finally:
        if os.path.exists(error_path):
            os.remove(error_path)


def main():
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Monev MagangHub Attendance & Logbook Bot"
    )
    parser.add_argument(
        "--mode",
        choices=["remind", "preview", "autofill", "status"],
        required=True,
        help="Execution mode: 'remind', 'preview', 'autofill', or 'status'.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Run the full pipeline without opening the browser or submitting to the portal.",
    )

    args = parser.parse_args()

    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    # Check holiday before running Playwright, Gemini API, or Telegram (except in 'status' mode)
    is_holiday, holiday_reason = check_holiday()
    if is_holiday and args.mode != "status":
        prefix = "[DRY-RUN] " if args.dry_run else ""
        logger.info("%sHari libur terdeteksi (%s). Bot berhenti otomatis.", prefix, holiday_reason)
        print(f"{prefix}Hari ini libur: {holiday_reason}. Bot tidak dijalankan.")
        sys.exit(0)

    logger.info("Starting bot — mode=%s, dry_run=%s", args.mode, args.dry_run)

    if args.mode == "remind":
        run_remind(dry_run=args.dry_run)
    elif args.mode == "preview":
        run_preview(dry_run=args.dry_run)
    elif args.mode == "autofill":
        run_autofill(dry_run=args.dry_run)
    elif args.mode == "status":
        run_status(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
