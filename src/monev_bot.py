"""Monev MagangHub Attendance & Logbook Bot — CLI entrypoint and Playwright automation."""

import argparse
import json
import logging
import os
import sys
from pathlib import Path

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
from src.telegram_client import build_reminder_keyboard, send_message, send_photo

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SELECTORS_PATH = PROJECT_ROOT / "config" / "selectors.json"
RIWAYAT_EDIT_URL_TEMPLATE = (
    "https://monev.maganghub.kemnaker.go.id/dashboard/riwayat?date={date}&view=edit"
)


def load_selectors() -> dict:
    """Load DOM selectors from config/selectors.json."""
    with open(SELECTORS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def get_riwayat_edit_url(date_str: str | None = None) -> str:
    """Build the Monev riwayat edit URL for the given or today's WIB date."""
    target_date = date_str or get_today_wib()
    return RIWAYAT_EDIT_URL_TEMPLATE.format(date=target_date)


def get_geolocation_context_options() -> dict:
    """Build Playwright browser context options with geolocation permissions."""
    lat_str = os.environ.get("MAGANG_LAT", "").strip()
    lon_str = os.environ.get("MAGANG_LON", "").strip()
    if lat_str and lon_str:
        return {
            "permissions": ["geolocation"],
            "geolocation": {
                "latitude": float(lat_str),
                "longitude": float(lon_str),
            },
        }

    logger.warning(
        "MAGANG_LAT or MAGANG_LON not set; browser context created without geolocation."
    )
    return {}


def check_already_filled(page, selectors: dict) -> bool:
    """Check if today's attendance is already filled on the portal page.

    Args:
        page: Playwright page object.
        selectors: Loaded selectors dict.

    Returns:
        True if already filled, False otherwise.
    """
    indicator = selectors["attendance"]["already_filled_indicator"]
    try:
        element = page.locator(indicator)
        return element.count() > 0
    except Exception:
        return False


def login_to_portal(page, selectors: dict):
    """Log in to the Monev portal using environment credentials.

    Args:
        page: Playwright page object.
        selectors: Loaded selectors dict.
    """
    monev_url = os.environ.get("MONEV_URL", "")
    username = os.environ.get("MONEV_USERNAME", "")
    password = os.environ.get("MONEV_PASSWORD", "")

    page.goto(monev_url, wait_until="networkidle")

    login_sel = selectors["login"]
    page.fill(login_sel["username_input"], username)
    page.fill(login_sel["password_input"], password)
    page.click(login_sel["submit_button"])
    page.wait_for_load_state("networkidle")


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

            if check_already_filled(page, selectors):
                logger.info("Attendance already filled for today. Exiting.")
                print("✅ Absensi hari ini sudah terisi.")
                return

            page.goto(edit_url, wait_until="networkidle")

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

        context = gather_context()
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

            if check_already_filled(page, selectors):
                logger.info("Attendance already filled for today. Exiting.")
                print("✅ Absensi hari ini sudah terisi.")
                return

            # Open today's riwayat edit URL directly
            logger.info("Navigating directly to %s", edit_url)
            page.goto(edit_url, wait_until="networkidle")

            if check_already_filled(page, selectors):
                logger.info("Attendance already filled for today. Exiting.")
                print("✅ Absensi hari ini sudah terisi.")
                return

            # Gather context
            context = gather_context()
            logger.info(
                "Context gathered — Source: %s, lengths: uraian=%d, pembelajaran=%d, kendala=%d",
                context["source"],
                len(context["uraian_aktivitas"]),
                len(context["pembelajaran"]),
                len(context["kendala"]),
            )

            # Fill the 3-column logbook form and check agreement checkbox
            att_sel = selectors["attendance"]
            page.fill(att_sel["uraian_aktivitas_textarea"], context["uraian_aktivitas"])
            page.fill(att_sel["pembelajaran_textarea"], context["pembelajaran"])
            page.fill(att_sel["kendala_textarea"], context["kendala"])
            page.check(att_sel["agreement_checkbox"])
            page.click(att_sel["save_button"])
            page.wait_for_load_state("networkidle")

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
        choices=["remind", "autofill"],
        required=True,
        help="Execution mode: 'remind' to check & send reminder, 'autofill' to auto-fill attendance.",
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

    # Check holiday before running Playwright, Gemini API, or Telegram
    is_holiday, holiday_reason = check_holiday()
    if is_holiday:
        prefix = "[DRY-RUN] " if args.dry_run else ""
        logger.info("%sHari libur terdeteksi (%s). Bot berhenti otomatis.", prefix, holiday_reason)
        print(f"{prefix}Hari ini libur: {holiday_reason}. Bot tidak dijalankan.")
        sys.exit(0)

    logger.info("Starting bot — mode=%s, dry_run=%s", args.mode, args.dry_run)

    if args.mode == "remind":
        run_remind(dry_run=args.dry_run)
    elif args.mode == "autofill":
        run_autofill(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
