"""Strategy tests: scenarios A-G from the brief, both exit modes, re-entry."""

from __future__ import annotations

import pytest

from src import alerts, market
from src.strategy import TimeframeSeries, evaluate_series

BASE = 1_699_920_000  # 2023-11-14 00:00 UTC, aligned to both 1D and 4H
NOW = "2026-12-19T00:00:00Z"


class TfFeed:
    """Builds a controlled trend/major series for one timeframe."""

    def __init__(self, timeframe: str):
        self.timeframe = timeframe
        self.seconds = market.timeframe_seconds(timeframe)
        self._next = BASE
        self._trend = 0
        self.epochs = []
        self.trends = []
        self.major = []

    def add(self, trend=None, major=0):
        if trend is None:
            trend = self._trend
        epoch = self._next
        self._next += self.seconds
        self._trend = trend
        self.epochs.append(epoch)
        self.trends.append(trend)
        self.major.append(major)
        return epoch

    def snapshot(self):
        return TimeframeSeries(
            self.timeframe,
            list(self.epochs),
            list(self.trends),
            list(self.major),
            self.seconds,
        )


def evaluate(daily, four_hour, state, exit_mode="entry_timeframe"):
    series = {daily.timeframe: daily.snapshot(), four_hour.timeframe: four_hour.snapshot()}
    return evaluate_series("gold", "XAUUSD", state, series, "1D", "4H", exit_mode, NOW)


def deliver(state, result):
    for signal in result.signals:
        entry = alerts.enqueue_alert(state, signal, NOW)
        alerts.mark_delivered(state, entry["id"], NOW)
    return state


def baseline(daily_trend=-1):
    """First run: daily trend already set, 4H neutral. No alerts may be sent."""
    daily = TfFeed("1D")
    four_hour = TfFeed("4H")
    for _ in range(2):
        daily.add()
    daily.add(trend=daily_trend, major=daily_trend)
    for _ in range(2):
        four_hour.add()
    result = evaluate(daily, four_hour, None)
    assert result.signals == []
    assert result.state["position"] == "FLAT"
    assert result.state["trends"] == {"1D": daily_trend, "4H": 0}
    assert result.state["last_processed_epoch"]["1D"] == daily.epochs[-1]
    assert result.state["last_processed_epoch"]["4H"] == four_hour.epochs[-1]
    return daily, four_hour, result.state


def test_scenario_a_bearish_direction_gives_sell():
    daily, four_hour, state = baseline(-1)
    epoch = four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, state)
    assert len(result.signals) == 1
    signal = result.signals[0]
    assert signal.action == "SELL"
    assert signal.timeframe == "4H"
    assert signal.direction == "BEARISH"
    assert signal.candle_epoch == epoch
    assert signal.signal_id == f"gold:4H:{epoch}:SELL"
    assert result.state["position"] == "SHORT"


def test_bullish_4h_signal_cannot_open_buy_when_daily_is_bearish():
    daily, four_hour, state = baseline(-1)
    four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, state)
    assert result.signals == []
    assert result.state["position"] == "FLAT"


def test_scenario_b_entry_timeframe_exit_closes_and_never_reverses():
    daily, four_hour, state = baseline(-1)
    epoch = four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, state)
    deliver(result.state, result)
    assert result.state["position"] == "SHORT"

    # Opposite 4H transition closes the SELL. Daily is still bearish, so no BUY.
    close_epoch = four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, result.state)
    assert [s.action for s in result.signals] == ["CLOSE_SELL"]
    assert result.signals[0].timeframe == "4H"
    assert result.signals[0].direction == "BULLISH"
    assert result.signals[0].candle_epoch == close_epoch
    assert result.state["position"] == "FLAT"
    deliver(result.state, result)

    # Re-entry (scenario C): another major bearish 4H transition while daily is bearish.
    reentry_epoch = four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, result.state)
    assert [s.action for s in result.signals] == ["SELL"]
    assert result.signals[0].candle_epoch == reentry_epoch
    assert result.state["position"] == "SHORT"


