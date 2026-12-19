"""Zero Lag Trend Signals (MTF) calculations - original AlgoAlpha logic.

Reference: Pine Script v5 "Zero Lag Trend Signals (MTF) [AlgoAlpha]"
(TradingView script tHK4O1Fi, Mozilla Public License 2.0).

Original major-trend part of the script:

    lag = math.floor((length - 1) / 2)
    zlema = ta.ema(src + (src - src[lag]), length)
    volatility = ta.highest(ta.atr(length), length * 3) * mult
    var trend = 0
    if ta.crossover(close, zlema + volatility)
        trend := 1
    if ta.crossunder(close, zlema - volatility)
        trend := -1

Major trend alerts in the original script:

    ta.crossover(trend, 0)  -> bullish major transition
    ta.crossunder(trend, 0) -> bearish major transition

The small "Entry" markers of the original script (close crossing the ZLEMA
while the trend is unchanged) are continuation signals. They are left out on
purpose: this system uses major trend transitions only.

This module uses pure Python so the calculations can be checked line by line
against the Pine Script functions ta.ema, ta.atr, ta.highest, ta.crossover and
ta.crossunder.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import floor, isnan, nan
from typing import List

# Warm-up, following TradingView exactly:
#   * ta.atr(length) is na before bar index length - 1 (the RMA seed is an SMA
#     of `length` true-range values).
#   * ta.highest(atr, length * 3) skips na values and has a value from bar
#     index 3 * length - 1 onward (this was checked against published
#     TradingView outputs). With leading na ATR values, it first returns the
#     highest of the ATR values available so far.
#   * ta.crossover needs the previous bar's band, so the first major transition
#     can happen on bar index 3 * length, which needs 3 * length + 1 bars.
MIN_BARS_PER_LENGTH = 3


class IndicatorError(ValueError):
    """Raised when the input candles or settings are not valid."""


def required_bars(length: int) -> int:
    """Minimum number of bars needed before a major transition can exist."""
    return MIN_BARS_PER_LENGTH * int(length) + 1


def ema_pine(values: List[float], length: int) -> List[float]:
    """Pine Script ta.ema: alpha = 2 / (length + 1), first value seeds the EMA.

    Pine does not seed ta.ema with an SMA. The first non-na source value is the
    first EMA value. A leading na slice (here from close[lag]) is skipped.
    """
    if length < 1:
        raise IndicatorError("length must be at least 1")
    alpha = 2.0 / (length + 1.0)
    out = [nan] * len(values)
    prev = nan
    started = False
    for i, value in enumerate(values):
        if value is None or isnan(value):
            # In Pine the running sum becomes na and is re-seeded by the next
            # non-na source value.
            prev = nan
            started = False
            continue
        if not started:
            prev = value
            started = True
        else:
            prev = alpha * value + (1.0 - alpha) * prev
        out[i] = prev
    return out


def true_range(highs: List[float], lows: List[float], closes: List[float]) -> List[float]:
    """Pine Script ta.tr(true): true range with a handl_na fallback.

    On the first bar (no previous close) ta.tr(true) returns high - low.
    """
    n = len(closes)
    if len(highs) != n or len(lows) != n:
        raise IndicatorError("high, low and close must have the same length")
    out = [nan] * n
    for i in range(n):
        if i == 0:
            out[i] = highs[i] - lows[i]
        else:
            prev_close = closes[i - 1]
            out[i] = max(
                highs[i] - lows[i],
                abs(highs[i] - prev_close),
                abs(lows[i] - prev_close),
            )
    return out


def rma_pine(values: List[float], length: int) -> List[float]:
    """Pine Script ta.rma: Wilder smoothing, seeded with an SMA.

    The first value is the SMA of the first `length` values. Later values use
    alpha = 1 / length. ta.atr(length) is ta.rma(ta.tr(true), length).
    """
    if length < 1:
        raise IndicatorError("length must be at least 1")
    n = len(values)
    out = [nan] * n
    alpha = 1.0 / length
    prev = nan
    window: List[float] = []
    for i, value in enumerate(values):
        if value is None or isnan(value):
            prev = nan
            window = []
            continue
        if isnan(prev):
            window.append(value)
            if len(window) == length:
                prev = sum(window) / length
                out[i] = prev
        else:
            prev = alpha * value + (1.0 - alpha) * prev
            out[i] = prev
    return out


def atr_pine(highs: List[float], lows: List[float], closes: List[float], length: int) -> List[float]:
    """Pine Script ta.atr(length)."""
    return rma_pine(true_range(highs, lows, closes), length)


def rolling_highest(values: List[float], window: int) -> List[float]:
    """Pine Script ta.highest(values, window): rolling maximum.

    TradingView behaviour (checked against published TradingView outputs):
    * A value exists from bar index `window - 1` onward.
    * na values in the source are skipped; the result is the highest of the
      last `window` non-na values seen so far.
    """
    if window < 1:
        raise IndicatorError("window must be at least 1")
    out = [nan] * len(values)
    seen: List[float] = []
    for i, value in enumerate(values):
        if value is not None and not isnan(value):
            seen.append(value)
        if i >= window - 1 and seen:
            out[i] = max(seen[-window:])
    return out


@dataclass
class ZeroLagResult:
    """Indicator output. One entry per candle, in candle order."""

    length: int
    band_multiplier: float
    zlema: List[float]
    atr: List[float]
    volatility: List[float]
    upper: List[float]
    lower: List[float]
    trend: List[int]
    major: List[int]  # 1 = bullish major transition, -1 = bearish, 0 = none

    def bullish_major_indices(self) -> List[int]:
        return [i for i, value in enumerate(self.major) if value > 0]

    def bearish_major_indices(self) -> List[int]:
        return [i for i, value in enumerate(self.major) if value < 0]


def compute(
    closes: List[float],
    highs: List[float],
    lows: List[float],
    length: int = 70,
    band_multiplier: float = 1.2,
) -> ZeroLagResult:
    """Run the original AlgoAlpha Zero Lag Trend Signals calculation."""
    try:
        length = int(length)
    except (TypeError, ValueError) as exc:
        raise IndicatorError("length must be an integer") from exc
    if length < 1:
        raise IndicatorError("length must be at least 1")
    try:
        band_multiplier = float(band_multiplier)
    except (TypeError, ValueError) as exc:
        raise IndicatorError("band_multiplier must be a number") from exc
    if not band_multiplier > 0 or isnan(band_multiplier):
        raise IndicatorError("band_multiplier must be greater than 0")

    n = len(closes)
    if n == 0:
        raise IndicatorError("no candles given")
    if len(highs) != n or len(lows) != n:
        raise IndicatorError("high, low and close must have the same length")
    for series in (closes, highs, lows):
        if any(v is None or isnan(v) for v in series):
            raise IndicatorError("candle data contains missing values")

    lag = floor((length - 1) / 2)  # math.floor((length - 1) / 2)

    # zlema = ta.ema(src + (src - src[lag]), length)
    adjusted = [nan] * n
    for i in range(lag, n):
        adjusted[i] = closes[i] + (closes[i] - closes[i - lag])
    zlema = ema_pine(adjusted, length)

    # volatility = ta.highest(ta.atr(length), length * 3) * mult
    atr = atr_pine(highs, lows, closes, length)
    raw_volatility = rolling_highest(atr, length * 3)
    volatility = [nan if isnan(v) else v * band_multiplier for v in raw_volatility]

    upper = [nan] * n
    lower = [nan] * n
    for i in range(n):
        if not isnan(zlema[i]) and not isnan(volatility[i]):
            upper[i] = zlema[i] + volatility[i]
            lower[i] = zlema[i] - volatility[i]

    # var trend = 0
    # if ta.crossover(close, zlema + volatility): trend := 1
    # if ta.crossunder(close, zlema - volatility): trend := -1
    trend = [0] * n
    major = [0] * n
    state = 0
    for i in range(n):
        previous_state = state
        if i > 0:
            if (
                not isnan(upper[i])
                and not isnan(upper[i - 1])
                and closes[i] > upper[i]
                and closes[i - 1] <= upper[i - 1]
            ):
                state = 1
            if (
                not isnan(lower[i])
                and not isnan(lower[i - 1])
                and closes[i] < lower[i]
                and closes[i - 1] >= lower[i - 1]
            ):
                state = -1
        trend[i] = state
        # ta.crossover(trend, 0) / ta.crossunder(trend, 0)
        if i > 0 and state != previous_state:
            if state == 1 and previous_state <= 0:
                major[i] = 1
            elif state == -1 and previous_state >= 0:
                major[i] = -1

    return ZeroLagResult(
        length=length,
        band_multiplier=band_multiplier,
        zlema=zlema,
        atr=atr,
        volatility=volatility,
        upper=upper,
        lower=lower,
        trend=trend,
        major=major,
    )
