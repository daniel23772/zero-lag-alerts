"""Indicator tests: Pine Script semantics, bands, trends, major transitions."""

from __future__ import annotations

import math
import random

import pytest

from src import zero_lag
from src.zero_lag import atr_pine, compute, ema_pine, required_bars, rolling_highest, rma_pine, true_range


def test_ema_pine_seeds_with_first_value_not_sma():
    # alpha = 2 / (3 + 1) = 0.5
    out = ema_pine([1.0, 2.0, 3.0, 4.0], 3)
    assert out[0] == pytest.approx(1.0)
    assert out[1] == pytest.approx(1.5)
    assert out[2] == pytest.approx(2.25)
    assert out[3] == pytest.approx(3.125)


def test_ema_pine_skips_leading_na_like_pine():
    nan = float("nan")
    out = ema_pine([nan, nan, 10.0, 12.0], 3)
    assert math.isnan(out[0]) and math.isnan(out[1])
    assert out[2] == pytest.approx(10.0)
    assert out[3] == pytest.approx(11.0)


def test_true_range_first_bar_is_high_minus_low():
    tr = true_range([10.0, 12.0, 9.0], [8.0, 9.0, 7.0], [9.0, 10.0, 8.0])
    assert tr[0] == pytest.approx(2.0)          # no previous close
    assert tr[1] == pytest.approx(3.0)          # high 12 - prev close 9
    assert tr[2] == pytest.approx(3.0)          # prev close 10 - low 7 (largest gap)


def test_rma_pine_uses_sma_seed_then_wilder_smoothing():
    # length 2: alpha = 0.5, seed = SMA(1, 2) = 1.5 at index 1
    out = rma_pine([1.0, 2.0, 3.0, 4.0], 2)
    assert math.isnan(out[0])
    assert out[1] == pytest.approx(1.5)
    assert out[2] == pytest.approx(2.25)
    assert out[3] == pytest.approx(3.125)


def test_atr_pine_first_valid_value_is_at_index_length_minus_one():
    highs = [10.0] * 10
    lows = [9.0] * 10
    closes = [9.5] * 10
    atr = atr_pine(highs, lows, closes, 5)
    assert all(math.isnan(atr[i]) for i in range(4))
    assert atr[4] == pytest.approx(1.0)
    assert atr[9] == pytest.approx(1.0)


def test_rolling_highest_matches_tradingview_na_behaviour():
    nan = float("nan")
    # A value exists from index window - 1; na values are skipped and the
    # highest of the last `window` non-na values is returned.
    values = [nan, 1.0, 3.0, 2.0, nan, 5.0]
    out = rolling_highest(values, 3)
    assert math.isnan(out[0]) and math.isnan(out[1])
    assert out[2] == pytest.approx(3.0)   # {1, 3}
    assert out[3] == pytest.approx(3.0)   # {1, 3, 2}
    assert out[4] == pytest.approx(3.0)   # na skipped: {3, 2}
    assert out[5] == pytest.approx(5.0)   # last three non-na: {3, 2, 5}


def test_rolling_highest_matches_published_tradingview_outputs():
    # Expected values come from a TradingView parity test (PineTS, Oct 2026).
    x = [5.0, 3.0, 8.0, 6.0, 2.0, 9.0, 4.0, 7.0, 1.0, 6.0, 3.0, 10.0, 5.0, 2.0, 8.0, 4.0]
    nan = float("nan")

    def cell(i):
        return x[i % 16]

    gap = [nan if i % 4 in (1, 2) else cell(i) for i in range(30)]
    lead = [nan if i < 7 else cell(i) for i in range(30)]
    tv_gap = [nan, nan, nan, nan, 6.0, 6.0, 6.0, 7.0, 7.0, 7.0, 7.0, 10.0, 10.0, 10.0, 10.0, 10.0,
              10.0, 10.0, 10.0, 10.0, 6.0, 6.0, 6.0, 7.0, 7.0, 7.0, 7.0, 10.0, 10.0, 10.0]
    tv_lead = [nan, nan, nan, nan, nan, nan, nan, 7.0, 7.0, 7.0, 7.0, 10.0, 10.0, 10.0, 10.0, 10.0,
               8.0, 8.0, 8.0, 8.0, 8.0, 9.0, 9.0, 9.0, 9.0, 9.0, 7.0, 10.0, 10.0, 10.0]
    for series, expected in ((gap, tv_gap), (lead, tv_lead)):
        got = rolling_highest(series, 5)
        for i, want in enumerate(expected):
            if want != want:
                assert math.isnan(got[i]), f"index {i}"
            else:
                assert got[i] == pytest.approx(want), f"index {i}"


