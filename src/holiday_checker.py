"""Holiday checker for Indonesian national holidays, weekends, and custom holidays."""

import json
import logging
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import holidays

logger = logging.getLogger(__name__)

WIB = ZoneInfo("Asia/Jakarta")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
HOLIDAYS_PATH = PROJECT_ROOT / "config" / "holidays.json"


def load_custom_holidays(holidays_path: Path = HOLIDAYS_PATH) -> list[str]:
    """Load custom holiday ISO date strings (YYYY-MM-DD) from JSON config.

    Args:
        holidays_path: Path to the JSON file containing 'custom_holidays'.

    Returns:
        List of ISO date strings (YYYY-MM-DD).
    """
    if not holidays_path.exists():
        logger.warning("Custom holidays config not found at %s", holidays_path)
        return []

    try:
        with open(holidays_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        custom = data.get("custom_holidays", [])
        return [str(d).strip() for d in custom if d]
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to load custom holidays from %s: %s", holidays_path, exc)
        return []


def check_holiday() -> tuple[bool, str]:
    """Check whether today (in Asia/Jakarta / WIB) is a weekend or holiday.

    Checks today's date in WIB against weekends (Saturday/Sunday),
    Indonesian national holidays (`holidays.country_holidays("ID")`),
    and `custom_holidays` in `config/holidays.json`.

    Returns:
        Tuple of (is_holiday, reason). Returns `(True, keterangan_libur)`
        if today is a weekend/holiday, or `(False, "")` on a normal working day.
    """
    today_wib = datetime.now(WIB).date()
    today_iso = today_wib.isoformat()

    # 0. Check weekend (Saturday = 5, Sunday = 6)
    if today_wib.weekday() >= 5:
        day_name = "Sabtu" if today_wib.weekday() == 5 else "Minggu"
        return True, f"Akhir Pekan: {day_name} ({today_iso})"

    # 1. Check Indonesian national holidays
    id_holidays = holidays.country_holidays("ID", years=today_wib.year)
    if today_wib in id_holidays:
        reason = id_holidays.get(today_wib) or "Hari Libur Nasional"
        return True, f"Libur Nasional: {reason} ({today_iso})"

    # 2. Check custom holidays / cuti bersama from config/holidays.json
    custom_holidays = load_custom_holidays()
    if today_iso in custom_holidays:
        return True, f"Cuti Bersama / Libur Khusus ({today_iso})"

    return False, ""