"""Telegram commands: /help, /config, /set, /enable, /disable, /reset.

Only messages from the saved TELEGRAM_CHAT_ID are accepted. Other chats get no
reply and cannot change anything. Every change is validated with
config.validate_config and written to config/config.json (the workflow commits
the file). The next run uses the new settings.

Replies are written in simple text (no Markdown) so every Telegram client shows
them the same way.
"""

from __future__ import annotations

import copy
import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from . import config as config_module
from . import market
from .telegram import TelegramError, get_telegram_updates, send_telegram_message

logger = logging.getLogger("src.commands")

TIMEFRAMES = tuple(market.TIMEFRAMES.keys())
LENGTH_MIN = 1
LENGTH_MAX = 500
MAX_MESSAGE_CHARS = 3900

MARKETS: Dict[str, Tuple[str, ...]] = {
    "gold": ("gold",),
    "bitcoin": ("bitcoin",),
    "both": ("gold", "bitcoin"),
}

SETTINGS: Dict[str, Dict[str, Any]] = {
    "direction": {
        "key": "direction_timeframe",
        "label": "direction time frame",
        "aliases": ("direction", "direction_timeframe"),
    },
    "entry": {
        "key": "entry_timeframe",
        "label": "entry time frame",
        "aliases": ("entry", "entry_timeframe"),
    },
    "exit": {
        "key": "exit_mode",
        "label": "exit time frame",
        "aliases": ("exit", "exit_mode"),
    },
    "length": {
        "key": "length",
        "label": "length",
        "aliases": ("length",),
    },
    "band": {
        "key": "band_multiplier",
        "label": "band",
        "aliases": ("band", "band_multiplier"),
    },
}

SETTING_ALIASES: Dict[str, str] = {
    alias: name for name, spec in SETTINGS.items() for alias in spec["aliases"]
}


class CommandError(Exception):
    """Raised when a command cannot be applied."""


def _on_off(value: bool) -> str:
    return "ON" if value else "OFF"


def _tf_label(tf: str) -> str:
    return "1D (Daily)" if tf == "1D" else tf


def _exit_label(mode: str) -> str:
    return "entry" if mode == "entry_timeframe" else "direction"


