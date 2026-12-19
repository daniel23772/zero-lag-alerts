"""Telegram command tests with a fake Telegram HTTP session (no network)."""

from __future__ import annotations

import copy
import json

import pytest

from src import commands, config as config_module
from src.telegram import TelegramError

CHAT_ID = "12345"
TOKEN = "TOKEN"


class FakeResponse:
    def __init__(self, status_code=200, body=None, text=""):
        self.status_code = status_code
        self._body = body if body is not None else {"ok": True, "result": []}
        self.text = text or str(self._body)

    def json(self):
        return self._body


class FakeTelegram:
    """Fake Telegram Bot API: one getUpdates call returns the queued updates."""

    def __init__(self, updates=None, fail_send=False):
        self.updates = list(updates or [])
        self.sent = []
        self.offsets = []
        self.fail_send = fail_send

    def post(self, url, json=None, timeout=None):
        if url.endswith("/getUpdates"):
            self.offsets.append(json.get("offset"))
            result = self.updates
            self.updates = []
            return FakeResponse(200, {"ok": True, "result": result})
        if url.endswith("/sendMessage"):
            if self.fail_send:
                return FakeResponse(400, {"ok": False, "description": "bad request"}, "bad request")
            self.sent.append(json["text"])
            return FakeResponse(200, {"ok": True, "result": {"message_id": 1}})
        raise AssertionError(f"unexpected URL {url}")


def update(update_id, chat_id, text):
    return {"update_id": update_id, "message": {"chat": {"id": chat_id}, "text": text}}


def make_cfg():
    return config_module.default_config()


def make_state(offset=None):
    state = {"version": 1, "instruments": {}}
    if offset is not None:
        state["telegram_update_offset"] = offset
    return state


def run(cfg, state, session, config_path, chat_id=CHAT_ID):
    return commands.process_telegram_commands(cfg, state, config_path, TOKEN, chat_id, session=session)


# --- pure command handling -------------------------------------------------


def test_help_lists_all_commands_settings_defaults_and_current_values():
    cfg, replies, changed = commands.handle_command("/help", make_cfg())
    assert changed is False
    text = replies[0]
    for word in (
        "/help",
        "/config",
        "/set",
        "/enable",
        "/disable",
        "/reset",
        "gold, bitcoin, or both",
        "direction",
        "entry",
        "exit",
        "length",
        "band",
        "Allowed:",
        "Default: 1D (Daily) for gold and bitcoin",
        "Default: 4H for gold and bitcoin",
        "Default: gold = entry, bitcoin = direction",
        "Default: 70 for gold and bitcoin",
        "Default: 1.2 for gold and bitcoin",
        "Now: gold = 1D (Daily), bitcoin = 1D (Daily)",
        "Now: gold = 4H, bitcoin = 4H",
        "Now: gold = entry, bitcoin = direction",
        "Now: gold = 70, bitcoin = 70",
        "Now: gold = 1.2, bitcoin = 1.2",
        "Now: gold = ON, bitcoin = ON",
        "FIXED SETTINGS",
        "confirmation = candle_close",
        "major_signals_only = true",
        "continuations = false",
        "duplicate_protection = true",
        "monitor_interval = 300",
        "does not open or close a trade",
    ):
        assert word in text, word
    assert len(text) <= 4096


def test_help_accepts_start_and_bot_username():
    cfg = make_cfg()
    _, start, changed = commands.handle_command("/start", cfg)
    _, named, _ = commands.handle_command("/HELP@MyAlertsBot", cfg)
    assert changed is False
    assert "HELP - ZERO LAG ALERTS BOT" in start[0]
    assert start[0] == named[0]


def test_config_shows_current_values_and_marks_changes_from_default():
    cfg = make_cfg()
    cfg["instruments"]["gold"]["entry_timeframe"] = "1H"
    cfg["instruments"]["bitcoin"]["enabled"] = False
    cfg["instruments"]["gold"]["length"] = 50
    _, replies, changed = commands.handle_command("/config", cfg)
    text = replies[0]
    assert changed is False
    assert "GOLD: ON" in text
    assert "BITCOIN: OFF" in text
    assert "entry time frame: 1H (default: 4H)" in text
    assert "entry time frame: 4H (default)" in text
    assert "length: 50 (default: 70)" in text
    assert "alert name: XAUUSD" in text
    assert "symbol: AUTO_DISCOVER" in text
    assert "confirmation = candle_close" in text
    assert "monitor_interval = 300" in text


