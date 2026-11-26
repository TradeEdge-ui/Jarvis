"""Alpaca Market Data v2 (US equities/ETFs). Requires Alpaca paper-account API keys."""
from __future__ import annotations

import time

from jarvis.market.instruments import Instrument, tf_seconds
from jarvis.market.providers.base import Candle, HttpClient, MarketDataProvider, ProviderError, Quote
from jarvis.timeutil import from_ts, parse_iso

DATA_REST = "https://data.alpaca.markets"
TIMEFRAME = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "1h": "1Hour", "6h": "6Hour", "1d": "1Day"}


class AlpacaDataProvider(MarketDataProvider):
    name = "alpaca"

    def __init__(self, user_agent: str, key_id: str, secret: str, feed: str = "iex", rest_url: str = DATA_REST):
        self.feed = feed
        self.http = HttpClient(user_agent, base_url=rest_url,
                               headers={"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret})

    async def fetch_candles(self, inst, timeframe, start=None, end=None, limit=300):
        tf = tf_seconds(timeframe)
        params: dict = {"symbols": inst.symbol, "timeframe": TIMEFRAME[timeframe], "feed": self.feed,
                        "adjustment": "raw", "limit": 10000}
        if start is None:
            # equities trade ~6.5h/day, 5 days/week: look back far enough to collect `limit` bars, newest first
            lookback = max(tf * limit * 6, 4 * 86400)
            params.update(start=from_ts(time.time() - lookback).isoformat(), sort="desc", limit=min(10000, limit))
        else:
            params["start"] = from_ts(start).isoformat()
            if end:
                params["end"] = from_ts(end).isoformat()
        bars: list[dict] = []
        page = None
        while True:
            if page:
                params["page_token"] = page
            d = await self.http.get_json("/v2/stocks/bars", params=params)
            bars += (d.get("bars") or {}).get(inst.symbol, [])
            page = d.get("next_page_token")
            if not page or start is None:
                break
        out = [Candle(ts=int(parse_iso(b["t"]).timestamp()), open=float(b["o"]), high=float(b["h"]),
                      low=float(b["l"]), close=float(b["c"]), volume=float(b["v"])) for b in bars]
        out.sort(key=lambda c: c.ts)
        return out[-limit:] if start is None else out

    async def fetch_quotes(self, insts: list[Instrument]) -> dict[str, Quote]:
        if not insts:
            return {}
        syms = ",".join(i.symbol for i in insts)
        quotes = (await self.http.get_json("/v2/stocks/quotes/latest", params={"symbols": syms, "feed": self.feed})
                  ).get("quotes", {})
        trades = (await self.http.get_json("/v2/stocks/trades/latest", params={"symbols": syms, "feed": self.feed})
                  ).get("trades", {})
        out = {}
        for sym, q in quotes.items():
            t = trades.get(sym, {})
            bid, ask = float(q.get("bp") or 0) or None, float(q.get("ap") or 0) or None
            last = float(t.get("p") or 0) or ((bid + ask) / 2 if bid and ask else None)
            if last is None:
                continue
            out[sym] = Quote(symbol=sym, bid=bid, ask=ask, last=last,
                             ts=parse_iso(t.get("t") or q.get("t")).timestamp(), source=self.name)
        return out

    async def fetch_quote(self, inst: Instrument) -> Quote:
        q = (await self.fetch_quotes([inst])).get(inst.symbol)
        if q is None:
            raise ProviderError(f"no Alpaca quote for {inst.symbol}")
        return q

    def stats(self) -> dict:
        return self.http.stats()

    async def close(self) -> None:
        await self.http.aclose()
