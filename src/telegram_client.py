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


def get_today_messages(today_date_str: str) -> list[dict]:
    """Fetch today's text messages from the configured chat, including commands.

    The function is intentionally stateless: it does not advance Telegram's
    update offset, so a scheduled preview and autofill run can observe the
    same messages.  Returned timestamps are ISO strings in WIB.
    """
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    token, chat_id = _get_config()
    if not token or not chat_id:
        logger.warning("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set, skipping getUpdates.")
        return []

    try:
        resp = requests.get(_api_url(token, "getUpdates"), timeout=30)
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as exc:
        logger.warning("Telegram getUpdates request failed (%s).", type(exc).__name__)
        return []

    wib = ZoneInfo("Asia/Jakarta")
    messages: list[dict] = []
    for update in data.get("result", []):
        message = update.get("message") or message_from_update(update)
        if not message or str(message.get("chat", {}).get("id", "")) != str(chat_id):
            continue
        text = str(message.get("text", "")).strip()
        if not text:
            continue
        timestamp = message.get("date", 0)
        try:
            message_dt = datetime.fromtimestamp(timestamp, tz=timezone.utc).astimezone(wib)
        except (TypeError, ValueError, OSError):
            continue
        if message_dt.strftime("%Y-%m-%d") == today_date_str:
            messages.append({
                "text": text,
                "timestamp": message_dt.isoformat(),
                "update_id": update.get("update_id"),
            })

    messages.sort(key=lambda item: item["timestamp"])
    logger.info("Found %d Telegram text message(s) for %s", len(messages), today_date_str)
    return messages


def message_from_update(update: dict) -> dict:
    """Return a message-like object for callback updates when available."""
    return update.get("edited_message") or update.get("channel_post") or {}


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
    notes = [
        item["text"] for item in get_today_messages(today_date_str)
        if not item["text"].startswith("/") or item["text"].lower().startswith("/catat")
    ]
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


def build_preview_keyboard(monev_url: str) -> dict:
    """Build controls for approving a generated draft or opening the portal."""
    return {
        "inline_keyboard": [
            [{"text": "✅ Konfirmasi Simpan & Kirim", "callback_data": "confirm_autofill"}],
            [{"text": "✏️ Balas untuk revisi", "callback_data": "request_revision"}],
            [{"text": "🌐 Buka Portal Monev", "url": monev_url}],
        ]
    }