def test_set_entry_timeframe_accepts_lowercase_and_returns_saved_config():
    cfg, replies, changed = commands.handle_command("/set gold entry 1h", make_cfg())
    assert changed is True
    assert cfg["instruments"]["gold"]["entry_timeframe"] == "1H"
    assert cfg["instruments"]["bitcoin"]["entry_timeframe"] == "4H"
    text = replies[0]
    assert text.startswith("Saved.")
    assert "Gold: entry time frame 4H -> 1H" in text
    assert "next run" in text


def test_set_direction_and_exit_values():
    cfg, _, changed = commands.handle_command("/set bitcoin direction 2h", make_cfg())
    assert changed is True
    assert cfg["instruments"]["bitcoin"]["direction_timeframe"] == "2H"

    cfg, _, _ = commands.handle_command("/set gold exit direction", make_cfg())
    assert cfg["instruments"]["gold"]["exit_mode"] == "direction_timeframe"
    cfg, _, _ = commands.handle_command("/set gold exit entry_timeframe", make_cfg())
    assert cfg["instruments"]["gold"]["exit_mode"] == "entry_timeframe"
    cfg, _, _ = commands.handle_command("/set bitcoin exit direction_timeframe", make_cfg())
    assert cfg["instruments"]["bitcoin"]["exit_mode"] == "direction_timeframe"


def test_set_exit_rejects_other_words():
    cfg = make_cfg()
    new_cfg, replies, changed = commands.handle_command("/set gold exit 4H", cfg)
    assert changed is False
    assert new_cfg == cfg
    assert "Exit must be: entry or direction." in replies[0]


def test_set_both_changes_gold_and_bitcoin_only():
    cfg, replies, changed = commands.handle_command("/set both length 50", make_cfg())
    assert changed is True
    assert cfg["instruments"]["gold"]["length"] == 50
    assert cfg["instruments"]["bitcoin"]["length"] == 50
    assert cfg["global"]["length"] == 70
    text = replies[0]
    assert "Gold: length 70 -> 50" in text
    assert "Bitcoin: length 70 -> 50" in text

    cfg, _, _ = commands.handle_command("/set all band 1.5", make_cfg())
    assert cfg["instruments"]["gold"]["band_multiplier"] == 1.5
    assert cfg["instruments"]["bitcoin"]["band_multiplier"] == 1.5


def test_set_band_accepts_numbers_and_rejects_bad_values():
    cfg, _, changed = commands.handle_command("/set gold band 2", make_cfg())
    assert changed is True
    assert cfg["instruments"]["gold"]["band_multiplier"] == 2.0
    for bad in ("0", "-1", "abc", "nan", "inf"):
        new_cfg, replies, changed = commands.handle_command(f"/set gold band {bad}", make_cfg())
        assert changed is False, bad
        assert new_cfg == make_cfg()
        assert "Band must be a number greater than 0." in replies[0]


def test_set_length_bounds_and_whole_numbers_only():
    for bad in ("0", "501", "abc", "50.5", "-3"):
        new_cfg, replies, changed = commands.handle_command(f"/set gold length {bad}", make_cfg())
        assert changed is False, bad
        assert new_cfg == make_cfg()
        assert "Length must be a whole number from 1 to 500." in replies[0]
    for good in ("1", "500"):
        cfg, _, changed = commands.handle_command(f"/set gold length {good}", make_cfg())
        assert changed is True
        assert cfg["instruments"]["gold"]["length"] == int(good)


def test_set_rejects_unknown_market_setting_timeframe_and_bad_usage():
    cfg = make_cfg()
    new_cfg, replies, changed = commands.handle_command("/set silver length 50", cfg)
    assert changed is False and new_cfg == cfg
    assert "Market must be: gold, bitcoin, or both." in replies[0]

    new_cfg, replies, changed = commands.handle_command("/set gold colour red", cfg)
    assert changed is False and new_cfg == cfg
    assert "Unknown setting 'colour'" in replies[0]

    new_cfg, replies, changed = commands.handle_command("/set gold entry 7H", cfg)
    assert changed is False and new_cfg == cfg
    assert "Entry must be one of:" in replies[0]

    new_cfg, replies, changed = commands.handle_command("/set gold entry", cfg)
    assert changed is False and new_cfg == cfg
    assert "Use: /set <market> <setting> <value>" in replies[0]


