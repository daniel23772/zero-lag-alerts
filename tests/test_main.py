"""Runner (main) tests with a fake Deriv client and fake Telegram sender."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src import alerts, main as main_module
from src.telegram import TelegramError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SELL = alerts.Signal("gold", "XAUUSD", "4H", 1797638400, 1797652800, "SELL", "BEARISH")


class FakeClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def server_time(self):
        return 1797670000


def write_config(tmp_path):
    raw = json.loads((PROJECT_ROOT / "config" / "config.json").read_text(encoding="utf-8"))
    raw["instruments"]["bitcoin"]["enabled"] = False
    path = tmp_path / "config.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


def write_state(tmp_path):
    path = tmp_path / "trading_state.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "instruments": {
                    "gold": {
                        "position": "FLAT",
                        "trends": {"1D": -1, "4H": 0},
                        "last_processed_epoch": {"1D": 1, "4H": 2},
                        "processed_signals": [],
                        "pending_alerts": [],
                        "last_signal": None,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path


async def fake_collect_with_sell(client, cfg, state_doc, now_epoch, now_iso, notes):
    state_doc["instruments"]["gold"].update(
        {"position": "SHORT", "trends": {"1D": -1, "4H": -1}, "last_processed_epoch": {"1D": 1, "4H": SELL.candle_epoch}}
    )
    return [SELL], []


async def fake_collect_nothing(client, cfg, state_doc, now_epoch, now_iso, notes):
    return [], []


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(main_module, "DerivClient", FakeClient)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    monkeypatch.setattr(
        main_module.commands,
        "process_telegram_commands",
        lambda cfg, state_doc, config_path, token, chat_id: (cfg, 0),
    )


def test_run_sends_alert_and_saves_state(tmp_path, monkeypatch, env):
    config_path = write_config(tmp_path)
    state_path = write_state(tmp_path)
    sent = []
    monkeypatch.setattr(main_module, "collect_instruments", fake_collect_with_sell)
    monkeypatch.setattr(
        main_module,
        "send_telegram_message",
        lambda text, token, chat_id: sent.append((text, token, chat_id)) or True,
    )

    rc = main_module.main(["--config", str(config_path), "--state", str(state_path)])

    assert rc == 0
    assert len(sent) == 1
    assert "SELL" in sent[0][0] and "XAUUSD | 4H" in sent[0][0]
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    gold = saved["instruments"]["gold"]
    assert gold["position"] == "SHORT"
    assert gold["pending_alerts"] == []
    assert gold["processed_signals"] == [SELL.signal_id]
    assert gold["last_signal"]["id"] == SELL.signal_id


def test_failed_send_stays_pending_and_is_retried_without_duplicate(tmp_path, monkeypatch, env):
    config_path = write_config(tmp_path)
    state_path = write_state(tmp_path)
    attempts = {"count": 0, "texts": []}

    def flaky_send(text, token, chat_id):
        attempts["count"] += 1
        attempts["texts"].append(text)
        if attempts["count"] == 1:
            raise TelegramError("temporary outage")
        return True

    monkeypatch.setattr(main_module, "send_telegram_message", flaky_send)
    monkeypatch.setattr(main_module, "collect_instruments", fake_collect_with_sell)

    first = main_module.main(["--config", str(config_path), "--state", str(state_path)])
    assert first == 1
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    gold = saved["instruments"]["gold"]
    assert gold["position"] == "SHORT"
    assert [entry["id"] for entry in gold["pending_alerts"]] == [SELL.signal_id]
    assert gold["processed_signals"] == []

    # Next run: no new signals, but the pending alert is retried and delivered.
    monkeypatch.setattr(main_module, "collect_instruments", fake_collect_nothing)
    second = main_module.main(["--config", str(config_path), "--state", str(state_path)])
    assert second == 0
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    gold = saved["instruments"]["gold"]
    assert gold["pending_alerts"] == []
    assert gold["processed_signals"] == [SELL.signal_id]
    assert attempts["count"] == 2
    assert "SELL" in attempts["texts"][1]


def test_dry_run_prints_alerts_but_does_not_send_or_save(tmp_path, monkeypatch, env, capsys):
    config_path = write_config(tmp_path)
    state_path = write_state(tmp_path)
    before = state_path.read_text(encoding="utf-8")
    called = {"send": 0}
    monkeypatch.setattr(main_module, "collect_instruments", fake_collect_with_sell)
    monkeypatch.setattr(
        main_module, "send_telegram_message", lambda *a, **k: called.__setitem__("send", called["send"] + 1)
    )

    rc = main_module.main(["--config", str(config_path), "--state", str(state_path), "--dry-run"])

    assert rc == 0
    assert called["send"] == 0
    assert state_path.read_text(encoding="utf-8") == before
    output = capsys.readouterr().out
    assert "DRY RUN" in output and "SELL" in output


def test_telegram_command_config_change_is_used_in_same_run(tmp_path, monkeypatch, env):
    config_path = write_config(tmp_path)
    state_path = write_state(tmp_path)
    seen = {}

    def fake_process(cfg, state_doc, config_path_arg, token, chat_id):
        cfg["instruments"]["gold"]["entry_timeframe"] = "1H"
        state_doc["telegram_update_offset"] = 7
        return cfg, 1

    async def capture_collect(client, cfg, state_doc, now_epoch, now_iso, notes):
        seen["entry"] = cfg["instruments"]["gold"]["entry_timeframe"]
        return [], []

    monkeypatch.setattr(main_module.commands, "process_telegram_commands", fake_process)
    monkeypatch.setattr(main_module, "collect_instruments", capture_collect)

    rc = main_module.main(["--config", str(config_path), "--state", str(state_path)])

    assert rc == 0
    assert seen["entry"] == "1H"
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["telegram_update_offset"] == 7


def test_telegram_command_error_does_not_stop_alerts(tmp_path, monkeypatch, env):
    config_path = write_config(tmp_path)
    state_path = write_state(tmp_path)
    sent = []

    def failing_process(*args, **kwargs):
        raise TelegramError("offline")

    monkeypatch.setattr(main_module.commands, "process_telegram_commands", failing_process)
    monkeypatch.setattr(main_module, "collect_instruments", fake_collect_with_sell)
    monkeypatch.setattr(
        main_module,
        "send_telegram_message",
        lambda text, token, chat_id: sent.append(text) or True,
    )

    rc = main_module.main(["--config", str(config_path), "--state", str(state_path)])

    assert rc == 0
    assert len(sent) == 1 and "SELL" in sent[0]


def test_dry_run_does_not_read_telegram_commands(tmp_path, monkeypatch, env):
    config_path = write_config(tmp_path)
    state_path = write_state(tmp_path)
    calls = {"count": 0}

    def counting_process(cfg, state_doc, config_path_arg, token, chat_id):
        calls["count"] += 1
        return cfg, 0

    monkeypatch.setattr(main_module.commands, "process_telegram_commands", counting_process)
    monkeypatch.setattr(main_module, "collect_instruments", fake_collect_nothing)

    rc = main_module.main(["--config", str(config_path), "--state", str(state_path), "--dry-run"])

    assert rc == 0
    assert calls["count"] == 0


def test_missing_telegram_secrets_fail_before_any_change(tmp_path, monkeypatch, env):
    config_path = write_config(tmp_path)
    state_path = write_state(tmp_path)
    before = state_path.read_text(encoding="utf-8")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.setattr(main_module, "collect_instruments", fake_collect_nothing)

    rc = main_module.main(["--config", str(config_path), "--state", str(state_path)])

    assert rc == 1
    assert state_path.read_text(encoding="utf-8") == before