def test_scenario_d_direction_timeframe_exit():
    daily, four_hour, state = baseline(-1)
    four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, state, exit_mode="direction_timeframe")
    assert [s.action for s in result.signals] == ["SELL"]
    deliver(result.state, result)
    assert result.state["position"] == "SHORT"

    # 4H turns bullish: ignored under the Daily exit mode.
    four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, result.state, exit_mode="direction_timeframe")
    assert result.signals == []
    assert result.state["position"] == "SHORT"
    assert result.state["trends"]["4H"] == 1

    # Another bearish 4H signal while the position is still open does nothing.
    four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, result.state, exit_mode="direction_timeframe")
    assert result.signals == []
    assert result.state["position"] == "SHORT"

    # Daily turns bullish: closes the SELL, does not open BUY by itself.
    daily_epoch = daily.add(trend=1, major=1)
    result = evaluate(daily, four_hour, result.state, exit_mode="direction_timeframe")
    assert [s.action for s in result.signals] == ["CLOSE_SELL"]
    signal = result.signals[0]
    assert signal.timeframe == "1D"
    assert signal.direction == "BULLISH"
    assert signal.candle_epoch == daily_epoch
    assert "Daily major bullish transition" in alerts.format_signal(signal)
    assert result.state["position"] == "FLAT"
    deliver(result.state, result)

    # 4H bearish transition with a bullish daily: no SELL.
    four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, result.state, exit_mode="direction_timeframe")
    assert result.signals == []
    # 4H realigns bullish: BUY.
    four_hour.add(trend=-1)  # hold bar
    four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, result.state, exit_mode="direction_timeframe")
    assert [s.action for s in result.signals] == ["BUY"]
    assert result.signals[0].timeframe == "4H"
    assert result.signals[0].direction == "BULLISH"
    assert result.state["position"] == "LONG"


def test_scenario_e_bullish_direction_reverse_scenarios():
    daily, four_hour, state = baseline(1)
    four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, state)
    assert [s.action for s in result.signals] == ["BUY"]
    assert result.state["position"] == "LONG"
    deliver(result.state, result)

    four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, result.state)
    assert [s.action for s in result.signals] == ["CLOSE_BUY"]
    assert result.signals[0].direction == "BEARISH"
    assert result.state["position"] == "FLAT"
    deliver(result.state, result)

    # 4H realigns bullish: BUY.
    four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, result.state)
    assert [s.action for s in result.signals] == ["BUY"]
    deliver(result.state, result)
    assert result.state["position"] == "LONG"

    four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, result.state)
    assert [s.action for s in result.signals] == ["CLOSE_BUY"]
    assert result.state["position"] == "FLAT"


def test_daily_flip_holds_entry_mode_position_until_configured_exit():
    daily, four_hour, state = baseline(-1)
    four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, state)
    deliver(result.state, result)
    assert result.state["position"] == "SHORT"

    # Daily turns bullish while SHORT is open under entry_timeframe exit mode.
    daily.add(trend=1, major=1)
    result = evaluate(daily, four_hour, result.state)
    assert result.signals == []  # exit mode is not silently overridden
    assert result.state["position"] == "SHORT"
    assert result.state["trends"]["1D"] == 1

    # 4H bullish transition closes the SHORT and must NOT open a BUY on the same candle.
    four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, result.state)
    assert [s.action for s in result.signals] == ["CLOSE_SELL"]
    assert result.state["position"] == "FLAT"
    deliver(result.state, result)

    # Next 4H bearish major against a bullish daily: no SELL.
    four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, result.state)
    assert result.signals == []
    assert result.state["position"] == "FLAT"

    # A later 4H bullish major opens a BUY.
    four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, result.state)
    assert [s.action for s in result.signals] == ["BUY"]
    assert result.state["position"] == "LONG"


def test_direction_timeframe_same_close_time_closes_then_opens_on_new_direction():
    daily, four_hour, state = baseline(-1)
    four_hour.add(trend=-1, major=-1)
    result = evaluate(daily, four_hour, state, exit_mode="direction_timeframe")
    assert [s.action for s in result.signals] == ["SELL"]
    deliver(result.state, result)

    # Daily bar at BASE + 3 days closes at BASE + 4 days.
    # The 4H bar with open BASE + 3d20h (index 23) closes at the same instant.
    while len(four_hour.epochs) < 23:
        four_hour.add(trend=-1)
    assert four_hour._next + four_hour.seconds == BASE + 4 * 86400
    four_hour.add(trend=1, major=1)
    daily.add(trend=1, major=1)

    result = evaluate(daily, four_hour, result.state, exit_mode="direction_timeframe")
    actions = [(s.action, s.timeframe) for s in result.signals]
    # Daily direction is processed first at the shared close time, so the close
    # happens before the new BUY is opened.
    assert actions == [("CLOSE_SELL", "1D"), ("BUY", "4H")]
    assert result.state["position"] == "LONG"


