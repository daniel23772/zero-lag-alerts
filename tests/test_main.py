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


# ---------------------------------------------------------------------------
# Worker mode (`python -m src.main --worker`): one pass every 5 minutes inside
# one GitHub Actions job, plus the successor dispatch.
# ---------------------------------------------------------------------------

import argparse

from src import main as worker_module


class FakeResponse:
    def __init__(self, status_code=200, body=None, text=""):
        self.status_code = status_code
        self._body = body if body is not None else {}
        self.text = text or str(self._body)

    def json(self):
        return self._body


class FakeGitHub:
    def __init__(self, state="active", dispatch_status=204):
        self.state = state
        self.dispatch_status = dispatch_status
        self.gets = []
        self.posts = []

    def get(self, url, headers=None, timeout=None):
        self.gets.append((url, headers))
        return FakeResponse(200, {"state": self.state})

    def post(self, url, headers=None, json=None, timeout=None):
        self.posts.append((url, headers, json))
        return FakeResponse(self.dispatch_status, {}, "error text")


class FakeGit:
    def __init__(self, status_stdout="", fail_on=None):
        self.status_stdout = status_stdout
        self.fail_on = fail_on
        self.calls = []

    def __call__(self, *argv):
        self.calls.append(argv)
        failed = self.fail_on is not None and self.fail_on in argv
        return argparse.Namespace(
            returncode=1 if failed else 0,
            stdout=self.status_stdout if argv[0] == "status" else "",
            stderr="boom" if failed else "",
        )


def make_worker_args(tmp_path, **overrides):
    values = {
        "config": str(tmp_path / "config.json"),
        "state": str(tmp_path / "trading_state.json"),
        "dry_run": False,
        "worker": True,
        "interval_seconds": 300,
        "duration_minutes": 10,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


@pytest.fixture
def fake_clock(monkeypatch):
    clock = {"now": 0.0, "sleeps": []}

    def fake_sleep(seconds):
        clock["sleeps"].append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(worker_module, "worker_monotonic", lambda: clock["now"])
    monkeypatch.setattr(worker_module, "worker_sleep", fake_sleep)
    return clock


@pytest.fixture
def no_git(monkeypatch):
    calls = {"commit": 0, "dispatch": []}
    monkeypatch.setattr(
        worker_module, "worker_commit_state_and_config", lambda: calls.__setitem__("commit", calls["commit"] + 1) or True
    )
    monkeypatch.setattr(
        worker_module,
        "worker_dispatch_successor",
        lambda *a, **k: calls["dispatch"].append(1) or True,
    )
    return calls


def test_worker_runs_one_pass_every_interval_and_stops_after_duration(tmp_path, monkeypatch, fake_clock, no_git):
    times = []
    monkeypatch.setattr(
        worker_module, "worker_run_pass", lambda config, state, dry_run: times.append(fake_clock["now"]) or 0
    )

    rc = worker_module.run_worker(make_worker_args(tmp_path, duration_minutes=10))

    assert rc == 0
    assert times == [0.0, 300.0, 600.0]
    assert fake_clock["sleeps"] == [300.0, 300.0]
    assert no_git["commit"] == 3
    assert len(no_git["dispatch"]) == 1  # one successor dispatched at start


def test_worker_failed_pass_does_not_stop_the_worker(tmp_path, monkeypatch, fake_clock, no_git):
    results = [1, 0, 1]
    calls = {"count": 0}

    def flaky_pass(config, state, dry_run):
        rc = results[calls["count"]]
        calls["count"] += 1
        return rc

    monkeypatch.setattr(worker_module, "worker_run_pass", flaky_pass)

    rc = worker_module.run_worker(make_worker_args(tmp_path, duration_minutes=10))

    assert rc == 0
    assert calls["count"] == 3
    assert no_git["commit"] == 3


def test_worker_dispatch_is_retried_when_first_attempt_fails(tmp_path, monkeypatch, fake_clock, no_git):
    attempts = []
    outcomes = [False, True]

    def fake_dispatch(*args, **kwargs):
        outcome = outcomes[min(len(attempts), len(outcomes) - 1)]
        attempts.append(outcome)
        return outcome

    monkeypatch.setattr(worker_module, "worker_dispatch_successor", fake_dispatch)
    monkeypatch.setattr(worker_module, "worker_run_pass", lambda config, state, dry_run: 0)

    worker_module.run_worker(make_worker_args(tmp_path, duration_minutes=5))

    assert attempts == [False, True]  # start, then after the first pass


def test_worker_dry_run_does_not_commit_or_dispatch(tmp_path, monkeypatch, fake_clock, no_git):
    seen = []
    monkeypatch.setattr(
        worker_module, "worker_run_pass", lambda config, state, dry_run: seen.append(dry_run) or 0
    )

    worker_module.run_worker(make_worker_args(tmp_path, dry_run=True, duration_minutes=5))

    assert seen == [True, True]
    assert no_git["commit"] == 0
    assert no_git["dispatch"] == []


def test_worker_dispatch_successor_sends_dispatch_when_active(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    github = FakeGitHub(state="active")

    assert worker_module.worker_dispatch_successor(session=github) is True
    url, headers, payload = github.posts[0]
    assert url.endswith("/repos/owner/repo/actions/workflows/monitor.yml/dispatches")
    assert headers["Authorization"] == "Bearer tok"
    assert payload == {"ref": "main"}


def test_worker_dispatch_successor_skips_when_workflow_is_disabled(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    github = FakeGitHub(state="disabled_manually")

    assert worker_module.worker_dispatch_successor(session=github) is None
    assert github.posts == []


def test_worker_dispatch_successor_returns_false_on_api_failure(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_REF_NAME", "main")
    github = FakeGitHub(state="active", dispatch_status=403)

    assert worker_module.worker_dispatch_successor(session=github) is False


def test_worker_dispatch_successor_skips_outside_github_actions(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    github = FakeGitHub()

    assert worker_module.worker_dispatch_successor(session=github) is None
    assert github.gets == [] and github.posts == []


def test_worker_commit_skips_when_nothing_changed(monkeypatch):
    fake = FakeGit(status_stdout="")
    monkeypatch.setattr(worker_module, "_git", fake)

    assert worker_module.worker_commit_state_and_config() is False
    assert [call[0] for call in fake.calls] == ["status"]


def test_worker_commit_pushes_changed_state_and_config(monkeypatch):
    fake = FakeGit(status_stdout=" M state/trading_state.json\n")
    monkeypatch.setattr(worker_module, "_git", fake)
    monkeypatch.setenv("GITHUB_REF_NAME", "main")

    assert worker_module.worker_commit_state_and_config() is True
    commands = [call[0] for call in fake.calls]
    assert commands == ["status", "add", "-c", "pull", "push"]
    assert fake.calls[-1] == ("push", "origin", "HEAD:main")
    assert "commit" in fake.calls[2]
    assert worker_module.COMMIT_MESSAGE in fake.calls[2]
    assert any("user.name=github-actions[bot]" in part for part in fake.calls[2])


def test_worker_commit_reports_failure_without_raising(monkeypatch):
    fake = FakeGit(status_stdout=" M config/config.json\n", fail_on="push")
    monkeypatch.setattr(worker_module, "_git", fake)
    monkeypatch.setenv("GITHUB_REF_NAME", "main")

    assert worker_module.worker_commit_state_and_config() is False


def test_worker_parser_defaults():
    args = worker_module.build_parser().parse_args([])
    assert args.worker is False
    assert args.interval_seconds == 300
    assert args.duration_minutes == 330