def _number_label(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _display(setting: str, value: Any) -> str:
    if setting in ("direction", "entry"):
        return _tf_label(value)
    if setting == "exit":
        return _exit_label(value)
    if setting == "band":
        return _number_label(value)
    return str(value)


def _parse_value(setting: str, raw: str) -> Any:
    text = (raw or "").strip()
    if setting in ("direction", "entry"):
        try:
            return market.canonical_timeframe(text)
        except market.MarketDataError:
            word = "Direction" if setting == "direction" else "Entry"
            raise CommandError(
                f"Not saved. {word} must be one of: {', '.join(TIMEFRAMES)}."
            ) from None
    if setting == "exit":
        lowered = text.lower()
        if lowered in ("entry", "entry_timeframe"):
            return "entry_timeframe"
        if lowered in ("direction", "direction_timeframe"):
            return "direction_timeframe"
        raise CommandError("Not saved. Exit must be: entry or direction.")
    if setting == "length":
        try:
            number = int(text)
        except ValueError:
            raise CommandError(
                f"Not saved. Length must be a whole number from {LENGTH_MIN} to {LENGTH_MAX}."
            ) from None
        if number < LENGTH_MIN or number > LENGTH_MAX:
            raise CommandError(
                f"Not saved. Length must be a whole number from {LENGTH_MIN} to {LENGTH_MAX}."
            )
        return number
    if setting == "band":
        try:
            number = float(text)
        except ValueError:
            raise CommandError("Not saved. Band must be a number greater than 0.") from None
        if not math.isfinite(number) or number <= 0:
            raise CommandError("Not saved. Band must be a number greater than 0.")
        return number
    raise CommandError("Not saved. Unknown setting.")


def _now_pair(cfg: Dict[str, Any], setting: str) -> str:
    key = SETTINGS[setting]["key"]
    gold = cfg["instruments"]["gold"][key]
    bitcoin = cfg["instruments"]["bitcoin"][key]
    return (
        f"gold = {_display(setting, gold)}, "
        f"bitcoin = {_display(setting, bitcoin)}"
    )


def _help_text(cfg: Dict[str, Any]) -> str:
    gold = cfg["instruments"]["gold"]
    bitcoin = cfg["instruments"]["bitcoin"]
    global_cfg = cfg["global"]
    tf_list = ", ".join(TIMEFRAMES)
    lines = [
        "HELP - ZERO LAG ALERTS BOT",
        "",
        "This bot sends Gold and Bitcoin alerts. You can also change settings here.",
        "",
        "COMMANDS",
        "/help - show this help",
        "/config - show the settings in use now",
        "/set <market> <setting> <value> - change one setting",
        "/enable <market> - turn a market on",
        "/disable <market> - turn a market off",
        "/reset - put all settings back to their default values",
        "",
        "<market> is: gold, bitcoin, or both",
        "Send one command per message. Only this chat can use the commands.",
        "",
        "SETTINGS YOU CAN CHANGE",
        "",
        "direction <value> - the large time frame that decides which side you may trade.",
        f"  Allowed: {tf_list}",
        "  Default: 1D (Daily) for gold and bitcoin",
        f"  Now: {_now_pair(cfg, 'direction')}",
        "",
        "entry <value> - the time frame that gives BUY and SELL signals.",
        "  Allowed: same list as direction",
        "  Default: 4H for gold and bitcoin",
        f"  Now: {_now_pair(cfg, 'entry')}",
        "",
        "exit <value> - the time frame that closes an open trade.",
        "  Allowed: entry = close on an entry time frame signal",
        "           direction = close on a direction time frame signal",
        "  Default: gold = entry, bitcoin = direction",
        f"  Now: {_now_pair(cfg, 'exit')}",
        "",
        "length <value> - how many candles the indicator looks back.",
        f"  Allowed: whole number from {LENGTH_MIN} to {LENGTH_MAX}",
        "  Default: 70 for gold and bitcoin",
        "  Note: on daily candles keep it at 85 or less for gold and 120 or less for bitcoin.",
        f"  Now: {_now_pair(cfg, 'length')}",
        "",
        "band <value> - how wide the trend bands are. Bigger = fewer trend changes.",
        "  Allowed: number greater than 0",
        "  Default: 1.2 for gold and bitcoin",
        f"  Now: {_now_pair(cfg, 'band')}",
        "",
        "ON / OFF",
        f"Now: gold = {_on_off(gold['enabled'])}, bitcoin = {_on_off(bitcoin['enabled'])}",
        "",
        "EXAMPLES",
        "/set gold direction 1D",
        "/set gold entry 4H",
        "/set gold exit entry",
        "/set both length 50",
        "/set bitcoin band 1.5",
        "/reset",
        "",
        "FIXED SETTINGS (cannot be changed by commands)",
        f"- Only closed candles are used (confirmation = {global_cfg['confirmation']})",
        f"- Only major trend signals are used (major_signals_only = {str(global_cfg['major_signals_only']).lower()})",
        f"- Continuation signals are off (continuations = {str(global_cfg['continuations']).lower()})",
        f"- Duplicate alerts are blocked (duplicate_protection = {str(global_cfg['duplicate_protection']).lower()})",
        f"- The check runs every {global_cfg['monitor_interval']} seconds (monitor_interval = {global_cfg['monitor_interval']})",
        f"- Symbols: gold = {gold['symbol']}, bitcoin = {bitcoin['symbol']}",
        "  To change a symbol, the alert name or a fixed setting, edit config/config.json on GitHub.",
        "",
        "NOTES",
        "- /set, /reset, /enable and /disable work from the next run (up to 5 minutes).",
        "- /reset restores all settings. It does not open or close a trade and does not erase alert history.",
        "- /set both changes gold and bitcoin together.",
        "",
        "Send /config to see only the settings in use now.",
    ]
    return "\n".join(lines)


def _config_text(cfg: Dict[str, Any]) -> str:
    defaults = config_module.default_config()
    lines = ["SETTINGS IN USE NOW", ""]
    for market_key in config_module.INSTRUMENT_KEYS:
        inst = cfg["instruments"][market_key]
        default_inst = defaults["instruments"][market_key]
        lines.append(f"{market_key.upper()}: {_on_off(inst['enabled'])}")
        for setting in ("direction", "entry", "exit", "length", "band"):
            key = SETTINGS[setting]["key"]
            current = _display(setting, inst[key])
            default = _display(setting, default_inst[key])
            suffix = "(default)" if current == default else f"(default: {default})"
            lines.append(f"  {SETTINGS[setting]['label']}: {current} {suffix}")
        lines.append(f"  alert name: {inst['alert_name']}")
        lines.append(f"  symbol: {inst['symbol']}")
        lines.append("")
    global_cfg = cfg["global"]
    lines.extend(
        [
            "FIXED SETTINGS",
            f"  confirmation = {global_cfg['confirmation']}",
            f"  major_signals_only = {str(global_cfg['major_signals_only']).lower()}",
            f"  continuations = {str(global_cfg['continuations']).lower()}",
            f"  duplicate_protection = {str(global_cfg['duplicate_protection']).lower()}",
            f"  monitor_interval = {global_cfg['monitor_interval']}",
            "  symbol and alert name: edit config/config.json on GitHub to change them.",
            "",
            "Send /help for all commands. Send /reset to restore the default settings.",
        ]
    )
    return "\n".join(lines)


def _command_set(cfg: Dict[str, Any], args: List[str]) -> Tuple[Dict[str, Any], List[str], bool]:
    usage = (
        "Not saved. Use: /set <market> <setting> <value>\n"
        "Example: /set gold entry 1H\n"
        "Send /help for all settings."
    )
    if len(args) != 3:
        return cfg, [usage], False
    market_arg, setting_arg, value_arg = args
    market_key = market_arg.lower()
    if market_key == "all":
        market_key = "both"
    if market_key not in MARKETS:
        return cfg, ["Not saved. Market must be: gold, bitcoin, or both."], False
    setting = SETTING_ALIASES.get(setting_arg.lower())
    if setting is None:
        return cfg, [f"Not saved. Unknown setting '{setting_arg}'. Send /help for all settings."], False
    try:
        value = _parse_value(setting, value_arg)
    except CommandError as exc:
        return cfg, [str(exc)], False

    spec = SETTINGS[setting]
    new_cfg = copy.deepcopy(cfg)
    lines = ["Saved."]
    for key in MARKETS[market_key]:
        instrument = new_cfg["instruments"][key]
        old = instrument[spec["key"]]
        instrument[spec["key"]] = value
        lines.append(
            f"{key.capitalize()}: {spec['label']} {_display(setting, old)} -> {_display(setting, value)}"
        )
    try:
        validated = config_module.validate_config(new_cfg)
    except config_module.ConfigError as exc:
        return cfg, [f"Not saved. {exc}"], False
    lines.append("The next run uses the new value (up to 5 minutes). Send /config to see all settings.")
    return validated, ["\n".join(lines)], True


def _command_toggle(cfg: Dict[str, Any], args: List[str], enabled: bool) -> Tuple[Dict[str, Any], List[str], bool]:
    word = "enable" if enabled else "disable"
    if len(args) != 1:
        return cfg, [f"Not saved. Use: /{word} <market>\nExample: /{word} gold"], False
    market_key = args[0].lower()
    if market_key == "all":
        market_key = "both"
    if market_key not in MARKETS:
        return cfg, ["Not saved. Market must be: gold, bitcoin, or both."], False
    new_cfg = copy.deepcopy(cfg)
    lines = ["Saved."]
    for key in MARKETS[market_key]:
        new_cfg["instruments"][key]["enabled"] = enabled
        if enabled:
            lines.append(f"{key.capitalize()} is now ON. The next run checks it again.")
        else:
            lines.append(f"{key.capitalize()} is now OFF. It sends no alerts until you turn it on again.")
    try:
        validated = config_module.validate_config(new_cfg)
    except config_module.ConfigError as exc:
        return cfg, [f"Not saved. {exc}"], False
    return validated, ["\n".join(lines)], True


def handle_command(text: str, cfg: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str], bool]:
    """Run one Telegram message. Returns (new_cfg, replies, changed)."""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return cfg, ["I only read commands. Send /help for the list of commands."], False
    parts = stripped.split()
    command = parts[0][1:].split("@", 1)[0].lower()
    args = parts[1:]
    if command in ("help", "start"):
        return cfg, [_help_text(cfg)], False
    if command == "config":
        return cfg, [_config_text(cfg)], False
    if command == "set":
        return _command_set(cfg, args)
    if command in ("enable", "disable"):
        return _command_toggle(cfg, args, command == "enable")
    if command == "reset":
        if args:
            return cfg, ["Not saved. /reset takes no words. Send /reset alone to restore all default settings."], False
        reply = (
            "Done. All settings are back to the default values.\n"
            "The next run uses them (up to 5 minutes). Open trades and alert history are not changed.\n"
            "Send /config to see all settings."
        )
        return config_module.default_config(), [reply], True
    return cfg, [f"Unknown command: /{command}. Send /help for the list of commands."], False