def test_scenario_f_duplicate_prevention():
    import copy

    daily, four_hour, state = baseline(-1)
    four_hour.add(trend=-1, major=-1)
    first = evaluate(daily, four_hour, state)
    assert [s.action for s in first.signals] == ["SELL"]

    # Before delivery, the signal sits in the pending queue (as in a failed send).
    entry = alerts.enqueue_alert(first.state, first.signals[0], NOW)
    assert entry["id"] == first.signals[0].signal_id

    # Same candle data again: no new event, no duplicate.
    second = evaluate(daily, four_hour, first.state)
    assert second.signals == []

    # Guard: if the candle cursor were rewound while the alert is pending and no
    # position was recorded, the pending id still blocks a duplicate.
    guarded = copy.deepcopy(first.state)
    guarded["position"] = "FLAT"
    guarded["last_processed_epoch"]["4H"] = four_hour.epochs[-2]
    third = evaluate(daily, four_hour, guarded)
    assert third.signals == []
    assert any("duplicate" in note for note in third.notes)

    # After delivery, the processed list also blocks a duplicate.
    alerts.mark_delivered(first.state, entry["id"], NOW)
    guarded_delivered = copy.deepcopy(first.state)
    guarded_delivered["position"] = "FLAT"
    guarded_delivered["last_processed_epoch"]["4H"] = four_hour.epochs[-2]
    fourth = evaluate(daily, four_hour, guarded_delivered)
    assert fourth.signals == []
    assert any("duplicate" in note for note in fourth.notes)


def test_scenario_g_missed_runs_recover_state_without_stale_alerts():
    daily, four_hour, state = baseline(-1)
    first_epoch = four_hour.add(trend=-1, major=-1)   # missed SELL
    four_hour.add()                                    # hold
    second_epoch = four_hour.add(trend=1, major=1)     # missed CLOSE SELL
    four_hour.add()                                    # hold
    latest_epoch = four_hour.add(trend=-1, major=-1)   # latest closed candle: SELL

    result = evaluate(daily, four_hour, state)
    assert [s.action for s in result.signals] == ["SELL"]
    assert result.signals[0].candle_epoch == latest_epoch
    assert result.state["position"] == "SHORT"
    assert result.state["last_processed_epoch"]["4H"] == latest_epoch
    assert any("stale" in note for note in result.notes)
    assert all(s.candle_epoch not in (first_epoch, second_epoch) for s in result.signals)

    # Running again without new candles sends nothing.
    again = evaluate(daily, four_hour, result.state)
    assert again.signals == []


def test_initialization_sends_no_historical_alerts_even_with_open_history():
    daily = TfFeed("1D")
    four_hour = TfFeed("4H")
    daily.add(trend=1, major=1)
    daily.add(trend=-1, major=-1)
    four_hour.add(trend=-1, major=-1)
    four_hour.add(trend=1, major=1)
    result = evaluate(daily, four_hour, None)
    assert result.signals == []
    assert result.state["position"] == "FLAT"
    assert result.state["trends"] == {"1D": -1, "4H": 1}


def test_invalid_exit_mode_and_bad_series_are_rejected():
    daily, four_hour, state = baseline(-1)
    with pytest.raises(Exception):
        evaluate(daily, four_hour, state, exit_mode="daily_close")
    series = {
        "1D": TimeframeSeries("1D", [BASE, BASE], [0, 0], [0, 0], 86400),
        "4H": TimeframeSeries("4H", [BASE], [0], [0], 14400),
    }
    with pytest.raises(Exception):
        evaluate_series("gold", "XAUUSD", None, series, "1D", "4H", "entry_timeframe", NOW)