def reference_compute(closes, highs, lows, length, mult):
    """Straight transcription of the original Pine Script, for cross-checking."""
    n = len(closes)
    lag = int(math.floor((length - 1) / 2))

    # ta.ema(src + (src - src[lag]), length)
    alpha = 2.0 / (length + 1.0)
    zlema = [None] * n
    prev = None
    for i in range(n):
        if i < lag:
            prev = None
            continue
        adjusted = closes[i] + (closes[i] - closes[i - lag])
        prev = adjusted if prev is None else alpha * adjusted + (1.0 - alpha) * prev
        zlema[i] = prev

    # ta.tr(true) and ta.rma(..., length)
    tr = []
    for i in range(n):
        if i == 0:
            tr.append(highs[i] - lows[i])
        else:
            tr.append(
                max(
                    highs[i] - lows[i],
                    abs(highs[i] - closes[i - 1]),
                    abs(lows[i] - closes[i - 1]),
                )
            )
    atr = [None] * n
    seed = []
    prev = None
    for i, value in enumerate(tr):
        if prev is None:
            seed.append(value)
            if len(seed) == length:
                prev = sum(seed) / length
                atr[i] = prev
        else:
            prev = (prev * (length - 1) + value) / length
            atr[i] = prev

    # ta.highest(ta.atr(length), length * 3) * mult
    # TradingView ta.highest: value from index window - 1 on, na values are
    # skipped, highest of the last `window` non-na values.
    volatility = [None] * n
    seen_atr = []
    window_size = 3 * length
    for i in range(n):
        if atr[i] is not None:
            seen_atr.append(atr[i])
        if i >= window_size - 1 and seen_atr:
            volatility[i] = max(seen_atr[-window_size:]) * mult

    trend = [0] * n
    major = [0] * n
    state = 0
    for i in range(n):
        previous = state
        if i > 0 and zlema[i] is not None and volatility[i] is not None and zlema[i - 1] is not None and volatility[i - 1] is not None:
            upper_now = zlema[i] + volatility[i]
            upper_prev = zlema[i - 1] + volatility[i - 1]
            lower_now = zlema[i] - volatility[i]
            lower_prev = zlema[i - 1] - volatility[i - 1]
            if closes[i] > upper_now and closes[i - 1] <= upper_prev:
                state = 1
            if closes[i] < lower_now and closes[i - 1] >= lower_prev:
                state = -1
        trend[i] = state
        if i > 0:
            if state > 0 and previous <= 0:
                major[i] = 1
            elif state < 0 and previous >= 0:
                major[i] = -1
    return zlema, atr, volatility, trend, major


def make_random_series(n=160, seed=11):
    rng = random.Random(seed)
    closes, highs, lows = [], [], []
    price = 100.0
    direction = 1
    for i in range(n):
        if i and i % 25 == 0:
            # A large reversal breakout every 25 bars makes both trend directions occur.
            direction *= -1
            price *= 1.0 + 0.22 * direction
        else:
            price *= 1.0 + direction * rng.uniform(0.001, 0.006)
        close = round(price, 4)
        high = round(close * (1 + rng.uniform(0.001, 0.004)), 4)
        low = round(close * (1 - rng.uniform(0.001, 0.004)), 4)
        closes.append(close)
        highs.append(high)
        lows.append(low)
    return closes, highs, lows


def test_compute_matches_straight_pine_transcription():
    closes, highs, lows = make_random_series()
    length, mult = 5, 1.2
    result = compute(closes, highs, lows, length, mult)
    zlema, atr, volatility, trend, major = reference_compute(closes, highs, lows, length, mult)
    for i in range(len(closes)):
        if zlema[i] is None:
            assert math.isnan(result.zlema[i])
        else:
            assert result.zlema[i] == pytest.approx(zlema[i])
        if atr[i] is None:
            assert math.isnan(result.atr[i])
        else:
            assert result.atr[i] == pytest.approx(atr[i])
        if volatility[i] is None:
            assert math.isnan(result.volatility[i])
            assert math.isnan(result.upper[i])
            assert math.isnan(result.lower[i])
        else:
            assert result.volatility[i] == pytest.approx(volatility[i])
            assert result.upper[i] == pytest.approx(zlema[i] + volatility[i])
            assert result.lower[i] == pytest.approx(zlema[i] - volatility[i])
    assert result.trend == trend
    assert result.major == major
    assert any(v == 1 for v in result.major)
    assert any(v == -1 for v in result.major)


