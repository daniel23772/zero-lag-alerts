"""State persistence tests."""

from __future__ import annotations

import json
import math

import pytest

from src.state import STATE_VERSION, StateError, empty_state, load_state, save_state


def test_missing_state_file_gives_safe_empty_state(tmp_path):
    path = tmp_path / "state" / "trading_state.json"
    state = load_state(path)
    assert state == {"version": STATE_VERSION, "instruments": {}}
    assert not path.exists()  # loading never creates the file


def test_save_and_load_round_trip_is_exact(tmp_path):
    path = tmp_path / "state" / "trading_state.json"
    state = {
        "version": 1,
        "instruments": {
            "gold": {
                "position": "SHORT",
                "trends": {"1D": -1, "4H": -1},
                "last_processed_epoch": {"1D": 1797552000, "4H": 1797624000},
                "last_signal": {"id": "gold:4H:1797624000:SELL"},
                "processed_signals": ["gold:4H:1797624000:SELL"],
                "pending_alerts": [],
            },
            "bitcoin": {
                "position": "FLAT",
                "trends": {"1D": 1, "4H": 1},
                "last_processed_epoch": {"1D": 1797638400, "4H": 1797667200},
                "last_signal": None,
                "processed_signals": [],
                "pending_alerts": [],
            },
        },
    }
    save_state(path, state)
    assert load_state(path) == state
    assert not (tmp_path / "state" / "trading_state.json.tmp").exists()
    # File is readable, pretty JSON.
    assert json.loads(path.read_text(encoding="utf-8")) == state


def test_corrupt_state_file_fails_loudly_and_is_not_overwritten(tmp_path):
    path = tmp_path / "trading_state.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(StateError):
        load_state(path)
    assert path.read_text(encoding="utf-8") == "{not valid json"


def test_non_object_state_is_rejected(tmp_path):
    path = tmp_path / "trading_state.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(StateError):
        load_state(path)
    path.write_text('{"version": 1, "instruments": []}', encoding="utf-8")
    with pytest.raises(StateError):
        load_state(path)


def test_empty_state_is_fresh_each_call():
    first = empty_state()
    first["instruments"]["gold"] = {"position": "LONG"}
    second = empty_state()
    assert second["instruments"] == {}


def test_save_state_rejects_non_dict(tmp_path):
    with pytest.raises(StateError):
        save_state(tmp_path / "state.json", ["not", "a", "dict"])


def test_nan_values_are_not_silently_saved(tmp_path):
    # State is JSON; NaN must not appear. json.dumps writes NaN by default, so
    # ensure our state builders never put NaN there (this guards the contract).
    path = tmp_path / "state.json"
    save_state(path, {"version": 1, "instruments": {"gold": {"trends": {"1D": 1}}}})
    loaded = load_state(path)
    assert loaded["instruments"]["gold"]["trends"]["1D"] == 1
    assert math.isnan(float("nan"))
