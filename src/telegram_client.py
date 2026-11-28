"""Telegram Bot API client for sending messages, photos, and reading updates."""

import os
import json
import logging

import requests

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}"


def _get_config():
    """Return (bot_token, chat_id) from environment variables."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    return token, chat_id


def _api_url(token: str, method: str) -> str:
    return f"{TELEGRAM_API_BASE.format(token=token)}/{method}"


def send_message(text: str, reply_markup: dict | None = None) -> dict:
    """Send a text message to the configured Telegram chat.

    Args:
        text: Message body (supports Markdown).
        reply_markup: Optional InlineKeyboardMarkup dict.

    Returns:
        Telegram API response as dict.
    """
    token, chat_id = _get_config()
    if not token or not chat_id:
        logger.warning("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set, skipping send.")
        return {}

    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
    }
    if reply_markup:
        payload["reply_markup"] = json.dumps(reply_markup)

    resp = requests.post(_api_url(token, "sendMessage"), data=payload, timeout=30)
    resp.raise_for_status()
    return resp.json()


def send_photo(photo_path: str, caption: str = "") -> dict:
    """Send a photo to the configured Telegram chat.

    Args:
        photo_path: Path to the image file on disk.
        caption: Optional caption text.

    Returns:
        Telegram API response as dict.
    """
    token, chat_id = _get_config()
    if not token or not chat_id:
        logger.warning("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set, skipping send.")
        return {}

    payload = {"chat_id": chat_id}
    if caption:
        payload["caption"] = caption
        payload["parse_mode"] = "Markdown"

    with open(photo_path, "rb") as f:
        resp = requests.post(
            _api_url(token, "sendPhoto"),
            data=payload,
            files={"photo": f},
            timeout=60,
        )
    resp.raise_for_status()
    return resp.json()


def get_today_notes(today_date_str: str) -> list[str]:
    """Fetch today's user notes from Telegram via getUpdates (stateless).

    Calls getUpdates WITHOUT an offset so recent messages remain available.
    Filters for text messages from TELEGRAM_CHAT_ID whose timestamp falls on
    ``today_date_str`` (YYYY-MM-DD in Asia/Jakarta) and that are not bot
    commands (don't start with '/').

    Args:
        today_date_str: Today's date as 'YYYY-MM-DD' in Asia/Jakarta timezone.

    Returns:
        List of message text strings from today.
    """
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    token, chat_id = _get_config()
    if not token or not chat_id:
        logger.warning("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set, skipping getUpdates.")
        return []

    wib = ZoneInfo("Asia/Jakarta")

    try:
        resp = requests.get(_api_url(token, "getUpdates"), timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        logger.warning("Telegram getUpdates request failed (%s).", type(exc).__name__)
        return []

    notes: list[str] = []
    for update in data.get("result", []):
        message = update.get("message")
        if not message:
            continue

        # Only messages from our chat
        msg_chat_id = str(message.get("chat", {}).get("id", ""))
        if msg_chat_id != str(chat_id):
            continue

        # Only text messages
        text = message.get("text", "")
        if not text:
            continue

        # Skip bot commands
        if text.startswith("/"):
            continue

        # Check date in WIB
        msg_timestamp = message.get("date", 0)
        msg_dt = datetime.fromtimestamp(msg_timestamp, tz=timezone.utc).astimezone(wib)
        if msg_dt.strftime("%Y-%m-%d") == today_date_str:
            notes.append(text)

    logger.info("Found %d Telegram note(s) for %s", len(notes), today_date_str)
    return notes


def build_reminder_keyboard(monev_url: str) -> dict:
    """Build InlineKeyboardMarkup with autofill trigger and portal link buttons.

    Args:
        monev_url: URL of the Monev portal for the link button.

    Returns:
        InlineKeyboardMarkup dict ready for Telegram API.
    """
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Isi Otomatis Sekarang", "callback_data": "trigger_autofill"},
            ],
            [
                {"text": "🌐 Buka Portal Monev", "url": monev_url},
            ],
        ]
    }
