"""Configuration loading and validation.

Two levels: global defaults, then per-instrument overrides. The system only
supports Gold and Bitcoin, major signals only, confirmed candle closes and
duplicate protection. Unsupported settings raise ConfigError instead of being
silently changed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Union

from . import market
from .alerts import EXIT_MODES

GLOBAL_DEFAULTS: Dict[str, Any] = {
    "monitor_interval": 300,
    "length": 70,
    "band_multiplier": 1.2,
    "confirmation": "candle_close",
    "major_signals_only": True,
    "continuations": False,
    "duplicate_protection": True,
}

INSTRUMENT_KEYS = ("gold", "bitcoin")
DEFAULT_ALERT_NAMES = {"gold": "XAUUSD", "bitcoin": "BTCUSD"}


class ConfigError(Exception):
    """Raised when config.json is missing, malformed or unsupported."""


def _as_positive_int(value: Any, name: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{name} must be a whole number")
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}")
    return value


def _as_positive_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{name} must be a number")
    number = float(value)
    if number != number or number <= 0 or number == float("inf"):
        raise ConfigError(f"{name} must be greater than 0")
    return number


def validate_config(raw: Any) -> Dict[str, Any]:
    """Validate a parsed config object and return the resolved config."""
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a JSON object")

    global_raw = raw.get("global", {})
    if not isinstance(global_raw, dict):
        raise ConfigError("'global' must be a JSON object")
    global_cfg = dict(GLOBAL_DEFAULTS)
    global_cfg.update(global_raw)

    global_cfg["monitor_interval"] = _as_positive_int(global_cfg["monitor_interval"], "global.monitor_interval", 60)
    global_cfg["length"] = _as_positive_int(global_cfg["length"], "global.length")
    global_cfg["band_multiplier"] = _as_positive_float(global_cfg["band_multiplier"], "global.band_multiplier")
    if global_cfg.get("confirmation") != "candle_close":
        raise ConfigError("global.confirmation must be 'candle_close' (only confirmed candles are supported)")
    if global_cfg.get("major_signals_only") is not True:
        raise ConfigError("global.major_signals_only must be true (only major trend signals are supported)")
    if global_cfg.get("continuations") is not False:
        raise ConfigError("global.continuations must be false (continuation signals are not supported)")
    if global_cfg.get("duplicate_protection") is not True:
        raise ConfigError("global.duplicate_protection must be true")

    instruments_raw = raw.get("instruments")
    if not isinstance(instruments_raw, dict):
        raise ConfigError("'instruments' must be a JSON object")
    unknown = [key for key in instruments_raw if key not in INSTRUMENT_KEYS]
    if unknown:
        raise ConfigError(f"only gold and bitcoin are supported; unknown instrument(s): {', '.join(unknown)}")
    missing = [key for key in INSTRUMENT_KEYS if key not in instruments_raw]
    if missing:
        raise ConfigError(f"missing instrument section(s): {', '.join(missing)}")

    resolved_instruments: Dict[str, Any] = {}
    for key in INSTRUMENT_KEYS:
        inst_raw = instruments_raw[key]
        if not isinstance(inst_raw, dict):
            raise ConfigError(f"instruments.{key} must be a JSON object")
        name = f"instruments.{key}"

        enabled = inst_raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"{name}.enabled must be true or false")

        symbol = inst_raw.get("symbol", market.AUTO_DISCOVER)
        if not isinstance(symbol, str) or not symbol.strip():
            raise ConfigError(f"{name}.symbol must be text, e.g. 'AUTO_DISCOVER' or 'frxXAUUSD'")

        try:
            direction_tf = market.canonical_timeframe(inst_raw.get("direction_timeframe", "1D"))
            entry_tf = market.canonical_timeframe(inst_raw.get("entry_timeframe", "4H"))
        except market.MarketDataError as exc:
            raise ConfigError(f"{name}: {exc}") from exc

        exit_mode = inst_raw.get("exit_mode")
        if exit_mode not in EXIT_MODES:
            raise ConfigError(f"{name}.exit_mode must be one of: {', '.join(EXIT_MODES)}")

        length = _as_positive_int(inst_raw.get("length", global_cfg["length"]), f"{name}.length")
        band_multiplier = _as_positive_float(
            inst_raw.get("band_multiplier", global_cfg["band_multiplier"]),
            f"{name}.band_multiplier",
        )

        alert_name = inst_raw.get("alert_name", DEFAULT_ALERT_NAMES[key])
        if not isinstance(alert_name, str) or not alert_name.strip():
            raise ConfigError(f"{name}.alert_name must be non-empty text")

        resolved_instruments[key] = {
            "enabled": enabled,
            "symbol": symbol.strip(),
            "direction_timeframe": direction_tf,
            "entry_timeframe": entry_tf,
            "exit_mode": exit_mode,
            "length": length,
            "band_multiplier": band_multiplier,
            "alert_name": alert_name.strip(),
        }

    return {"global": global_cfg, "instruments": resolved_instruments}


def load_config(path: Union[str, Path]) -> Dict[str, Any]:
    config_path = Path(path)
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from exc
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config file {config_path} is not valid JSON: {exc}") from exc
    return validate_config(raw)


def default_raw_config() -> Dict[str, Any]:
    """Shipped default configuration (used by /reset)."""
    return {
        "global": dict(GLOBAL_DEFAULTS),
        "instruments": {
            "gold": {
                "enabled": True,
                "symbol": market.AUTO_DISCOVER,
                "alert_name": DEFAULT_ALERT_NAMES["gold"],
                "direction_timeframe": "1D",
                "entry_timeframe": "4H",
                "exit_mode": "entry_timeframe",
                "length": 70,
                "band_multiplier": 1.2,
            },
            "bitcoin": {
                "enabled": True,
                "symbol": market.AUTO_DISCOVER,
                "alert_name": DEFAULT_ALERT_NAMES["bitcoin"],
                "direction_timeframe": "1D",
                "entry_timeframe": "4H",
                "exit_mode": "direction_timeframe",
                "length": 70,
                "band_multiplier": 1.2,
            },
        },
    }


def default_config() -> Dict[str, Any]:
    """Validated default configuration."""
    return validate_config(default_raw_config())


GLOBAL_ORDER = (
    "monitor_interval",
    "length",
    "band_multiplier",
    "confirmation",
    "major_signals_only",
    "continuations",
    "duplicate_protection",
)
INSTRUMENT_ORDER = (
    "enabled",
    "symbol",
    "alert_name",
    "direction_timeframe",
    "entry_timeframe",
    "exit_mode",
    "length",
    "band_multiplier",
)


def save_config(path: Union[str, Path], cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and write the config atomically. Returns the saved config."""
    resolved = validate_config(cfg)
    raw = {
        "global": {key: resolved["global"][key] for key in GLOBAL_ORDER},
        "instruments": {
            key: {field: resolved["instruments"][key][field] for field in INSTRUMENT_ORDER}
            for key in INSTRUMENT_KEYS
        },
    }
    config_path = Path(path)
    tmp_path = config_path.with_name(config_path.name + ".tmp")
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(raw, indent=2, ensure_ascii=False) + "\n"
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, config_path)
    except OSError as exc:
        raise ConfigError(f"cannot write config file {config_path}: {exc}") from exc
    return resolved