def test_enable_and_disable_markets():
    cfg, replies, changed = commands.handle_command("/disable bitcoin", make_cfg())
    assert changed is True
    assert cfg["instruments"]["bitcoin"]["enabled"] is False
    assert cfg["instruments"]["gold"]["enabled"] is True
    assert "Bitcoin is now OFF." in replies[0]

    cfg, _, _ = commands.handle_command("/enable bitcoin", cfg)
    assert cfg["instruments"]["bitcoin"]["enabled"] is True

    cfg, replies, _ = commands.handle_command("/disable both", make_cfg())
    assert cfg["instruments"]["gold"]["enabled"] is False
    assert cfg["instruments"]["bitcoin"]["enabled"] is False
    assert "Gold is now OFF." in replies[0] and "Bitcoin is now OFF." in replies[0]

    new_cfg, replies, changed = commands.handle_command("/enable silver", make_cfg())
    assert changed is False
    assert "Market must be: gold, bitcoin, or both." in replies[0]
    new_cfg, replies, changed = commands.handle_command("/disable", make_cfg())
    assert changed is False
    assert "Use: /disable <market>" in replies[0]


def test_reset_restores_all_default_settings():
    cfg = make_cfg()
    cfg["instruments"]["gold"]["entry_timeframe"] = "1H"
    cfg["instruments"]["gold"]["exit_mode"] = "direction_timeframe"
    cfg["instruments"]["gold"]["length"] = 30
    cfg["instruments"]["bitcoin"]["band_multiplier"] = 2.5
    cfg["instruments"]["bitcoin"]["enabled"] = False
    cfg["instruments"]["gold"]["symbol"] = "frxXAUUSD"
    cfg["global"]["length"] = 99
    new_cfg, replies, changed = commands.handle_command("/reset", cfg)
    assert changed is True
    assert new_cfg == config_module.default_config()
    assert replies[0].startswith("Done.")
    assert "not changed" in replies[0]

    new_cfg, replies, changed = commands.handle_command("/reset gold", make_cfg())
    assert changed is False
    assert new_cfg == make_cfg()
    assert "/reset takes no words" in replies[0]


def test_unknown_command_plain_text_and_empty_text_get_simple_replies():
    cfg = make_cfg()
    _, replies, changed = commands.handle_command("/frobnicate", cfg)
    assert changed is False
    assert replies[0] == "Unknown command: /frobnicate. Send /help for the list of commands."
    _, replies, _ = commands.handle_command("hello bot", cfg)
    assert replies[0] == "I only read commands. Send /help for the list of commands."


# --- Telegram polling and saving -------------------------------------------


def test_poll_applies_command_saves_config_and_replies(tmp_path):
    cfg = make_cfg()
    state = make_state()
    config_path = tmp_path / "config.json"
    session = FakeTelegram([update(10, 12345, "/set gold entry 1H")])

    new_cfg, handled = run(cfg, state, session, config_path)

    assert handled == 1
    assert new_cfg["instruments"]["gold"]["entry_timeframe"] == "1H"
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["instruments"]["gold"]["entry_timeframe"] == "1H"
    assert saved["instruments"]["bitcoin"]["entry_timeframe"] == "4H"
    assert config_module.validate_config(saved) == new_cfg
    assert len(session.sent) == 1
    assert "Gold: entry time frame 4H -> 1H" in session.sent[0]
    assert session.offsets == [None]
    assert state["telegram_update_offset"] == 11


def test_poll_help_does_not_write_config(tmp_path):
    cfg = make_cfg()
    state = make_state(5)
    config_path = tmp_path / "config.json"
    session = FakeTelegram([update(5, 12345, "/help")])

    new_cfg, handled = run(cfg, state, session, config_path)

    assert handled == 1
    assert new_cfg == cfg
    assert not config_path.exists()
    assert len(session.sent) == 1
    assert "HELP - ZERO LAG ALERTS BOT" in session.sent[0]
    assert state["telegram_update_offset"] == 6
    assert session.offsets == [5]


def test_poll_reset_and_toggle_save_config(tmp_path):
    cfg = make_cfg()
    cfg["instruments"]["gold"]["length"] = 20
    cfg["instruments"]["bitcoin"]["enabled"] = False
    state = make_state()
    config_path = tmp_path / "config.json"
    session = FakeTelegram(
        [
            update(1, 12345, "/disable gold"),
            update(2, 12345, "/reset"),
        ]
    )

    new_cfg, handled = run(cfg, state, session, config_path)

    assert handled == 2
    assert new_cfg == config_module.default_config()
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert config_module.validate_config(saved) == config_module.default_config()
    assert len(session.sent) == 2
    assert session.sent[0].startswith("Saved.")
    assert session.sent[1].startswith("Done.")
    assert state["telegram_update_offset"] == 3


