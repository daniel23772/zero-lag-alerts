"""Market-data helpers: timeframes, symbol discovery and candle validation."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import zero_lag


class MarketDataError(Exception):
    """Raised when market data is missing or not valid."""


class SymbolDiscoveryError(MarketDataError):
    """Raised when Gold or Bitcoin cannot be found in Deriv's symbol list."""


class InsufficientHistoryError(MarketDataError):
    """Raised when there are not enough closed candles for indicator warm-up."""


# Deriv ticks_history granularity values (seconds).
TIMEFRAMES: Dict[str, int] = {
    "1m": 60,
    "2m": 120,
    "3m": 180,
    "5m": 300,
    "10m": 600,
    "15m": 900,
    "20m": 1200,
    "30m": 1800,
    "1H": 3600,
    "2H": 7200,
    "4H": 14400,
    "8H": 28800,
    "1D": 86400,
}

AUTO_DISCOVER = "AUTO_DISCOVER"

# Discovery rules. The preferred symbols are used when Deriv offers them.
# The keyword rule is the fallback, so a symbol rename does not break the app.
DISCOVERY: Dict[str, Dict[str, Any]] = {
    "gold": {
        "terms": ("gold", "xau"),
        "market": "commodities",
        "preferred": ("frxXAUUSD",),
        "need_usd": True,
    },
    "bitcoin": {
        "terms": ("btc", "bitcoin"),
        "market": "cryptocurrency",
        "preferred": ("cryBTCUSD",),
        "need_usd": True,
    },
}


def canonical_timeframe(timeframe: str) -> str:
    """Return the canonical timeframe name, e.g. '4h' -> '4H'."""
    if not isinstance(timeframe, str):
        raise MarketDataError(f"timeframe must be text, got {timeframe!r}")
    wanted = timeframe.strip().lower()
    for name in TIMEFRAMES:
        if name.lower() == wanted:
            return name
    supported = ", ".join(TIMEFRAMES)
    raise MarketDataError(f"unsupported timeframe {timeframe!r}. Supported: {supported}")


def timeframe_seconds(timeframe: str) -> int:
    return TIMEFRAMES[canonical_timeframe(timeframe)]


def warmup_bars(length: int) -> int:
    """Closed candles needed before the indicator can produce a signal."""
    return zero_lag.required_bars(length) + 2


def fetch_count(length: int) -> int:
    """How many candles to ask Deriv for (warm-up plus recovery room)."""
    # Deriv returns fewer candles than asked for on some symbols (about 70-75%
    # of `count` for gold 4H), so ask for headroom above the warm-up need.
    needed = max(4 * int(length) + 150, 500)
    required = warmup_bars(length)
    return min(max(needed, required + 20), 3000)


def _row_symbol(row: Dict[str, Any]) -> str:
    return str(row.get("underlying_symbol") or row.get("symbol") or "").strip()


def _row_name(row: Dict[str, Any]) -> str:
    return str(row.get("underlying_symbol_name") or row.get("display_name") or "").strip()


def discover_symbol(instrument: str, active_symbols: List[Dict[str, Any]]) -> str:
    """Find the Deriv symbol for Gold or Bitcoin in an active_symbols list."""
    spec = DISCOVERY.get(instrument)
    if spec is None:
        raise SymbolDiscoveryError(f"no symbol discovery rule for instrument {instrument!r}")
    rows = [row for row in (active_symbols or []) if isinstance(row, dict) and _row_symbol(row)]
    if not rows:
        raise SymbolDiscoveryError("Deriv returned an empty symbol list")

    for preferred in spec["preferred"]:
        for row in rows:
            if _row_symbol(row) == preferred:
                return preferred

    scored = []
    for row in rows:
        symbol = _row_symbol(row)
        name = _row_name(row)
        text = f"{symbol} {name}".lower()
        if not any(term in text for term in spec["terms"]):
            continue
        if spec["need_usd"] and "usd" not in text:
            continue
        score = 0
        if str(row.get("market", "")).lower() == spec["market"]:
            score += 10
        if str(row.get("market", "")).lower() == "synthetic_index":
            score -= 5
        scored.append((score, len(symbol), symbol))
    if not scored:
        raise SymbolDiscoveryError(f"no Deriv symbol found for instrument {instrument!r}")
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    return scored[0][2]


def resolve_symbol(instrument: str, configured: Optional[str], active_symbols: List[Dict[str, Any]]) -> str:
    """Use the configured symbol, or discover it when it is AUTO_DISCOVER."""
    configured = (configured or "").strip()
    if configured and configured.upper() != AUTO_DISCOVER:
        return configured
    return discover_symbol(instrument, active_symbols)


def normalize_closed_candles(
    raw_candles: Any,
    granularity: int,
    now_epoch: float,
    symbol: str = "",
) -> List[Dict[str, Any]]:
    """Validate Deriv candles and keep only confirmed (closed) candles.

    Deriv returns the still-forming candle as the last item. A candle is
    confirmed only when its close time (epoch + granularity) is not after the
    current server time. Unfinished candles are always removed here.
    """
    if not isinstance(raw_candles, list):
        raise MarketDataError(f"candles for {symbol or 'symbol'} are not a list")
    by_epoch: Dict[int, Dict[str, Any]] = {}
    for row in raw_candles:
        if not isinstance(row, dict):
            raise MarketDataError(f"invalid candle row for {symbol}: {row!r}")
        try:
            epoch = int(row["epoch"])
            open_price = float(row["open"])
            high = float(row["high"])
            low = float(row["low"])
            close = float(row["close"])
        except (KeyError, TypeError, ValueError) as exc:
            raise MarketDataError(f"invalid candle row for {symbol}: {row!r}") from exc
        prices = (open_price, high, low, close)
        if any(value != value or value in (float("inf"), float("-inf")) for value in prices):
            raise MarketDataError(f"candle for {symbol} at {epoch} has a non-finite price")
        if min(prices) <= 0:
            raise MarketDataError(f"candle for {symbol} at {epoch} has a non-positive price")
        if high < low:
            raise MarketDataError(f"candle for {symbol} at {epoch} has high below low")
        if epoch in by_epoch:
            # Keep the latest copy of a duplicated candle.
            if epoch in by_epoch and by_epoch[epoch] != {
                "epoch": epoch,
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
            }:
                by_epoch[epoch] = {
                    "epoch": epoch,
                    "open": open_price,
                    "high": high,
                    "low": low,
                    "close": close,
                }
            continue
        by_epoch[epoch] = {
            "epoch": epoch,
            "open": open_price,
            "high": high,
            "low": low,
            "close": close,
        }
    closed = []
    for epoch in sorted(by_epoch):
        if epoch + granularity <= now_epoch:
            closed.append(by_epoch[epoch])
    return closed
