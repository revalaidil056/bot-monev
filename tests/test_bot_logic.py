"""Unit tests for the Monev MagangHub bot logic.

Covers:
- Telegram date filtering
- GitHub activity gathering with mocked API
- Gemini API mocking
- Context gathering pipeline
- Fallback template selection
- CLI dry-run execution
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest

# Ensure src is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.context_gatherer import (
    MIN_FIELD_LENGTH,
    REQUIRED_FIELDS,
    gather_context,
    gather_github_activity,
    gather_telegram_notes,
    get_fallback_template,
    format_with_gemini,
    WIB,
)
from src.holiday_checker import check_holiday, load_custom_holidays
from src.monev_bot import get_geolocation_context_options, get_riwayat_edit_url
from src.telegram_client import get_today_notes, build_reminder_keyboard


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_telegram_update(text: str, chat_id: int, timestamp: int) -> dict:
    """Create a mock Telegram Update object."""
    return {
        "update_id": 123456,
        "message": {
            "message_id": 1,
            "date": timestamp,
            "chat": {"id": chat_id},
            "text": text,
        },
    }


# ---------------------------------------------------------------------------
# Tests: Telegram date filtering
# ---------------------------------------------------------------------------

class TestTelegramDateFilter:
    """Test that Telegram notes are correctly filtered by date and chat ID."""

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "fake_token", "TELEGRAM_CHAT_ID": "12345"})
    @patch("src.telegram_client.requests.get")
    def test_filters_today_messages_only(self, mock_get):
        """Only messages from today (WIB) should be returned."""
        # Create timestamps: one for today, one for yesterday
        today_wib = datetime.now(WIB)
        today_str = today_wib.strftime("%Y-%m-%d")

        # Today at 10:00 WIB
        today_ts = int(
            datetime(
                today_wib.year, today_wib.month, today_wib.day,
                10, 0, 0, tzinfo=WIB
            ).timestamp()
        )
        # Yesterday at 10:00 WIB
        yesterday_ts = today_ts - 86400

        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "ok": True,
                "result": [
                    _make_telegram_update("catatan hari ini", 12345, today_ts),
                    _make_telegram_update("catatan kemarin", 12345, yesterday_ts),
                ],
            },
        )
        mock_get.return_value.raise_for_status = MagicMock()

        notes = get_today_notes(today_str)
        assert notes == ["catatan hari ini"]

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "fake_token", "TELEGRAM_CHAT_ID": "12345"})
    @patch("src.telegram_client.requests.get")
    def test_filters_by_chat_id(self, mock_get):
        """Only messages from the configured chat ID should be returned."""
        today_wib = datetime.now(WIB)
        today_str = today_wib.strftime("%Y-%m-%d")
        today_ts = int(
            datetime(
                today_wib.year, today_wib.month, today_wib.day,
                10, 0, 0, tzinfo=WIB
            ).timestamp()
        )

        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "ok": True,
                "result": [
                    _make_telegram_update("my note", 12345, today_ts),
                    _make_telegram_update("other chat", 99999, today_ts),
                ],
            },
        )
        mock_get.return_value.raise_for_status = MagicMock()

        notes = get_today_notes(today_str)
        assert notes == ["my note"]

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "fake_token", "TELEGRAM_CHAT_ID": "12345"})
    @patch("src.telegram_client.requests.get")
    def test_skips_bot_commands(self, mock_get):
        """Messages starting with '/' should be skipped."""
        today_wib = datetime.now(WIB)
        today_str = today_wib.strftime("%Y-%m-%d")
        today_ts = int(
            datetime(
                today_wib.year, today_wib.month, today_wib.day,
                10, 0, 0, tzinfo=WIB
            ).timestamp()
        )

        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "ok": True,
                "result": [
                    _make_telegram_update("/start", 12345, today_ts),
                    _make_telegram_update("catatan biasa", 12345, today_ts),
                ],
            },
        )
        mock_get.return_value.raise_for_status = MagicMock()

        notes = get_today_notes(today_str)
        assert notes == ["catatan biasa"]

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
    def test_returns_empty_when_no_config(self):
        """Should return empty list when tokens are not configured."""
        notes = get_today_notes("2025-01-01")
        assert notes == []

    @patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "fake_token", "TELEGRAM_CHAT_ID": "12345"})
    @patch("src.telegram_client.requests.get")
    def test_returns_empty_on_network_error(self, mock_get):
        """Should gracefully return empty list when Telegram API fails."""
        import requests

        mock_get.side_effect = requests.ConnectionError("Network unreachable")
        notes = get_today_notes("2026-11-28")
        assert notes == []


# ---------------------------------------------------------------------------
# Tests: GitHub activity gathering
# ---------------------------------------------------------------------------

class TestGitHubActivity:
    """Test GitHub activity gathering with mocked API responses."""

    @patch.dict(os.environ, {"GITHUB_USERNAME": "testuser", "GITHUB_TOKEN": ""})
    @patch("src.context_gatherer.requests.get")
    @patch("src.context_gatherer.get_today_wib")
    def test_extracts_push_event_commits(self, mock_today, mock_get):
        """Should extract commit messages from PushEvent."""
        mock_today.return_value = "2025-06-15"

        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [
                {
                    "type": "PushEvent",
                    "created_at": "2025-06-15T05:00:00Z",  # 12:00 WIB
                    "payload": {
                        "commits": [
                            {"message": "fix: resolve auth bug"},
                            {"message": "feat: add login page"},
                        ]
                    },
                }
            ],
        )
        mock_get.return_value.raise_for_status = MagicMock()

        result = gather_github_activity()
        assert "fix: resolve auth bug" in result
        assert "feat: add login page" in result

    @patch.dict(os.environ, {"GITHUB_USERNAME": "testuser", "GITHUB_TOKEN": ""})
    @patch("src.context_gatherer.requests.get")
    @patch("src.context_gatherer.get_today_wib")
    def test_filters_events_by_date(self, mock_today, mock_get):
        """Should only include events from today."""
        mock_today.return_value = "2025-06-15"

        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: [
                {
                    "type": "PushEvent",
                    "created_at": "2025-06-15T05:00:00Z",
                    "payload": {"commits": [{"message": "today commit"}]},
                },
                {
                    "type": "PushEvent",
                    "created_at": "2025-06-14T05:00:00Z",
                    "payload": {"commits": [{"message": "yesterday commit"}]},
                },
            ],
        )
        mock_get.return_value.raise_for_status = MagicMock()

        result = gather_github_activity()
        assert "today commit" in result
        assert "yesterday commit" not in result

    @patch.dict(os.environ, {"GITHUB_USERNAME": "", "GITHUB_TOKEN": ""})
    def test_skips_when_no_username(self):
        """Should return empty string when GITHUB_USERNAME is not set."""
        result = gather_github_activity()
        assert result == ""


# ---------------------------------------------------------------------------
# Tests: Gemini API mocking
# ---------------------------------------------------------------------------

class TestGeminiFormatting:
    """Test Gemini API formatting with mocked responses."""

    @patch.dict(os.environ, {"GEMINI_API_KEY": ""})
    def test_skips_when_no_api_key(self):
        """Should return None when GEMINI_API_KEY is not set."""
        result = format_with_gemini("some context")
        assert result is None

    @patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key"})
    def test_returns_formatted_result(self):
        """Should return formatted 3-field dict (>=120 chars each) when Gemini succeeds."""
        expected = {
            "uraian_aktivitas": (
                "Melakukan identifikasi serta perbaikan bug pada modul autentikasi pengguna "
                "dan menghadiri rapat koordinasi sprint harian bersama tim pengembang proyek."
            ),
            "pembelajaran": (
                "Memahami mekanisme validasi token sesi agar terhindar dari kesalahan otorisasi "
                "serta cara menyusun estimasi penyelesaian tugas sprint secara lebih terukur."
            ),
            "kendala": (
                "Tidak terdapat kendala besar selama proses pengerjaan; hanya diperlukan penyesuaian "
                "teknis rutin pada konfigurasi variabel lingkungan lokal yang berhasil diatasi."
            ),
        }
        expected_json = json.dumps(expected)

        mock_response = MagicMock()
        mock_response.text = expected_json

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = mock_response

        mock_genai_module = MagicMock()
        mock_genai_module.Client.return_value = mock_client

        with patch.dict("sys.modules", {
            "google": MagicMock(genai=mock_genai_module),
            "google.genai": mock_genai_module,
        }):
            import importlib
            import src.context_gatherer as cg
            importlib.reload(cg)
            result = cg.format_with_gemini("fixing auth bug today")
            importlib.reload(cg)

        assert result is not None
        for field in REQUIRED_FIELDS:
            assert field in result
            assert result[field] == expected[field]
            assert len(result[field]) >= MIN_FIELD_LENGTH

    @patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key"})
    def test_expands_short_fields_to_min_length(self):
        """Short fields returned by Gemini should be expanded to at least 120 chars."""
        short_payload = json.dumps({
            "uraian_aktivitas": "Memperbaiki bug pada fitur autentikasi.",
            "pembelajaran": "Belajar alur validasi token.",
            "kendala": "Tidak ada kendala.",
        })

        mock_response = MagicMock()
        mock_response.text = short_payload

        mock_client = MagicMock()
        mock_client.models.generate_content.return_value = mock_response

        mock_genai_module = MagicMock()
        mock_genai_module.Client.return_value = mock_client

        with patch.dict("sys.modules", {
            "google": MagicMock(genai=mock_genai_module),
            "google.genai": mock_genai_module,
        }):
            import importlib
            import src.context_gatherer as cg
            importlib.reload(cg)
            result = cg.format_with_gemini("fixing auth bug")
            importlib.reload(cg)

        assert result is not None
        for field in REQUIRED_FIELDS:
            assert len(result[field]) >= MIN_FIELD_LENGTH

    @patch.dict(os.environ, {"GEMINI_API_KEY": "fake_key"})
    def test_handles_api_failure_gracefully(self):
        """Should return None when Gemini API raises an exception."""
        with patch("src.context_gatherer.genai", create=True) as mock_genai:
            mock_client = MagicMock()
            mock_genai.Client.return_value = mock_client
            mock_client.models.generate_content.side_effect = Exception("API quota exceeded")

            from src.context_gatherer import format_with_gemini as real_format
            result = real_format("some context")
            assert result is None


# ---------------------------------------------------------------------------
# Tests: Context gathering pipeline
# ---------------------------------------------------------------------------

class TestContextGathering:
    """Test the full context-gathering pipeline."""

    @patch("src.context_gatherer.gather_telegram_notes", return_value="fixing bugs today")
    @patch("src.context_gatherer.format_with_gemini")
    def test_uses_telegram_when_available(self, mock_gemini, mock_telegram):
        """Priority 1: Should use Telegram notes when available."""
        mock_gemini.return_value = {
            "uraian_aktivitas": "A" * 130,
            "pembelajaran": "B" * 130,
            "kendala": "C" * 130,
        }
        result = gather_context()
        assert result["source"] == "Telegram Note"
        assert result["uraian_aktivitas"] == "A" * 130
        assert result["pembelajaran"] == "B" * 130
        assert result["kendala"] == "C" * 130
        mock_telegram.assert_called_once()

    @patch("src.context_gatherer.gather_telegram_notes", return_value="")
    @patch("src.context_gatherer.gather_github_activity", return_value="Commit: add feature X")
    @patch("src.context_gatherer.format_with_gemini")
    def test_falls_back_to_github(self, mock_gemini, mock_github, mock_telegram):
        """Priority 2: Should use GitHub activity when Telegram is empty."""
        mock_gemini.return_value = {
            "uraian_aktivitas": "X" * 130,
            "pembelajaran": "Y" * 130,
            "kendala": "Z" * 130,
        }
        result = gather_context()
        assert result["source"] == "GitHub Activity"
        assert len(result["uraian_aktivitas"]) >= MIN_FIELD_LENGTH
        assert len(result["pembelajaran"]) >= MIN_FIELD_LENGTH
        assert len(result["kendala"]) >= MIN_FIELD_LENGTH

    @patch("src.context_gatherer.gather_telegram_notes", return_value="")
    @patch("src.context_gatherer.gather_github_activity", return_value="")
    def test_falls_back_to_template(self, mock_github, mock_telegram):
        """Priority 3: Should use template when no context is available."""
        result = gather_context()
        assert result["source"] == "Fallback Template"
        for field in REQUIRED_FIELDS:
            assert field in result
            assert len(result[field]) >= MIN_FIELD_LENGTH

    @patch("src.context_gatherer.gather_telegram_notes", return_value="some notes")
    @patch("src.context_gatherer.format_with_gemini", return_value=None)
    def test_gemini_failure_falls_to_template(self, mock_gemini, mock_telegram):
        """Should fall back to template when Gemini fails."""
        result = gather_context()
        assert result["source"] == "Fallback Template"
        for field in REQUIRED_FIELDS:
            assert len(result[field]) >= MIN_FIELD_LENGTH


# ---------------------------------------------------------------------------
# Tests: Fallback templates & selectors
# ---------------------------------------------------------------------------

class TestFallbackTemplate:
    """Test template selection logic and config schema."""

    def test_returns_valid_structure(self):
        """Template should always have 3 keys with >= 120 chars each."""
        template = get_fallback_template()
        for field in REQUIRED_FIELDS:
            assert field in template
            assert isinstance(template[field], str)
            assert len(template[field]) >= MIN_FIELD_LENGTH

    def test_templates_json_valid(self):
        """config/templates.json should be valid JSON with >= 120 chars per field."""
        templates_path = Path(__file__).resolve().parent.parent / "config" / "templates.json"
        with open(templates_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        assert "weekday_templates" in data
        assert "general_pool" in data
        assert len(data["general_pool"]) > 0

        for day, entries in data["weekday_templates"].items():
            for entry in entries:
                for field in REQUIRED_FIELDS:
                    assert field in entry, f"Missing {field} in {day}"
                    assert len(entry[field]) >= MIN_FIELD_LENGTH, (
                        f"{day}.{field} shorter than {MIN_FIELD_LENGTH} chars"
                    )

        for idx, entry in enumerate(data["general_pool"]):
            for field in REQUIRED_FIELDS:
                assert field in entry, f"Missing {field} in general_pool[{idx}]"
                assert len(entry[field]) >= MIN_FIELD_LENGTH, (
                    f"general_pool[{idx}].{field} shorter than {MIN_FIELD_LENGTH} chars"
                )

    def test_selectors_json_valid(self):
        """config/selectors.json should be valid JSON with 3-column form + agreement_checkbox."""
        selectors_path = Path(__file__).resolve().parent.parent / "config" / "selectors.json"
        with open(selectors_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        assert "login" in data
        assert "attendance" in data
        att = data["attendance"]
        for key in (
            "already_filled_indicator",
            "uraian_aktivitas_textarea",
            "pembelajaran_textarea",
            "kendala_textarea",
            "agreement_checkbox",
            "save_button",
        ):
            assert key in att and isinstance(att[key], str) and att[key]


# ---------------------------------------------------------------------------
# Tests: Telegram keyboard builder
# ---------------------------------------------------------------------------

class TestTelegramKeyboard:
    """Test inline keyboard builder."""

    def test_build_reminder_keyboard_structure(self):
        """Should build a valid InlineKeyboardMarkup."""
        keyboard = build_reminder_keyboard("https://monev.example.go.id")
        assert "inline_keyboard" in keyboard
        rows = keyboard["inline_keyboard"]
        assert len(rows) == 2
        # First row: callback button
        assert rows[0][0]["callback_data"] == "trigger_autofill"
        # Second row: URL button
        assert rows[1][0]["url"] == "https://monev.example.go.id"


# ---------------------------------------------------------------------------
# Tests: CLI dry-run
# ---------------------------------------------------------------------------

class TestCLIDryRun:
    """Test CLI entrypoint in dry-run mode."""

    def test_remind_dry_run(self):
        """CLI --mode remind --dry-run should exit with code 0."""
        result = subprocess.run(
            [sys.executable, "src/monev_bot.py", "--mode", "remind", "--dry-run"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0
        assert "DRY-RUN" in result.stdout or "DRY-RUN" in result.stderr

    def test_autofill_dry_run(self):
        """CLI --mode autofill --dry-run should exit with code 0."""
        result = subprocess.run(
            [sys.executable, "src/monev_bot.py", "--mode", "autofill", "--dry-run"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0
        assert "DRY-RUN" in result.stdout or "DRY-RUN" in result.stderr

    def test_missing_mode_fails(self):
        """CLI without --mode should exit with non-zero code."""
        result = subprocess.run(
            [sys.executable, "src/monev_bot.py"],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode != 0


# ---------------------------------------------------------------------------
# Tests: Holiday checker & main integration
# ---------------------------------------------------------------------------

class TestHolidayChecker:
    """Test Indonesian national holidays, custom holidays, and normal workdays."""

    def test_holidays_json_valid(self):
        """config/holidays.json should be valid JSON with custom_holidays list."""
        holidays_path = Path(__file__).resolve().parent.parent / "config" / "holidays.json"
        with open(holidays_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        assert "custom_holidays" in data
        assert isinstance(data["custom_holidays"], list)
        assert "2026-12-24" in data["custom_holidays"]
        assert "2026-12-31" in data["custom_holidays"]

    @patch("src.holiday_checker.datetime")
    def test_national_holiday_returns_true(self, mock_dt):
        """Indonesian national holiday (2026-08-17) should return (True, reason)."""
        mock_dt.now.return_value = datetime(2026, 8, 17, 10, 0, tzinfo=WIB)

        is_holiday, reason = check_holiday()
        mock_dt.now.assert_called_once_with(WIB)
        assert is_holiday is True
        assert "2026-08-17" in reason
        assert "Kemerdekaan" in reason

    @patch("src.holiday_checker.datetime")
    def test_custom_holiday_from_json_returns_true(self, mock_dt):
        """Custom holiday in config/holidays.json (2026-12-24) should return (True, reason)."""
        mock_dt.now.return_value = datetime(2026, 12, 24, 16, 30, tzinfo=WIB)

        is_holiday, reason = check_holiday()
        mock_dt.now.assert_called_once_with(WIB)
        assert is_holiday is True
        assert "2026-12-24" in reason
        assert "Cuti Bersama" in reason

    @patch("src.holiday_checker.datetime")
    def test_normal_workday_returns_false(self, mock_dt):
        """Normal workday (2026-11-26) should return (False, '')."""
        mock_dt.now.return_value = datetime(2026, 11, 26, 16, 30, tzinfo=WIB)

        is_holiday, reason = check_holiday()
        mock_dt.now.assert_called_once_with(WIB)
        assert is_holiday is False
        assert reason == ""

    @patch("src.holiday_checker.datetime")
    def test_wib_timezone_explicitly_used(self, mock_dt):
        """check_holiday should evaluate date in Asia/Jakarta even near midnight UTC."""
        # 2026-08-16 17:30 UTC is already 2026-08-17 00:30 WIB
        utc_dt = datetime(2026, 8, 16, 17, 30, tzinfo=timezone.utc)
        mock_dt.now.side_effect = lambda tz=None: utc_dt.astimezone(tz)

        is_holiday, reason = check_holiday()
        mock_dt.now.assert_called_once_with(WIB)
        assert is_holiday is True
        assert "2026-08-17" in reason


class TestMainHolidayIntegration:
    """Test that monev_bot.main() stops cleanly with exit code 0 on holidays."""

    @patch("src.monev_bot.run_autofill")
    @patch("src.monev_bot.run_remind")
    @patch("src.monev_bot.check_holiday", return_value=(True, "Libur Nasional: Hari Kemerdekaan Republik Indonesia (2026-08-17)"))
    def test_main_exits_zero_on_holiday(self, mock_check, mock_remind, mock_autofill):
        """Bot should exit with code 0 and skip remind/autofill on holidays."""
        from src import monev_bot

        with patch.object(sys, "argv", ["monev_bot.py", "--mode", "autofill"]):
            with pytest.raises(SystemExit) as exc_info:
                monev_bot.main()

        assert exc_info.value.code == 0
        mock_check.assert_called_once()
        mock_remind.assert_not_called()
        mock_autofill.assert_not_called()

    @patch("src.monev_bot.run_remind")
    @patch("src.monev_bot.check_holiday", return_value=(False, ""))
    def test_main_proceeds_on_workday(self, mock_check, mock_remind):
        """Bot should proceed with execution on a normal workday."""
        from src import monev_bot

        with patch.object(sys, "argv", ["monev_bot.py", "--mode", "remind", "--dry-run"]):
            monev_bot.main()

        mock_check.assert_called_once()
        mock_remind.assert_called_once_with(dry_run=True)


# ---------------------------------------------------------------------------
# Tests: Portal URL, Geolocation, and 3-column form automation
# ---------------------------------------------------------------------------

class TestMonevBotPortalFlow:
    """Test direct riwayat URL, geolocation options, and Playwright form flow."""

    @patch("src.monev_bot.get_today_wib", return_value="2026-11-28")
    def test_riwayat_edit_url_uses_wib_date(self, mock_today):
        """Direct riwayat edit URL should embed today's WIB date."""
        url = get_riwayat_edit_url()
        assert url == "https://monev.maganghub.kemnaker.go.id/dashboard/riwayat?date=2026-11-28&view=edit"
        mock_today.assert_called_once()

    @patch.dict(os.environ, {"MAGANG_LAT": "-6.2088", "MAGANG_LON": "106.8456"})
    def test_geolocation_context_options_when_configured(self):
        """Geolocation permission and coordinates should be set from env vars."""
        opts = get_geolocation_context_options()
        assert opts == {
            "permissions": ["geolocation"],
            "geolocation": {"latitude": -6.2088, "longitude": 106.8456},
        }

    @patch.dict(os.environ, {"MAGANG_LAT": "", "MAGANG_LON": ""})
    def test_geolocation_context_options_when_missing(self):
        """Should return empty dict when MAGANG_LAT or MAGANG_LON is missing."""
        opts = get_geolocation_context_options()
        assert opts == {}

    @patch.dict(
        os.environ,
        {
            "MONEV_URL": "https://monev.maganghub.kemnaker.go.id/login",
            "MONEV_USERNAME": "user@example.com",
            "MONEV_PASSWORD": "secret",
            "MAGANG_LAT": "-6.2088",
            "MAGANG_LON": "106.8456",
        },
    )
    @patch("src.monev_bot.send_photo")
    @patch("src.monev_bot.get_today_wib", return_value="2026-11-28")
    @patch("src.monev_bot.gather_context")
    def test_autofill_fills_three_fields_and_checks_agreement(
        self, mock_gather, mock_today, mock_send_photo
    ):
        """Autofill should enable geolocation, visit edit URL, fill 3 fields, check agreement, and save."""
        from src.monev_bot import load_selectors, run_autofill

        mock_gather.return_value = {
            "uraian_aktivitas": "U" * 130,
            "pembelajaran": "P" * 130,
            "kendala": "K" * 130,
            "source": "Telegram Note",
        }

        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.count.return_value = 0
        mock_page.locator.return_value = mock_locator

        mock_context = MagicMock()
        mock_context.new_page.return_value = mock_page

        mock_browser = MagicMock()
        mock_browser.new_context.return_value = mock_context

        mock_pw = MagicMock()
        mock_pw.chromium.launch.return_value = mock_browser

        mock_sync_pw = MagicMock()
        mock_sync_pw.return_value.__enter__.return_value = mock_pw

        mock_pw_sync_api = MagicMock(sync_playwright=mock_sync_pw)
        mock_pw_pkg = MagicMock(sync_api=mock_pw_sync_api)

        with patch.dict(
            "sys.modules",
            {
                "playwright": mock_pw_pkg,
                "playwright.sync_api": mock_pw_sync_api,
            },
        ):
            run_autofill(dry_run=False)

        # Clean up proof.png if mock didn't create it, nothing left behind
        mock_browser.new_context.assert_called_once_with(
            permissions=["geolocation"],
            geolocation={"latitude": -6.2088, "longitude": 106.8456},
        )

        # Verify direct navigation to riwayat edit URL
        expected_edit_url = (
            "https://monev.maganghub.kemnaker.go.id/dashboard/riwayat?date=2026-11-28&view=edit"
        )
        mock_page.goto.assert_any_call(expected_edit_url, wait_until="networkidle")

        selectors = load_selectors()["attendance"]
        mock_page.fill.assert_any_call(selectors["uraian_aktivitas_textarea"], "U" * 130)
        mock_page.fill.assert_any_call(selectors["pembelajaran_textarea"], "P" * 130)
        mock_page.fill.assert_any_call(selectors["kendala_textarea"], "K" * 130)

        # Verify agreement_checkbox is checked BEFORE save_button is clicked
        action_calls = [
            call for call in mock_page.method_calls
            if call[0] in ("check", "click")
        ]
        check_idx = next(
            i for i, c in enumerate(action_calls)
            if c[0] == "check" and c[1][0] == selectors["agreement_checkbox"]
        )
        save_idx = next(
            i for i, c in enumerate(action_calls)
            if c[0] == "click" and c[1][0] == selectors["save_button"]
        )
        assert check_idx < save_idx
        mock_send_photo.assert_called_once()
