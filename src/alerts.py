"""Alert definitions, message formatting and delivery bookkeeping."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional

EXIT_MODES = ("entry_timeframe", "direction_timeframe")

ENTRY_ACTIONS = ("BUY", "SELL")
CLOSE_ACTIONS = ("CLOSE_BUY", "CLOSE_SELL")
ALL_ACTIONS = ENTRY_ACTIONS + CLOSE_ACTIONS

HEADER = "ZERO LAG MAJOR TREND"


class AlertError(ValueError):
    """Raised when an alert cannot be built or recorded."""


@dataclass(frozen=True)
class Signal:
    """One confirmed major-trend signal, ready to be formatted and sent."""

    instrument: str        # config key, e.g. "gold"
    alert_name: str        # name shown in the alert, e.g. "XAUUSD"
    timeframe: str         # config timeframe of the signal candle, e.g. "4H" or "1D"
    candle_epoch: int      # open time of the confirmed candle (UTC seconds)
    close_epoch: int       # close time of the confirmed candle (UTC seconds)
    action: str            # BUY | SELL | CLOSE_BUY | CLOSE_SELL
    direction: str         # BULLISH | BEARISH (direction of this signal)

    @property
    def is_entry(self) -> bool:
        return self.action in ENTRY_ACTIONS

    @property
    def signal_id(self) -> str:
        return f"{self.instrument}:{self.timeframe}:{self.candle_epoch}:{self.action}"


def timeframe_label(timeframe: str) -> str:
    """Human label used inside messages. 1D is called Daily, as in the brief."""
    return "Daily" if timeframe == "1D" else timeframe


def format_utc(epoch: int) -> str:
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def format_signal(signal: Signal) -> str:
    """Build the concise Telegram alert text."""
    if signal.action not in ALL_ACTIONS:
        raise AlertError(f"unknown alert action: {signal.action!r}")
    if signal.direction not in ("BULLISH", "BEARISH"):
        raise AlertError(f"unknown signal direction: {signal.direction!r}")
    first_line = f"{signal.alert_name} | {signal.timeframe}"
    if signal.action in ENTRY_ACTIONS:
        return (
            f"{first_line}\n"
            f"{HEADER}\n\n"
            f"{signal.action}\n\n"
            f"Direction: {signal.direction}\n"
            f"Entry Signal: CONFIRMED\n"
            f"Candle closed: {format_utc(signal.close_epoch)}"
        )
    side = "BUY" if signal.action == "CLOSE_BUY" else "SELL"
    label = timeframe_label(signal.timeframe)
    return (
        f"{first_line}\n"
        f"{HEADER}\n\n"
        f"CLOSE {side}\n\n"
        f"Reason: {label} major {signal.direction.lower()} transition\n"
        f"Candle closed: {format_utc(signal.close_epoch)}"
    )


# ---------------------------------------------------------------------------
# Delivery bookkeeping. These helpers work on one instrument state dict and
# are used by both the production runner and the tests, so duplicate
# prevention is exercised on the same code path.
# ---------------------------------------------------------------------------


def processed_ids(instrument_state: Dict) -> set:
    return {str(item) for item in instrument_state.get("processed_signals", [])}


def pending_ids(instrument_state: Dict) -> set:
    return {
        str(item.get("id"))
        for item in instrument_state.get("pending_alerts", [])
        if isinstance(item, dict) and item.get("id")
    }


def enqueue_alert(instrument_state: Dict, signal: Signal, created_at_utc: str) -> Dict:
    """Put a signal in the pending queue, unless it is already pending/sent.

    Returns the pending entry for this signal.
    """
    pending: List[Dict] = instrument_state.setdefault("pending_alerts", [])
    signal_id = signal.signal_id
    for entry in pending:
        if isinstance(entry, dict) and entry.get("id") == signal_id:
            return entry
    if signal_id in processed_ids(instrument_state):
        raise AlertError(f"signal was already delivered: {signal_id}")
    entry = {
        "id": signal_id,
        "instrument": signal.instrument,
        "text": format_signal(signal),
        "created_at_utc": created_at_utc,
    }
    pending.append(entry)
    return entry


def mark_delivered(instrument_state: Dict, alert_id: str, sent_at_utc: str) -> None:
    """Move a pending alert to the delivered list after Telegram accepted it."""
    pending: List[Dict] = instrument_state.setdefault("pending_alerts", [])
    entry: Optional[Dict] = None
    remaining: List[Dict] = []
    for item in pending:
        if isinstance(item, dict) and item.get("id") == alert_id and entry is None:
            entry = item
        else:
            remaining.append(item)
    instrument_state["pending_alerts"] = remaining

    processed: List[str] = instrument_state.setdefault("processed_signals", [])
    if alert_id not in processed:
        processed.append(alert_id)

    if entry is not None:
        instrument_state["last_signal"] = {
            "id": alert_id,
            "instrument": entry.get("instrument"),
            "sent_at_utc": sent_at_utc,
        }


def trim_processed(instrument_state: Dict, limit: int = 500) -> None:
    """Keep the delivered-signal history bounded."""
    if limit < 1:
        raise AlertError("limit must be at least 1")
    processed: List[str] = instrument_state.setdefault("processed_signals", [])
    if len(processed) > limit:
        instrument_state["processed_signals"] = processed[-limit:]