def _split_message(text: str, limit: int = MAX_MESSAGE_CHARS) -> List[str]:
    if len(text) <= limit:
        return [text]
    chunks: List[str] = []
    current = ""
    for line in text.split("\n"):
        candidate = line if not current else current + "\n" + line
        if len(candidate) > limit:
            if current:
                chunks.append(current)
            current = line[:limit]
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def process_telegram_commands(
    cfg: Dict[str, Any],
    state_doc: Dict[str, Any],
    config_path: Union[str, Path],
    bot_token: str,
    chat_id: str,
    session: Optional[Any] = None,
    timeout: float = 20.0,
) -> Tuple[Dict[str, Any], int]:
    """Read new Telegram messages and apply commands.

    Returns (cfg, number of updates read). The update offset is stored in
    state_doc under 'telegram_update_offset' so each message is handled once.
    """
    raw_offset = state_doc.get("telegram_update_offset")
    offset = raw_offset if isinstance(raw_offset, int) and not isinstance(raw_offset, bool) and raw_offset >= 0 else None
    updates = get_telegram_updates(bot_token, offset=offset, timeout=timeout, session=session)
    if not updates:
        return cfg, 0

    allowed_chat = str(chat_id).strip()
    new_offset = offset
    handled = 0
    for update in updates:
        if not isinstance(update, dict):
            continue
        handled += 1
        update_id = update.get("update_id")
        if isinstance(update_id, int) and not isinstance(update_id, bool):
            next_offset = update_id + 1
            new_offset = next_offset if new_offset is None else max(new_offset, next_offset)

        message = update.get("message")
        if not isinstance(message, dict):
            continue
        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        if str(chat.get("id", "")).strip() != allowed_chat:
            # Only the saved chat can use commands. Other chats get no reply.
            continue

        text = message.get("text")
        changed = False
        if not isinstance(text, str) or not text.strip():
            new_cfg = cfg
            replies = ["I only read text commands. Send /help for the list of commands."]
        else:
            new_cfg, replies, changed = handle_command(text, cfg)
        if changed:
            try:
                new_cfg = config_module.save_config(config_path, new_cfg)
                cfg = new_cfg
            except config_module.ConfigError as exc:
                logger.error("could not save config from Telegram command: %s", exc)
                replies = ["Not saved. The config file could not be written. Try again in a few minutes."]
        for reply in replies:
            for chunk in _split_message(reply):
                try:
                    send_telegram_message(chunk, bot_token, allowed_chat, timeout=timeout, session=session)
                except TelegramError as exc:
                    logger.warning("could not send Telegram command reply: %s", exc)

    if new_offset is not None:
        state_doc["telegram_update_offset"] = int(new_offset)
    return cfg, handled
