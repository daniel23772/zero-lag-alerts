"""Telegram Bot API delivery."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import requests


class TelegramError(Exception):
    """Raised when Telegram does not accept a message."""


def send_telegram_message(
    text: str,
    bot_token: str,
    chat_id: str,
    timeout: float = 20.0,
    retries: int = 3,
    session: Optional[Any] = None,
) -> bool:
    """Send one text message. Returns True when Telegram accepts it.

    The token is never included in logs or error messages.
    """
    token = (bot_token or "").strip()
    chat = (chat_id or "").strip()
    if not token or not chat:
        raise TelegramError("Telegram bot token and chat ID are required")
    if not text or not text.strip():
        raise TelegramError("Telegram message text is empty")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": chat, "text": text, "disable_web_page_preview": True}
    sender = session or requests
    last_error = "unknown error"
    for attempt in range(1, retries + 1):
        try:
            response = sender.post(url, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            last_error = f"network error: {type(exc).__name__}"
        else:
            if response.status_code == 200:
                try:
                    body = response.json()
                except ValueError:
                    body = {}
                if body.get("ok") is True:
                    return True
                last_error = f"Telegram answered not ok: {str(body)[:200]}"
            elif 400 <= response.status_code < 500:
                raise TelegramError(
                    f"Telegram rejected the message (HTTP {response.status_code}): {response.text[:200]}"
                )
            else:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
        if attempt < retries:
            time.sleep(1.5 * attempt)
    raise TelegramError(f"could not send Telegram message after {retries} attempts: {last_error}")


def get_telegram_updates(
    bot_token: str,
    offset: Optional[int] = None,
    timeout: float = 20.0,
    retries: int = 2,
    session: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Read new Telegram messages sent to the bot (getUpdates, no long polling).

    Returns the list of update objects. The token is never included in logs or
    error messages.
    """
    token = (bot_token or "").strip()
    if not token:
        raise TelegramError("Telegram bot token is required")
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    payload: Dict[str, Any] = {"timeout": 0, "allowed_updates": ["message"]}
    if offset is not None:
        payload["offset"] = int(offset)
    sender = session or requests
    last_error = "unknown error"
    for attempt in range(1, retries + 1):
        try:
            response = sender.post(url, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            last_error = f"network error: {type(exc).__name__}"
        else:
            if response.status_code == 200:
                try:
                    body = response.json()
                except ValueError:
                    body = {}
                if body.get("ok") is True:
                    result = body.get("result")
                    if not isinstance(result, list):
                        raise TelegramError("Telegram getUpdates returned an invalid result")
                    return result
                last_error = f"Telegram answered not ok: {str(body)[:200]}"
            elif 400 <= response.status_code < 500:
                raise TelegramError(
                    f"Telegram rejected getUpdates (HTTP {response.status_code}): {response.text[:200]}"
                )
            else:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
        if attempt < retries:
            time.sleep(1.5 * attempt)
    raise TelegramError(f"could not read Telegram updates after {retries} attempts: {last_error}")
