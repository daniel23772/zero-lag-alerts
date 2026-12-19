"""One finite monitoring run, started by GitHub Actions or manually.

Flow: load config -> load state -> connect to Deriv -> fetch closed candles ->
evaluate direction/entry/exit -> send Telegram alerts -> save state -> exit.
There is no infinite loop here; the workflow scheduler starts each run.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import alerts, commands, config as config_module, market, state as state_module
from .deriv import DerivClient, DerivError
from .strategy import evaluate_instrument
from .telegram import TelegramError, send_telegram_message

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv is optional for local runs
    def load_dotenv(*args, **kwargs):  # type: ignore
        return False

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "config.json"
DEFAULT_STATE = ROOT / "state" / "trading_state.json"
PROCESSED_LIMIT = 500

logger = logging.getLogger("src.main")


def utc_iso(epoch: Optional[float] = None) -> str:
    moment = datetime.now(timezone.utc) if epoch is None else datetime.fromtimestamp(epoch, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Zero Lag major-trend alert monitor (Gold and Bitcoin).")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="path to config.json")
    parser.add_argument("--state", default=str(DEFAULT_STATE), help="path to trading_state.json")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="fetch data and print alerts without sending Telegram messages or saving state",
    )
    return parser


async def collect_instruments(
    client: DerivClient,
    cfg: Dict[str, Any],
    state_doc: Dict[str, Any],
    now_epoch: float,
    now_iso: str,
    notes: List[str],
) -> Tuple[List[alerts.Signal], List[str]]:
    """Evaluate every enabled instrument. One instrument cannot block the other."""
    new_signals: List[alerts.Signal] = []
    errors: List[str] = []
    active_symbols: Optional[List[Dict[str, Any]]] = None

    for key, inst_cfg in cfg["instruments"].items():
        if not inst_cfg["enabled"]:
            notes.append(f"{key}: disabled in config")
            continue
        try:
            if active_symbols is None:
                active_symbols = await client.active_symbols()
            symbol = market.resolve_symbol(key, inst_cfg["symbol"], active_symbols)
            needed = sorted({inst_cfg["direction_timeframe"], inst_cfg["entry_timeframe"]})
            count = market.fetch_count(inst_cfg["length"])
            candles_by_tf: Dict[str, List[Dict[str, Any]]] = {}
            seconds_by_tf: Dict[str, int] = {}
            for tf in needed:
                seconds = market.timeframe_seconds(tf)
                seconds_by_tf[tf] = seconds
                raw = await client.candles(symbol, seconds, count)
                candles_by_tf[tf] = market.normalize_closed_candles(raw, seconds, now_epoch, symbol)

            existing = state_doc["instruments"].get(key)
            result = evaluate_instrument(
                instrument_key=key,
                instrument_config=inst_cfg,
                instrument_state=existing,
                candles_by_tf=candles_by_tf,
                timeframe_seconds=seconds_by_tf,
                now_iso=now_iso,
            )
            result.state["symbol"] = symbol
            result.state["alert_name"] = inst_cfg["alert_name"]
            state_doc["instruments"][key] = result.state
            notes.extend(result.notes)
            notes.append(
                f"{key}: symbol={symbol} position={result.state.get('position')} "
                f"trends={result.state.get('trends')}"
            )
            new_signals.extend(result.signals)
        except Exception as exc:  # noqa: BLE001 - isolate instruments from each other
            message = f"{key}: {type(exc).__name__}: {exc}"
            errors.append(message)
            logger.error("instrument failed: %s", message)
    return new_signals, errors


async def run_once(args: argparse.Namespace) -> int:
    cfg = config_module.load_config(args.config)
    state_path = Path(args.state)
    state_doc = state_module.load_state(state_path)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not args.dry_run and (not token or not chat_id):
        logger.error("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set (or use --dry-run)")
        return 1

    # Telegram commands (/help, /config, /set, /enable, /disable, /reset) are
    # read before the instruments run, so a change is used in the same run.
    if not args.dry_run:
        try:
            cfg, command_count = commands.process_telegram_commands(
                cfg, state_doc, args.config, token, chat_id
            )
        except TelegramError as exc:
            logger.warning("Telegram command check failed: %s", exc)
        else:
            if command_count:
                logger.info("read %d Telegram update(s)", command_count)
                state_module.save_state(state_path, state_doc)

    notes: List[str] = []
    errors: List[str] = []
    new_signals: List[alerts.Signal] = []

    try:
        async with DerivClient() as client:
            now_epoch = await client.server_time()
            now_iso = utc_iso(now_epoch)
            logger.info("Deriv server time: %s", now_iso)
            new_signals, errors = await collect_instruments(
                client, cfg, state_doc, now_epoch, now_iso, notes
            )
    except DerivError as exc:
        logger.error("Deriv connection failed: %s", exc)
        return 1

    for note in notes:
        logger.info(note)

    # Outbox: alerts left pending by an earlier failed send, then new signals.
    outbox: List[Tuple[str, Dict[str, Any]]] = []
    for key, inst_state in state_doc["instruments"].items():
        for entry in list(inst_state.get("pending_alerts", [])):
            if isinstance(entry, dict) and entry.get("id"):
                outbox.append((key, entry))
    for signal in new_signals:
        inst_state = state_doc["instruments"].setdefault(signal.instrument, {})
        entry = alerts.enqueue_alert(inst_state, signal, now_iso)
        outbox.append((signal.instrument, entry))

    if args.dry_run:
        if not outbox:
            print("DRY RUN: no alerts for this run")
        for _, entry in outbox:
            print("----- DRY RUN: would send to Telegram -----")
            print(entry["text"])
        if errors:
            logger.error("finished with errors: %s", "; ".join(errors))
        return 1 if errors else 0

    delivery_failed = False
    for key, entry in outbox:
        inst_state = state_doc["instruments"][key]
        # Defensive: never send something that was already delivered.
        if entry["id"] in alerts.processed_ids(inst_state) and entry["id"] not in alerts.pending_ids(inst_state):
            continue
        try:
            send_telegram_message(entry["text"], token, chat_id)
        except TelegramError as exc:
            logger.error("Telegram delivery failed for %s (%s): %s", key, entry["id"], exc)
            delivery_failed = True
            break
        alerts.mark_delivered(inst_state, entry["id"], now_iso)
        alerts.trim_processed(inst_state, PROCESSED_LIMIT)
        logger.info("sent alert %s (%s)", entry["id"], key)

    state_module.save_state(state_path, state_doc)

    if errors:
        logger.error("finished with errors: %s", "; ".join(errors))
    if delivery_failed:
        logger.error("some alerts are still pending and will be retried on the next run")
    return 1 if (errors or delivery_failed) else 0


def main(argv: Optional[List[str]] = None) -> int:
    load_dotenv(ROOT / ".env", override=False)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)sZ %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run_once(args))
    except (config_module.ConfigError, state_module.StateError) as exc:
        logger.error("%s", exc)
        return 1
    except Exception:  # noqa: BLE001 - a workflow run must fail loudly, not silently
        logger.exception("unexpected error")
        return 1


if __name__ == "__main__":
    sys.exit(main())
