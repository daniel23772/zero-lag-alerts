"""Telegram delivery tests with a fake HTTP session (no network)."""

from __future__ import annotations

import pytest
import requests

from src import telegram
from src.telegram import TelegramError, get_telegram_updates, send_telegram_message


class FakeResponse:
    def __init__(self, status_code=200, body=None, text=""):
        self.status_code = status_code
        self._body = body if body is not None else {"ok": True, "result": {"message_id": 1}}
        self.text = text or str(self._body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        outcome = self.responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(telegram.time, "sleep", lambda seconds: None)


def test_successful_send_posts_expected_payload():
    session = FakeSession([FakeResponse()])
    ok = send_telegram_message("hello", "TOKEN", "12345", session=session)
    assert ok is True
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["url"] == "https://api.telegram.org/botTOKEN/sendMessage"
    assert call["json"]["chat_id"] == "12345"
    assert call["json"]["text"] == "hello"
    assert call["json"]["disable_web_page_preview"] is True


def test_retries_after_network_error_and_server_error():
    session = FakeSession(
        [
            requests.ConnectionError("offline"),
            FakeResponse(502, {"ok": False}, "bad gateway"),
            FakeResponse(200, {"ok": True}),
        ]
    )
    assert send_telegram_message("hello", "TOKEN", "12345", session=session) is True
    assert len(session.calls) == 3


def test_raises_after_all_retries_fail():
    session = FakeSession(
        [
            requests.ConnectionError("offline"),
            FakeResponse(500, {"ok": False}, "server error"),
            FakeResponse(500, {"ok": False}, "server error"),
        ]
    )
    with pytest.raises(TelegramError) as excinfo:
        send_telegram_message("hello", "TOKEN", "12345", session=session)
    assert "TOKEN" not in str(excinfo.value)


def test_client_error_is_not_retried():
    session = FakeSession([FakeResponse(400, {"ok": False, "description": "chat not found"}, "chat not found")])
    with pytest.raises(TelegramError) as excinfo:
        send_telegram_message("hello", "TOKEN", "12345", session=session)
    assert "HTTP 400" in str(excinfo.value)
    assert "TOKEN" not in str(excinfo.value)
    assert len(session.calls) == 1


def test_missing_credentials_are_rejected_before_any_request():
    session = FakeSession([])
    with pytest.raises(TelegramError):
        send_telegram_message("hello", "", "12345", session=session)
    with pytest.raises(TelegramError):
        send_telegram_message("hello", "TOKEN", "", session=session)
    with pytest.raises(TelegramError):
        send_telegram_message("   ", "TOKEN", "12345", session=session)
    assert session.calls == []


def test_get_updates_sends_offset_and_returns_the_list():
    session = FakeSession([FakeResponse(200, {"ok": True, "result": [{"update_id": 5}]})])
    updates = get_telegram_updates("TOKEN", offset=5, session=session)
    assert updates == [{"update_id": 5}]
    call = session.calls[0]
    assert call["url"] == "https://api.telegram.org/botTOKEN/getUpdates"
    assert call["json"]["offset"] == 5
    assert call["json"]["timeout"] == 0
    assert call["json"]["allowed_updates"] == ["message"]


def test_get_updates_omits_offset_when_not_known():
    session = FakeSession([FakeResponse(200, {"ok": True, "result": []})])
    assert get_telegram_updates("TOKEN", session=session) == []
    assert "offset" not in session.calls[0]["json"]


def test_get_updates_retries_then_raises_without_token_in_message():
    session = FakeSession(
        [
            requests.ConnectionError("offline"),
            FakeResponse(502, {"ok": False}, "bad gateway"),
        ]
    )
    with pytest.raises(TelegramError) as excinfo:
        get_telegram_updates("TOKEN", session=session)
    assert "TOKEN" not in str(excinfo.value)
    assert len(session.calls) == 2


def test_get_updates_rejects_invalid_result_and_missing_token():
    session = FakeSession([FakeResponse(200, {"ok": True, "result": "nope"})])
    with pytest.raises(TelegramError):
        get_telegram_updates("TOKEN", session=session)
    empty = FakeSession([])
    with pytest.raises(TelegramError):
        get_telegram_updates("  ", session=empty)
    assert empty.calls == []


def test_get_updates_client_error_is_not_retried():
    session = FakeSession([FakeResponse(401, {"ok": False, "description": "Unauthorized"}, "Unauthorized")])
    with pytest.raises(TelegramError) as excinfo:
        get_telegram_updates("TOKEN", session=session)
    assert "HTTP 401" in str(excinfo.value)
    assert "TOKEN" not in str(excinfo.value)
    assert len(session.calls) == 1
