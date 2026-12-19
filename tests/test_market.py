"""Market data helpers: timeframes, closed candles, symbol discovery."""

from __future__ import annotations

import pytest

from src import market

NOW = 1_797_630_000  # arbitrary fixed server time


def raw_candle(epoch, close=100.0):
    return {"epoch": epoch, "open": close - 0.5, "high": close + 0.5, "low": close - 1.0, "close": close}


def test_timeframes_are_configurable_and_canonicalized():
    assert market.timeframe_seconds("1D") == 86400
    assert market.timeframe_seconds("4H") == 14400
    assert market.canonical_timeframe("4h") == "4H"
    assert market.canonical_timeframe(" 1d ") == "1D"
    with pytest.raises(market.MarketDataError):
        market.canonical_timeframe("3D")
    with pytest.raises(market.MarketDataError):
        market.timeframe_seconds(14400)


def test_fetch_count_covers_warmup_and_respects_deriv_limit():
    for length in (5, 70, 200, 400):
        count = market.fetch_count(length)
        assert count >= market.warmup_bars(length) + 20
        assert count <= 2000


def test_normalize_closed_candles_drops_forming_candle_and_sorts():
    granularity = 14400
    now = 1_797_628_800 + 3600  # 01:00 into the current 4H candle
    raw = [
        raw_candle(1_797_628_800, 103.0),  # forming now -> drop
        raw_candle(1_797_614_400, 102.0),  # closed
        raw_candle(1_797_600_000, 101.0),  # closed
        raw_candle(1_797_585_600, 100.0),  # closed
    ]
    closed = market.normalize_closed_candles(raw, granularity, now, "frxXAUUSD")
    assert [c["epoch"] for c in closed] == [1_797_585_600, 1_797_600_000, 1_797_614_400]
    assert all(c["epoch"] + granularity <= now for c in closed)


def test_candle_closing_exactly_now_counts_as_closed():
    granularity = 86400
    epoch = 1_797_552_000
    closed = market.normalize_closed_candles([raw_candle(epoch)], granularity, epoch + granularity, "x")
    assert len(closed) == 1


def test_normalize_deduplicates_and_keeps_latest_copy():
    raw = [raw_candle(1000, 100.0), raw_candle(1000, 105.0), raw_candle(2000, 101.0)]
    closed = market.normalize_closed_candles(raw, 500, 10_000, "x")
    assert [c["close"] for c in closed] == [105.0, 101.0]


def test_normalize_rejects_invalid_rows():
    with pytest.raises(market.MarketDataError):
        market.normalize_closed_candles("nope", 60, NOW)
    with pytest.raises(market.MarketDataError):
        market.normalize_closed_candles([{"epoch": 1, "open": 1, "high": 1}], 60, NOW)
    with pytest.raises(market.MarketDataError):
        market.normalize_closed_candles(
            [{"epoch": 1, "open": 10, "high": 9, "low": 11, "close": 10}], 60, NOW
        )
    with pytest.raises(market.MarketDataError):
        market.normalize_closed_candles(
            [{"epoch": 1, "open": 10, "high": 11, "low": -1, "close": 10}], 60, NOW
        )
    with pytest.raises(market.MarketDataError):
        market.normalize_closed_candles(
            [{"epoch": 1, "open": 10, "high": float("nan"), "low": 9, "close": 10}], 60, NOW
        )


ACTIVE_SYMBOLS = [
    {"underlying_symbol": "WLDXAU", "underlying_symbol_name": "Gold Basket", "market": "synthetic_index"},
    {"underlying_symbol": "frxXAUUSD", "underlying_symbol_name": "Gold/USD", "market": "commodities"},
    {"underlying_symbol": "cryBTCUSD", "underlying_symbol_name": "BTC/USD", "market": "cryptocurrency"},
    {"underlying_symbol": "frxEURUSD", "underlying_symbol_name": "EUR/USD", "market": "forex"},
    {"underlying_symbol": "R_100", "underlying_symbol_name": "Volatility 100 Index", "market": "synthetic_index"},
]


def test_discovery_resolves_gold_and_bitcoin_symbols():
    assert market.discover_symbol("gold", ACTIVE_SYMBOLS) == "frxXAUUSD"
    assert market.discover_symbol("bitcoin", ACTIVE_SYMBOLS) == "cryBTCUSD"


def test_discovery_uses_keyword_fallback_when_preferred_symbol_is_missing():
    rows = [
        {"underlying_symbol": "XAUUSD", "underlying_symbol_name": "Gold/USD", "market": "commodities"},
        {"underlying_symbol": "BTCUSD", "underlying_symbol_name": "Bitcoin/USD", "market": "cryptocurrency"},
        {"underlying_symbol": "ETHUSD", "underlying_symbol_name": "Ether/USD", "market": "cryptocurrency"},
    ]
    assert market.discover_symbol("gold", rows) == "XAUUSD"
    assert market.discover_symbol("bitcoin", rows) == "BTCUSD"


def test_discovery_does_not_pick_gold_basket_or_wrong_market():
    rows = [
        {"underlying_symbol": "WLDXAU", "underlying_symbol_name": "Gold Basket", "market": "synthetic_index"},
    ]
    with pytest.raises(market.SymbolDiscoveryError):
        market.discover_symbol("gold", rows)
    with pytest.raises(market.SymbolDiscoveryError):
        market.discover_symbol("gold", [])
    with pytest.raises(market.SymbolDiscoveryError):
        market.discover_symbol("silver", ACTIVE_SYMBOLS)


def test_resolve_symbol_uses_configured_value_or_discovery():
    assert market.resolve_symbol("gold", "XAUUSD_CUSTOM", ACTIVE_SYMBOLS) == "XAUUSD_CUSTOM"
    assert market.resolve_symbol("gold", "AUTO_DISCOVER", ACTIVE_SYMBOLS) == "frxXAUUSD"
    assert market.resolve_symbol("bitcoin", "", ACTIVE_SYMBOLS) == "cryBTCUSD"
