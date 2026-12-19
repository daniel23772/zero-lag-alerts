"""Multi-timeframe strategy: direction filter, entries, configurable exits.

Rules (from the project brief):

* Direction timeframe (default 1D) decides which side may be traded.
* Entry timeframe (default 4H) gives BUY / SELL on a confirmed major
  transition that agrees with the direction timeframe.
* Exit mode has exactly two choices:
    - "entry_timeframe": an opposite major transition on the entry timeframe
      closes the position.
    - "direction_timeframe": an opposite major transition on the direction
      timeframe closes the position.
* An opposing signal closes a position. It never opens a reverse position on
  the same candle.
* A position is never opened while another position is active.
* Signals are generated from closed candles only. Signals on candles older
  than the latest closed candle (for example after a missed run) update the
  state but do not send a late alert.
* State is initialized safely on first run: no historical alerts are sent.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import zero_lag
from .alerts import EXIT_MODES, Signal

FLAT = "FLAT"
LONG = "LONG"
SHORT = "SHORT"
POSITIONS = (FLAT, LONG, SHORT)


class StrategyError(Exception):
    """Raised when strategy input is not valid."""


@dataclass
class TimeframeSeries:
    """Indicator output for one timeframe, oldest candle first."""

    timeframe: str
    epochs: List[int]       # candle open epochs
    trends: List[int]       # trend at each candle (1, -1 or initial 0)
    major: List[int]        # 1 / -1 on a major transition candle, else 0
    seconds: int            # candle length in seconds


@dataclass
class EvalResult:
    state: Dict[str, Any]
    signals: List[Signal] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


def series_from_candles(
    timeframe: str,
    candles: List[Dict[str, Any]],
    seconds: int,
    length: int,
    band_multiplier: float,
) -> TimeframeSeries:
    """Run the Zero Lag indicator on closed candles of one timeframe."""
    if not candles:
        raise StrategyError(f"no closed candles for timeframe {timeframe}")
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    result = zero_lag.compute(closes, highs, lows, length, band_multiplier)
    return TimeframeSeries(
        timeframe=timeframe,
        epochs=[int(c["epoch"]) for c in candles],
        trends=result.trend,
        major=result.major,
        seconds=int(seconds),
    )


def _new_instrument_state(
    instrument_key: str,
    alert_name: str,
    series_by_tf: Dict[str, TimeframeSeries],
    now_iso: str,
) -> Dict[str, Any]:
    return {
        "position": FLAT,
        "trends": {tf: series_by_tf[tf].trends[-1] for tf in series_by_tf},
        "last_processed_epoch": {tf: series_by_tf[tf].epochs[-1] for tf in series_by_tf},
        "last_signal": None,
        "processed_signals": [],
        "pending_alerts": [],
        "alert_name": alert_name,
        "initialized_at_utc": now_iso,
        "last_run_utc": now_iso,
    }


def _make_signal(
    instrument_key: str,
    alert_name: str,
    action: str,
    timeframe: str,
    candle_epoch: int,
    close_epoch: int,
) -> Signal:
    direction = "BULLISH" if action in ("BUY", "CLOSE_SELL") else "BEARISH"
    return Signal(
        instrument=instrument_key,
        alert_name=alert_name,
        timeframe=timeframe,
        candle_epoch=int(candle_epoch),
        close_epoch=int(close_epoch),
        action=action,
        direction=direction,
    )


def _consider_signal(
    signal: Signal,
    is_latest: bool,
    processed: set,
    pending: set,
    signals: List[Signal],
    notes: List[str],
) -> None:
    if not is_latest:
        notes.append(
            f"{signal.instrument}: no alert for stale {signal.action} on {signal.timeframe} "
            f"candle {signal.candle_epoch}; state was updated"
        )
        return
    if signal.signal_id in processed or signal.signal_id in pending:
        notes.append(f"{signal.instrument}: duplicate alert suppressed ({signal.signal_id})")
        return
    signals.append(signal)


def evaluate_series(
    instrument_key: str,
    alert_name: str,
    instrument_state: Optional[Dict[str, Any]],
    series_by_tf: Dict[str, TimeframeSeries],
    direction_tf: str,
    entry_tf: str,
    exit_mode: str,
    now_iso: str,
) -> EvalResult:
    """Evaluate the strategy for one instrument from precomputed trend series.

    This is the pure strategy layer. Tests feed it controlled series.
    `evaluate_instrument` builds the series from real candles.
    """
    if exit_mode not in EXIT_MODES:
        raise StrategyError(f"exit_mode must be one of: {', '.join(EXIT_MODES)}")
    if direction_tf not in series_by_tf:
        raise StrategyError(f"missing direction timeframe series {direction_tf!r}")
    if entry_tf not in series_by_tf:
        raise StrategyError(f"missing entry timeframe series {entry_tf!r}")
    exit_tf = entry_tf if exit_mode == "entry_timeframe" else direction_tf

    for tf, series in series_by_tf.items():
        n = len(series.epochs)
        if n == 0:
            raise StrategyError(f"timeframe {tf} has no candles")
        if len(series.trends) != n or len(series.major) != n:
            raise StrategyError(f"timeframe {tf} series has inconsistent lengths")
        if any(b <= a for a, b in zip(series.epochs, series.epochs[1:])):
            raise StrategyError(f"timeframe {tf} epochs must be strictly ascending")

    # Safe initialization: record the current state, send nothing historical.
    if instrument_state is None:
        new_state = _new_instrument_state(instrument_key, alert_name, series_by_tf, now_iso)
        return EvalResult(
            state=new_state,
            signals=[],
            notes=[
                f"{instrument_key}: initialized from latest closed candles "
                f"(no historical alerts sent)"
            ],
        )

    state = copy.deepcopy(instrument_state)
    state.setdefault("trends", {})
    state.setdefault("last_processed_epoch", {})
    state.setdefault("processed_signals", [])
    state.setdefault("pending_alerts", [])
    state["alert_name"] = alert_name
    state["last_run_utc"] = now_iso

    position = state.get("position", FLAT)
    if position not in POSITIONS:
        raise StrategyError(f"invalid saved position {position!r}")

    processed = {str(item) for item in state.get("processed_signals", [])}
    pending = {
        str(item.get("id"))
        for item in state.get("pending_alerts", [])
        if isinstance(item, dict) and item.get("id")
    }

    # Collect major transitions on candles that were not processed yet.
    events: List[Dict[str, Any]] = []
    notes: List[str] = []
    for tf, series in series_by_tf.items():
        latest_epoch = series.epochs[-1]
        last_epoch = state["last_processed_epoch"].get(tf)
        if last_epoch is None:
            # Newly added timeframe: set a baseline, do not alert on old bars.
            state["trends"][tf] = series.trends[-1]
            state["last_processed_epoch"][tf] = latest_epoch
            notes.append(f"{instrument_key}: timeframe {tf} baseline set without alerts")
            continue
        for index, epoch in enumerate(series.epochs):
            if epoch <= last_epoch:
                continue
            direction = series.major[index]
            if direction == 0:
                continue
            events.append(
                {
                    "timeframe": tf,
                    "epoch": epoch,
                    "close_epoch": epoch + series.seconds,
                    "direction": direction,
                    "is_latest": epoch == latest_epoch,
                }
            )
        state["last_processed_epoch"][tf] = latest_epoch

    # Chronological order. When two timeframes close at the same instant, the
    # direction timeframe is processed first so a new direction can be used by
    # the entry timeframe right away.
    events.sort(
        key=lambda event: (
            event["close_epoch"],
            0 if event["timeframe"] == direction_tf else 1,
            event["timeframe"],
        )
    )

    signals: List[Signal] = []
    for event in events:
        tf = event["timeframe"]
        direction = event["direction"]
        state["trends"][tf] = direction

        # Exit first: an opposite major transition on the exit timeframe closes
        # the position. The same event is not used to open a reverse trade.
        if position != FLAT and tf == exit_tf:
            closes_position = (position == LONG and direction == -1) or (
                position == SHORT and direction == 1
            )
            if closes_position:
                action = "CLOSE_BUY" if position == LONG else "CLOSE_SELL"
                signal = _make_signal(
                    instrument_key,
                    alert_name,
                    action,
                    tf,
                    event["epoch"],
                    event["close_epoch"],
                )
                position = FLAT
                state["position"] = FLAT
                _consider_signal(signal, event["is_latest"], processed, pending, signals, notes)
                continue

        # Entry: only from FLAT, only on the entry timeframe, only when the
        # new major transition agrees with the direction timeframe.
        if position == FLAT and tf == entry_tf:
            direction_trend = state["trends"].get(direction_tf, 0)
            action = None
            if direction == 1 and direction_trend == 1:
                action = "BUY"
                position = LONG
            elif direction == -1 and direction_trend == -1:
                action = "SELL"
                position = SHORT
            if action is not None:
                state["position"] = position
                signal = _make_signal(
                    instrument_key,
                    alert_name,
                    action,
                    tf,
                    event["epoch"],
                    event["close_epoch"],
                )
                _consider_signal(signal, event["is_latest"], processed, pending, signals, notes)

    # Always store the latest confirmed trend, even when no new transition
    # happened during this run.
    for tf, series in series_by_tf.items():
        state["trends"][tf] = series.trends[-1]
    state["position"] = position

    return EvalResult(state=state, signals=signals, notes=notes)


def evaluate_instrument(
    instrument_key: str,
    instrument_config: Dict[str, Any],
    instrument_state: Optional[Dict[str, Any]],
    candles_by_tf: Dict[str, List[Dict[str, Any]]],
    timeframe_seconds: Dict[str, int],
    now_iso: str,
) -> EvalResult:
    """Compute the indicator on real closed candles and run the strategy."""
    direction_tf = instrument_config["direction_timeframe"]
    entry_tf = instrument_config["entry_timeframe"]
    exit_mode = instrument_config["exit_mode"]
    if exit_mode not in EXIT_MODES:
        raise StrategyError(f"exit_mode must be one of: {', '.join(EXIT_MODES)}")
    length = int(instrument_config["length"])
    band_multiplier = float(instrument_config["band_multiplier"])
    minimum = zero_lag.required_bars(length) + 2

    needed = sorted({direction_tf, entry_tf})
    series_by_tf: Dict[str, TimeframeSeries] = {}
    for tf in needed:
        candles = candles_by_tf.get(tf) or []
        if len(candles) < minimum:
            raise StrategyError(
                f"not enough closed candles for {tf}: {len(candles)} available, "
                f"at least {minimum} needed for length {length}"
            )
        if tf not in timeframe_seconds:
            raise StrategyError(f"missing candle length for timeframe {tf!r}")
        series_by_tf[tf] = series_from_candles(
            tf,
            candles,
            timeframe_seconds[tf],
            length,
            band_multiplier,
        )

    return evaluate_series(
        instrument_key=instrument_key,
        alert_name=instrument_config["alert_name"],
        instrument_state=instrument_state,
        series_by_tf=series_by_tf,
        direction_tf=direction_tf,
        entry_tf=entry_tf,
        exit_mode=exit_mode,
        now_iso=now_iso,
    )