def test_other_chats_get_no_reply_and_cannot_change_settings(tmp_path):
    cfg = make_cfg()
    state = make_state(20)
    config_path = tmp_path / "config.json"
    session = FakeTelegram(
        [
            update(20, 99999, "/reset"),
            update(21, 99999, "/disable gold"),
            update(22, 12345, "/set gold length 45"),
        ]
    )

    new_cfg, handled = run(cfg, state, session, config_path)

    assert handled == 3
    assert new_cfg["instruments"]["gold"]["length"] == 45
    assert new_cfg["instruments"]["gold"]["enabled"] is True
    assert len(session.sent) == 1
    assert "Gold: length 70 -> 45" in session.sent[0]
    assert state["telegram_update_offset"] == 23


def test_invalid_command_from_allowed_chat_replies_and_leaves_config(tmp_path):
    cfg = make_cfg()
    state = make_state()
    config_path = tmp_path / "config.json"
    session = FakeTelegram([update(7, 12345, "/set gold entry 7H")])

    new_cfg, handled = run(cfg, state, session, config_path)

    assert handled == 1
    assert new_cfg == cfg
    assert not config_path.exists()
    assert len(session.sent) == 1
    assert "Not saved." in session.sent[0]
    assert state["telegram_update_offset"] == 8


def test_no_updates_keeps_config_state_and_sends_nothing(tmp_path):
    cfg = make_cfg()
    state = make_state(3)
    session = FakeTelegram([])

    new_cfg, handled = run(cfg, state, session, tmp_path / "config.json")

    assert handled == 0
    assert new_cfg == cfg
    assert session.sent == []
    assert state["telegram_update_offset"] == 3
    assert session.offsets == [3]


def test_offset_is_reused_on_next_poll(tmp_path):
    cfg = make_cfg()
    state = make_state()
    config_path = tmp_path / "config.json"
    session = FakeTelegram([update(40, 12345, "/config")])

    _, first = run(cfg, state, session, config_path)
    _, second = run(cfg, state, session, config_path)

    assert first == 1
    assert second == 0
    assert session.offsets == [None, 41]
    assert state["telegram_update_offset"] == 41


def test_save_failure_replies_not_saved_and_keeps_old_config(tmp_path, monkeypatch):
    cfg = make_cfg()
    state = make_state()
    session = FakeTelegram([update(1, 12345, "/set gold length 40")])

    def broken_save(path, new_cfg):
        raise config_module.ConfigError("cannot write config file")

    monkeypatch.setattr(config_module, "save_config", broken_save)

    new_cfg, handled = run(cfg, state, session, tmp_path / "config.json")

    assert handled == 1
    assert new_cfg == cfg
    assert new_cfg["instruments"]["gold"]["length"] == 70
    assert session.sent == ["Not saved. The config file could not be written. Try again in a few minutes."]


def test_send_failure_does_not_raise_or_block_state_update(tmp_path, monkeypatch):
    cfg = make_cfg()
    state = make_state()
    session = FakeTelegram([update(9, 12345, "/help")], fail_send=True)

    def no_sleep(seconds):
        return None

    monkeypatch.setattr("src.telegram.time.sleep", no_sleep)
    new_cfg, handled = run(cfg, state, session, tmp_path / "config.json")

    assert handled == 1
    assert new_cfg == cfg
    assert state["telegram_update_offset"] == 10
    assert session.sent == []


def test_non_dict_update_is_counted_and_skipped(tmp_path):
    cfg = make_cfg()
    state = make_state()
    session = FakeTelegram(["not a dict", {"update_id": 4, "channel_post": {}}])

    new_cfg, handled = run(cfg, state, session, tmp_path / "config.json")

    assert handled == 1
    assert new_cfg == cfg
    assert session.sent == []
    assert state["telegram_update_offset"] == 5


def test_poll_network_error_is_raised_as_telegram_error(tmp_path, monkeypatch):
    cfg = make_cfg()
    state = make_state()
    session = FakeTelegram([])

    def failing_get(*args, **kwargs):
        raise TelegramError("offline")

    monkeypatch.setattr(commands, "get_telegram_updates", failing_get)
    with pytest.raises(TelegramError):
        run(cfg, state, session, tmp_path / "config.json")
