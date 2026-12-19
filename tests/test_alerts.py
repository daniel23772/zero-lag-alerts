"""Alert formatting and delivery-bookkeeping tests."""

from __future__ import annotations

import pytest

from src import alerts
from src.alerts import (
    AlertError,
    Signal,
    enqueue_alert,
    format_signal,
    mark_delivered,
    pending_ids,
    processed_ids,
    timeframe_label,
    trim_processed,
)

NOW = "2026-12-19T09:00:00Z"
FOUR_H_OPEN = 1797638400   # 2026-12-19 00:00 UTC
FOUR_H_CLOSE = 1797652800  # 2026-12-19 04:00 UTC
DAILY_OPEN = 1797541200    # 2026-12-18 00:00 UTC
DAILY_CLOSE = 1797627600   # 2026-12-19 00:00 UTC -> recomputed below


def daily_times():
    import datetime as dt

    close_epoch = 1797638400  # 2026-12-19 00:00 UTC
    open_epoch = close_epoch - 86400
    return open_epoch, close_epoch


def test_buy_message_format():
    signal = Signal(
        instrument="gold",
        alert_name="XAUUSD",
        timeframe="4H",
        candle_epoch=FOUR_H_OPEN,
        close_epoch=FOUR_H_CLOSE,
        action="BUY",
        direction="BULLISH",
    )
    assert format_signal(signal) == (
        "XAUUSD | 4H\n"
        "ZERO LAG MAJOR TREND\n\n"
        "BUY\n\n"
        "Direction: BULLISH\n"
        "Entry Signal: CONFIRMED\n"
        "Candle closed: 2026-12-19 04:00 UTC"
    )


def test_sell_message_format():
    signal = Signal("gold", "XAUUSD", "4H", FOUR_H_OPEN, FOUR_H_CLOSE, "SELL", "BEARISH")
    text = format_signal(signal)
    assert "SELL\n\nDirection: BEARISH\nEntry Signal: CONFIRMED" in text
    assert "CONTINUATION" not in text.upper()


def test_close_sell_message_uses_4h_reason_for_entry_timeframe_exit():
    signal = Signal("gold", "XAUUSD", "4H", FOUR_H_OPEN, FOUR_H_CLOSE, "CLOSE_SELL", "BULLISH")
    assert format_signal(signal) == (
        "XAUUSD | 4H\n"
        "ZERO LAG MAJOR TREND\n\n"
        "CLOSE SELL\n\n"
        "Reason: 4H major bullish transition\n"
        "Candle closed: 2026-12-19 04:00 UTC"
    )


def test_close_sell_message_uses_daily_reason_for_direction_timeframe_exit():
    open_epoch, close_epoch = daily_times()
    signal = Signal("bitcoin", "BTCUSD", "1D", open_epoch, close_epoch, "CLOSE_SELL", "BULLISH")
    assert format_signal(signal) == (
        "BTCUSD | 1D\n"
        "ZERO LAG MAJOR TREND\n\n"
        "CLOSE SELL\n\n"
        "Reason: Daily major bullish transition\n"
        "Candle closed: 2026-12-19 00:00 UTC"
    )


def test_close_buy_message_reason_is_bearish():
    signal = Signal("gold", "XAUUSD", "4H", FOUR_H_OPEN, FOUR_H_CLOSE, "CLOSE_BUY", "BEARISH")
    text = format_signal(signal)
    assert "CLOSE BUY" in text
    assert "Reason: 4H major bearish transition" in text


def test_timeframe_label():
    assert timeframe_label("1D") == "Daily"
    assert timeframe_label("4H") == "4H"
    assert timeframe_label("1H") == "1H"


def test_signal_ids_are_unique_per_instrument_timeframe_candle_and_action():
    base = dict(instrument="gold", alert_name="XAUUSD", timeframe="4H",
                candle_epoch=FOUR_H_OPEN, close_epoch=FOUR_H_CLOSE, direction="BEARISH")
    a = Signal(action="SELL", **base)
    b = Signal(action="SELL", **{**base, "instrument": "bitcoin", "alert_name": "BTCUSD"})
    c = Signal(action="SELL", **{**base, "candle_epoch": FOUR_H_OPEN + 14400})
    d = Signal(action="CLOSE_SELL", **{**base, "direction": "BULLISH"})
    e = Signal(action="SELL", **{**base, "timeframe": "1D"})
    ids = {s.signal_id for s in (a, b, c, d, e)}
    assert len(ids) == 5


def test_format_rejects_unknown_action_or_direction():
    with pytest.raises(AlertError):
        format_signal(Signal("gold", "XAUUSD", "4H", 1, 2, "CONTINUATION", "BULLISH"))
    with pytest.raises(AlertError):
        format_signal(Signal("gold", "XAUUSD", "4H", 1, 2, "BUY", "SIDEWAYS"))


def test_enqueue_twice_keeps_one_pending_entry():
    state = {"pending_alerts": [], "processed_signals": []}
    signal = Signal("gold", "XAUUSD", "4H", FOUR_H_OPEN, FOUR_H_CLOSE, "SELL", "BEARISH")
    first = enqueue_alert(state, signal, NOW)
    second = enqueue_alert(state, signal, NOW)
    assert first is second
    assert len(state["pending_alerts"]) == 1
    assert pending_ids(state) == {signal.signal_id}
    assert processed_ids(state) == set()


def test_mark_delivered_moves_pending_to_processed_and_sets_last_signal():
    state = {"pending_alerts": [], "processed_signals": []}
    signal = Signal("gold", "XAUUSD", "4H", FOUR_H_OPEN, FOUR_H_CLOSE, "BUY", "BULLISH")
    entry = enqueue_alert(state, signal, NOW)
    mark_delivered(state, entry["id"], "2026-12-19T09:00:05Z")
    assert state["pending_alerts"] == []
    assert processed_ids(state) == {signal.signal_id}
    assert state["last_signal"]["id"] == signal.signal_id
    assert state["last_signal"]["sent_at_utc"] == "2026-12-19T09:00:05Z"
    # Enqueueing an already delivered signal is an error, not a second alert.
    with pytest.raises(AlertError):
        enqueue_alert(state, signal, NOW)


def test_mark_delivered_is_idempotent_and_preserves_other_pending():
    state = {"pending_alerts": [], "processed_signals": []}
    one = Signal("gold", "XAUUSD", "4H", FOUR_H_OPEN, FOUR_H_CLOSE, "SELL", "BEARISH")
    two = Signal("bitcoin", "BTCUSD", "1D", FOUR_H_OPEN, FOUR_H_CLOSE, "BUY", "BULLISH")
    entry_one = enqueue_alert(state, one, NOW)
    entry_two = enqueue_alert(state, two, NOW)
    mark_delivered(state, entry_one["id"], NOW)
    mark_delivered(state, entry_one["id"], NOW)
    assert state["processed_signals"].count(entry_one["id"]) == 1
    assert pending_ids(state) == {entry_two["id"]}
    mark_delivered(state, entry_two["id"], NOW)
    assert state["pending_alerts"] == []
    assert len(state["processed_signals"]) == 2


def test_trim_processed_keeps_newest_entries():
    state = {"processed_signals": [f"id-{i}" for i in range(10)]}
    trim_processed(state, 3)
    assert state["processed_signals"] == ["id-7", "id-8", "id-9"]
    with pytest.raises(AlertError):
        trim_processed(state, 0)