def test_bands_are_na_until_warmup_and_start_neutral():
    closes = [100.0] * 40
    highs = [100.5] * 40
    lows = [99.5] * 40
    length = 5
    result = compute(closes, highs, lows, length, 1.2)
    # ATR valid from index 4; ta.highest(., 15) is valid from index 3*5 - 1 = 14.
    assert all(math.isnan(result.upper[i]) for i in range(14))
    assert result.upper[14] == pytest.approx(101.2)
    assert result.lower[14] == pytest.approx(98.8)
    assert result.trend[0] == 0
    assert result.major[0] == 0
    # Flat market never crosses a band.
    assert result.trend == [0] * 40
    assert result.major == [0] * 40


def test_required_bars_matches_warmup():
    assert required_bars(70) == 211  # fits in Deriv's 259 gold daily candles
    for length in (1, 5, 70):
        closes = [100.0] * required_bars(length)
        highs = [100.5] * len(closes)
        lows = [99.5] * len(closes)
        result = compute(closes, highs, lows, length, 1.2)
        assert not math.isnan(result.upper[-1])
        assert not math.isnan(result.lower[-1])


def test_flat_market_with_length_70_has_no_signal_until_enough_bars():
    closes = [100.0] * 209  # bands are still na before bar index 3*70 - 1 = 209
    highs = [100.5] * 209
    lows = [99.5] * 209
    result = compute(closes, highs, lows, 70, 1.2)
    assert all(math.isnan(v) for v in result.upper)
    assert result.major == [0] * 209
    # The first transition can happen at bar index 3*70 = 210 (211 bars total).
    closes = [100.0] * 210 + [130.0, 130.0]
    highs = [c + 0.5 for c in closes]
    lows = [c - 0.5 for c in closes]
    result = compute(closes, highs, lows, 70, 1.2)
    assert not math.isnan(result.upper[209])
    assert result.major[209] == 0  # no previous valid band at index 208
    assert result.major[210] == 1
    assert result.major[0] == 0
    assert result.trend[208] == 0 and result.trend[210] == 1


def test_trend_persistence_and_major_transitions():
    length = 5
    closes = [100.0] * 25 + [130.0] + [100.0] * 5 + [40.0] * 4
    highs = [c + 0.2 for c in closes]
    lows = [c - 0.2 for c in closes]
    result = compute(closes, highs, lows, length, 1.2)

    bullish = result.bullish_major_indices()
    bearish = result.bearish_major_indices()
    assert bullish == [25]
    assert bearish == [31]
    # Trend holds through the pullback between the two transitions.
    assert result.trend[24] == 0
    assert result.trend[25] == 1
    assert result.trend[26:31] == [1, 1, 1, 1, 1]
    assert result.trend[31] == -1
    assert result.trend[31:] == [-1, -1, -1, -1]


def test_direct_flip_from_bullish_to_bearish_is_one_bearish_major():
    closes = [100.0] * 25 + [140.0] + [40.0] + [40.0] * 3
    highs = [c + 0.2 for c in closes]
    lows = [c - 0.2 for c in closes]
    result = compute(closes, highs, lows, 5, 1.2)
    assert result.bullish_major_indices() == [25]
    assert result.bearish_major_indices() == [26]
    assert result.trend[26] == -1


def test_continuation_markers_are_not_major_transitions():
    closes, highs, lows = make_random_series(n=200, seed=5)
    result = compute(closes, highs, lows, 5, 1.2)
    # Any bar where close crosses the ZLEMA while the trend did not change is a
    # continuation signal in the original script. It must not be a major event.
    for i in range(1, len(closes)):
        crossed_zlema = (
            not math.isnan(result.zlema[i])
            and not math.isnan(result.zlema[i - 1])
            and (
                (closes[i] > result.zlema[i] and closes[i - 1] <= result.zlema[i - 1])
                or (closes[i] < result.zlema[i] and closes[i - 1] >= result.zlema[i - 1])
            )
        )
        if crossed_zlema and result.trend[i] == result.trend[i - 1]:
            assert result.major[i] == 0


def test_compute_rejects_bad_input():
    with pytest.raises(zero_lag.IndicatorError):
        compute([1.0], [1.0], [1.0], 0, 1.2)
    with pytest.raises(zero_lag.IndicatorError):
        compute([1.0], [1.0], [1.0], 5, 0)
    with pytest.raises(zero_lag.IndicatorError):
        compute([1.0, 2.0], [1.0], [1.0], 5, 1.2)
    with pytest.raises(zero_lag.IndicatorError):
        compute([], [], [], 5, 1.2)
