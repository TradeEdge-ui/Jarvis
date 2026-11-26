"""OANDA v20 market data — fxTrade *Practice* only (FX majors, XAU/USD, XAG/USD). Requires a practice API token."""
from __future__ import annotations

import time

from jarvis.market.instruments import Instrument
from jarvis.market.providers.base import Candle, HttpClient, MarketDataProvider, ProviderError, Quote
from jarvis.timeutil import parse_iso

PRACTICE_REST = "https://api-fxpractice.oanda.com"
LIVE_HOSTS = ("api-fxtrade.oanda.com", "stream-fxtrade.oanda.com")
GRANULARITY = {"1m": "M1", "5m": "M5", "15m": "M15", "1h": "H1", "6h": "H6", "1d": "D"}


def assert_practice(url: str) -> None:
    if any(h in url for h in LIVE_HOSTS) or "fxpractice" not in url:
        raise RuntimeError("OANDA live (real-money) endpoints are not allowed: JARVIS only trades on fxTrade Practice")


def _ts(value: str) -> float:
    try:
        return float(value)            # Accept-Datetime-Format: UNIX
    except ValueError:
        return parse_iso(value).timestamp()


class OandaProvider(MarketDataProvider):
    name = "oanda"

    def __init__(self, user_agent: str, token: str, account_id: str, rest_url: str = PRACTICE_REST):
        assert_practice(rest_url)
        self.account_id = account_id
        self.http = HttpClient(user_agent, base_url=rest_url,
                               headers={"Authorization": f"Bearer {token}", "Accept-Datetime-Format": "UNIX"})

    async def fetch_candles(self, inst, timeframe, start=None, end=None, limit=300):
        params: dict = {"granularity": GRANULARITY[timeframe], "price": "M"}
        if start:
            params["from"] = int(start)
            if end:
                params["to"] = int(end)
            else:
                params["count"] = min(5000, limit)
        else:
            params["count"] = min(5000, limit)
        d = await self.http.get_json(f"/v3/instruments/{inst.symbol}/candles", params=params)
        out = []
        for c in d.get("candles", []):
            m = c.get("mid")
            if not m:
                continue
            out.append(Candle(ts=int(_ts(c["time"])), open=float(m["o"]), high=float(m["h"]), low=float(m["l"]),
                              close=float(m["c"]), volume=float(c.get("volume", 0))))
        return out[-limit:] if not start else out

    async def fetch_quotes(self, insts: list[Instrument]) -> dict[str, Quote]:
        if not insts:
            return {}
        d = await self.http.get_json(f"/v3/accounts/{self.account_id}/pricing",
                                     params={"instruments": ",".join(i.symbol for i in insts)})
        out = {}
        for p in d.get("prices", []):
            try:
                bid, ask = float(p["bids"][0]["price"]), float(p["asks"][0]["price"])
            except (KeyError, IndexError, ValueError):
                continue
            out[p["instrument"]] = Quote(symbol=p["instrument"], bid=bid, ask=ask, last=(bid + ask) / 2,
                                         ts=_ts(p.get("time", str(time.time()))), source=self.name)
        return out

    async def fetch_quote(self, inst: Instrument) -> Quote:
        q = (await self.fetch_quotes([inst])).get(inst.symbol)
        if q is None:
            raise ProviderError(f"no OANDA price for {inst.symbol}")
        return q

    async def fetch_meta(self, inst: Instrument) -> dict | None:
        d = await self.http.get_json(f"/v3/accounts/{self.account_id}/instruments", params={"instruments": inst.symbol})
        for i in d.get("instruments", []):
            prec = int(i.get("displayPrecision", 5))
            units_prec = int(i.get("tradeUnitsPrecision", 0))
            return {"price_increment": 10 ** -prec, "size_increment": 10 ** -units_prec,
                    "min_size": float(i.get("minimumTradeSize", 1))}
        return None

    def stats(self) -> dict:
        return self.http.stats()

    async def close(self) -> None:
        await self.http.aclose()
