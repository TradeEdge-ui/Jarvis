"""Coinbase Exchange public market data (no API key): REST candles/ticker/stats + WebSocket ticker channel."""
from __future__ import annotations

import asyncio
import json
import time

import websockets

from jarvis.market.instruments import Instrument, tf_seconds
from jarvis.market.providers.base import Candle, HttpClient, MarketDataProvider, ProviderError, Quote, QuoteCallback
from jarvis.timeutil import from_ts, parse_iso

REST = "https://api.exchange.coinbase.com"
WS = "wss://ws-feed.exchange.coinbase.com"
MAX_BUCKETS = 300


class CoinbaseProvider(MarketDataProvider):
    name = "coinbase"
    streaming = True

    def __init__(self, user_agent: str, rest_url: str = REST, ws_url: str = WS):
        self.http = HttpClient(user_agent, base_url=rest_url)
        self.ws_url = ws_url
        self.ws_messages = 0
        self.ws_connected = False
        self.ws_last_message: float | None = None
        self.ws_reconnects = 0

    @staticmethod
    def _parse(rows: list) -> list[Candle]:
        # [time, low, high, open, close, volume], newest first
        out = [Candle(ts=int(r[0]), low=float(r[1]), high=float(r[2]), open=float(r[3]), close=float(r[4]),
                      volume=float(r[5])) for r in rows]
        out.sort(key=lambda c: c.ts)
        return out

    async def fetch_candles(self, inst, timeframe, start=None, end=None, limit=300):
        g = tf_seconds(timeframe)
        path = f"/products/{inst.symbol}/candles"
        if start is None:
            rows = await self.http.get_json(path, params={"granularity": g})
            if not isinstance(rows, list):
                raise ProviderError(f"unexpected candles payload: {str(rows)[:200]}")
            return self._parse(rows)[-limit:]
        end = int(end or time.time())
        start = int(start) - int(start) % g
        out: dict[int, Candle] = {}
        cursor = start
        while cursor < end:
            window_end = min(cursor + g * MAX_BUCKETS, end)
            rows = await self.http.get_json(path, params={"granularity": g, "start": from_ts(cursor).isoformat(),
                                                          "end": from_ts(window_end).isoformat()})
            if not isinstance(rows, list):
                raise ProviderError(f"unexpected candles payload: {str(rows)[:200]}")
            for c in self._parse(rows):
                out[c.ts] = c
            cursor = window_end
            await asyncio.sleep(0.12)       # stay well under the public 10 req/s limit
        return [out[k] for k in sorted(out)]

    async def fetch_quote(self, inst: Instrument) -> Quote:
        d = await self.http.get_json(f"/products/{inst.symbol}/ticker")
        try:
            return Quote(symbol=inst.symbol, bid=float(d["bid"]), ask=float(d["ask"]), last=float(d["price"]),
                         ts=parse_iso(d["time"]).timestamp(), source=self.name)
        except (KeyError, TypeError, ValueError) as e:
            raise ProviderError(f"bad ticker payload for {inst.symbol}: {str(d)[:200]}") from e

    async def fetch_24h(self, inst: Instrument) -> dict | None:
        d = await self.http.get_json(f"/products/{inst.symbol}/stats")
        try:
            o, last = float(d["open"]), float(d["last"])
            return {"open": o, "high": float(d["high"]), "low": float(d["low"]), "last": last,
                    "volume": float(d["volume"]), "change_pct": (last / o - 1) * 100 if o else None}
        except (KeyError, TypeError, ValueError):
            return None

    async def fetch_meta(self, inst: Instrument) -> dict | None:
        d = await self.http.get_json(f"/products/{inst.symbol}")
        return {"price_increment": float(d["quote_increment"]), "size_increment": float(d["base_increment"]),
                "min_notional": float(d.get("min_market_funds") or 1), "status": d.get("status"),
                "trading_disabled": bool(d.get("trading_disabled"))}

    async def stream_quotes(self, insts, on_quote: QuoteCallback, on_status=None) -> None:
        """One WebSocket session. Returns/raises when the connection drops — the caller reconnects with backoff."""
        ids = [i.symbol for i in insts]
        async with websockets.connect(self.ws_url, open_timeout=15, ping_interval=20, ping_timeout=20,
                                      max_size=2**22) as ws:
            await ws.send(json.dumps({"type": "subscribe", "product_ids": ids, "channels": ["ticker", "heartbeat"]}))
            self.ws_connected = True
            if on_status:
                on_status("streaming")
            try:
                while True:
                    raw = await asyncio.wait_for(ws.recv(), timeout=30)   # heartbeats arrive every second
                    self.ws_messages += 1
                    self.ws_last_message = time.time()
                    m = json.loads(raw)
                    t = m.get("type")
                    if t == "ticker":
                        try:
                            q = Quote(symbol=m["product_id"], bid=float(m["best_bid"]), ask=float(m["best_ask"]),
                                      last=float(m["price"]), ts=parse_iso(m["time"]).timestamp(), source=self.name)
                        except (KeyError, TypeError, ValueError):
                            continue
                        res = on_quote(q)
                        if asyncio.iscoroutine(res):
                            await res
                    elif t == "error":
                        raise ProviderError(f"coinbase ws error: {m.get('message')} {m.get('reason')}")
            finally:
                self.ws_connected = False

    def stats(self) -> dict:
        return {**self.http.stats(), "ws_connected": self.ws_connected, "ws_messages": self.ws_messages,
                "ws_last_message": self.ws_last_message}

    async def close(self) -> None:
        await self.http.aclose()
