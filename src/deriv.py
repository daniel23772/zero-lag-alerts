"""Minimal read-only Deriv WebSocket client for public market data.

No authentication is used and no trading requests are made. Deriv's public
market-data gateway is tried first; the older endpoint is used as a fallback.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any, Dict, List, Optional

from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import WebSocketException

logger = logging.getLogger(__name__)

# New public market-data gateway (no authentication, no app_id needed).
PUBLIC_ENDPOINT = "wss://api.derivws.com/trading/v1/options/ws/public"
# Older endpoint, kept as a fallback. app_id 1089 is Deriv's public demo app.
LEGACY_ENDPOINT_TEMPLATE = "wss://ws.derivws.com/websockets/v3?app_id={app_id}"
DEFAULT_APP_ID = "1089"


class DerivError(Exception):
    """Connection or protocol failure."""


class DerivApiError(DerivError):
    """Deriv answered with an error object (for example InvalidSymbol)."""


def default_endpoints(app_id: str) -> List[str]:
    override = os.environ.get("DERIV_WS_URL", "").strip()
    if override:
        return [override]
    endpoints = [PUBLIC_ENDPOINT]
    legacy = LEGACY_ENDPOINT_TEMPLATE.format(app_id=app_id)
    if legacy not in endpoints:
        endpoints.append(legacy)
    return endpoints


class DerivClient:
    """Sequential request/response client. Read-only market data only."""

    def __init__(
        self,
        app_id: Optional[str] = None,
        endpoints: Optional[List[str]] = None,
        request_timeout: float = 30.0,
        connect_timeout: float = 20.0,
    ) -> None:
        self.app_id = (app_id or os.environ.get("DERIV_APP_ID") or DEFAULT_APP_ID).strip()
        self.endpoints = list(endpoints) if endpoints else default_endpoints(self.app_id)
        self.request_timeout = float(request_timeout)
        self.connect_timeout = float(connect_timeout)
        self._ws: Any = None
        self._endpoint: Optional[str] = None
        self._next_req_id = 0

    @property
    def endpoint(self) -> Optional[str]:
        return self._endpoint

    async def __aenter__(self) -> "DerivClient":
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    async def connect(self) -> None:
        failures = []
        for url in self.endpoints:
            try:
                self._ws = await asyncio.wait_for(
                    ws_connect(
                        url,
                        open_timeout=self.connect_timeout,
                        ping_interval=20,
                        ping_timeout=20,
                        close_timeout=5,
                        max_size=8 * 1024 * 1024,
                    ),
                    timeout=self.connect_timeout + 5,
                )
                self._endpoint = url
                logger.info("connected to Deriv (%s)", url.split("?")[0])
                return
            except Exception as exc:  # noqa: BLE001 - try the next endpoint
                failures.append(f"{url.split('?')[0]}: {type(exc).__name__}: {exc}")
                logger.warning("Deriv endpoint failed: %s", failures[-1])
        raise DerivError("could not connect to Deriv: " + "; ".join(failures))

    async def close(self) -> None:
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001 - closing must never raise
                pass

    async def request(self, payload: Dict[str, Any], expect_msg_type: str, retries: int = 3) -> Dict[str, Any]:
        """Send one request and wait for its matching response."""
        last_error: Optional[BaseException] = None
        for attempt in range(1, retries + 1):
            try:
                if self._ws is None:
                    await self.connect()
                self._next_req_id += 1
                req_id = self._next_req_id
                message = dict(payload)
                message["req_id"] = req_id
                await self._ws.send(json.dumps(message))
                while True:
                    raw = await asyncio.wait_for(self._ws.recv(), timeout=self.request_timeout)
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        continue
                    if data.get("req_id") != req_id:
                        continue  # response for another request
                    if "error" in data:
                        error = data.get("error") or {}
                        raise DerivApiError(
                            f"{error.get('code', 'Error')}: {error.get('message', 'unknown Deriv API error')}"
                        )
                    if data.get("msg_type") != expect_msg_type:
                        raise DerivError(
                            f"unexpected response type {data.get('msg_type')!r}; expected {expect_msg_type!r}"
                        )
                    return data
            except DerivApiError:
                raise
            except (asyncio.TimeoutError, OSError, json.JSONDecodeError, WebSocketException) as exc:
                last_error = exc
                logger.warning(
                    "Deriv request %s failed (attempt %d/%d): %s", expect_msg_type, attempt, retries, exc
                )
                await self.close()
                if attempt < retries:
                    await asyncio.sleep(1.5 * attempt)
        raise DerivError(f"Deriv request {expect_msg_type} failed after {retries} attempts: {last_error}")

    async def server_time(self) -> int:
        data = await self.request({"time": 1}, "time")
        return int(data["time"])

    async def active_symbols(self) -> List[Dict[str, Any]]:
        data = await self.request({"active_symbols": "brief"}, "active_symbols")
        symbols = data.get("active_symbols")
        if not isinstance(symbols, list):
            raise DerivError("active_symbols response is missing the symbol list")
        return symbols

    async def candles(self, symbol: str, granularity: int, count: int) -> List[Dict[str, Any]]:
        """Historical candles, ending at the latest candle (latest may be open)."""
        payload = {
            "ticks_history": symbol,
            "adjust_start_time": 1,
            "count": int(count),
            "end": "latest",
            "granularity": int(granularity),
            "style": "candles",
        }
        data = await self.request(payload, "candles")
        candles = data.get("candles")
        if not isinstance(candles, list):
            raise DerivError("candles response is missing the candle list")
        return candles
