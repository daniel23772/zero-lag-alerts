"""Configuration tests: global defaults, per-instrument overrides, validation."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from src.config import ConfigError, load_config, validate_config

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def base_config():
    return json.loads((PROJECT_ROOT / "config" / "config.json").read_text(encoding="utf-8"))


def test_project_config_is_valid_and_has_expected_defaults():
    cfg = load_config(PROJECT_ROOT / "config" / "config.json")
    assert cfg["global"]["length"] == 70
    assert cfg["global"]["band_multiplier"] == 1.2
    assert cfg["global"]["confirmation"] == "candle_close"
    assert cfg["global"]["major_signals_only"] is True
    assert cfg["global"]["continuations"] is False
    assert cfg["global"]["duplicate_protection"] is True
    assert set(cfg["instruments"]) == {"gold", "bitcoin"}

    gold = cfg["instruments"]["gold"]
    assert gold["symbol"] == "AUTO_DISCOVER"
    assert gold["direction_timeframe"] == "1D"
    assert gold["entry_timeframe"] == "4H"
    assert gold["exit_mode"] == "entry_timeframe"
    assert gold["length"] == 70
    assert gold["alert_name"] == "XAUUSD"

    bitcoin = cfg["instruments"]["bitcoin"]
    assert bitcoin["exit_mode"] == "direction_timeframe"
    assert bitcoin["entry_timeframe"] == "4H"
    assert bitcoin["direction_timeframe"] == "1D"
    assert bitcoin["alert_name"] == "BTCUSD"


def test_instruments_are_configured_independently():
    raw = base_config()
    raw["instruments"]["gold"].update(
        {"length": 50, "band_multiplier": 1.5, "exit_mode": "direction_timeframe", "entry_timeframe": "1H"}
    )
    raw["instruments"]["bitcoin"].update(
        {"length": 90, "band_multiplier": 2.0, "exit_mode": "entry_timeframe", "entry_timeframe": "4H"}
    )
    cfg = validate_config(raw)
    gold = cfg["instruments"]["gold"]
    bitcoin = cfg["instruments"]["bitcoin"]
    assert (gold["length"], gold["band_multiplier"], gold["exit_mode"], gold["entry_timeframe"]) == (
        50, 1.5, "direction_timeframe", "1H"
    )
    assert (bitcoin["length"], bitcoin["band_multiplier"], bitcoin["exit_mode"], bitcoin["entry_timeframe"]) == (
        90, 2.0, "entry_timeframe", "4H"
    )


def test_global_defaults_apply_when_instrument_override_is_omitted():
    raw = base_config()
    raw["global"]["length"] = 55
    raw["global"]["band_multiplier"] = 1.7
    del raw["instruments"]["gold"]["length"]
    del raw["instruments"]["gold"]["band_multiplier"]
    del raw["instruments"]["bitcoin"]["band_multiplier"]
    raw["instruments"]["bitcoin"]["length"] = 99
    cfg = validate_config(raw)
    assert cfg["instruments"]["gold"]["length"] == 55
    assert cfg["instruments"]["gold"]["band_multiplier"] == 1.7
    assert cfg["instruments"]["bitcoin"]["length"] == 99
    assert cfg["instruments"]["bitcoin"]["band_multiplier"] == 1.7


def test_timeframes_are_normalized_to_canonical_names():
    raw = base_config()
    raw["instruments"]["gold"]["entry_timeframe"] = "4h"
    raw["instruments"]["gold"]["direction_timeframe"] = "1d"
    cfg = validate_config(raw)
    assert cfg["instruments"]["gold"]["entry_timeframe"] == "4H"
    assert cfg["instruments"]["gold"]["direction_timeframe"] == "1D"


@pytest.mark.parametrize(
    "mutate, message_part",
    [
        (lambda r: r["instruments"]["gold"].update({"exit_mode": "daily"}), "exit_mode"),
        (lambda r: r["instruments"]["bitcoin"].update({"exit_mode": "4h"}), "exit_mode"),
        (lambda r: r["global"].update({"continuations": True}), "continuations"),
        (lambda r: r["global"].update({"major_signals_only": False}), "major_signals_only"),
        (lambda r: r["global"].update({"confirmation": "intrabar"}), "confirmation"),
        (lambda r: r["global"].update({"duplicate_protection": False}), "duplicate_protection"),
        (lambda r: r["instruments"].pop("bitcoin"), "bitcoin"),
        (lambda r: r["instruments"].update({"silver": {}}), "silver"),
        (lambda r: r["instruments"]["gold"].update({"entry_timeframe": "3D"}), "timeframe"),
        (lambda r: r["instruments"]["gold"].update({"length": 0}), "length"),
        (lambda r: r["instruments"]["gold"].update({"band_multiplier": -1}), "band_multiplier"),
        (lambda r: r["instruments"]["gold"].update({"symbol": ""}), "symbol"),
        (lambda r: r["instruments"]["gold"].update({"enabled": "yes"}), "enabled"),
    ],
)
def test_invalid_config_is_rejected(mutate, message_part):
    raw = base_config()
    mutate(raw)
    with pytest.raises(ConfigError) as excinfo:
        validate_config(raw)
    assert message_part in str(excinfo.value)


def test_disabled_instrument_stays_in_config():
    raw = base_config()
    raw["instruments"]["bitcoin"]["enabled"] = False
    cfg = validate_config(raw)
    assert cfg["instruments"]["bitcoin"]["enabled"] is False
    assert cfg["instruments"]["gold"]["enabled"] is True


def test_missing_or_broken_config_file_raises(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{oops", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(broken)


def test_validate_config_does_not_mutate_input():
    raw = base_config()
    original = copy.deepcopy(raw)
    validate_config(raw)
    assert raw == original
