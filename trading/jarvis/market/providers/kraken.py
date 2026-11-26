"""Kraken public REST market data (no key) — used as the crypto fallback when Coinbase is unreachable."""
from __future__ import annotations

import time

from jarvis.market.instruments import Instrument, tf_seconds
from jarvis.market.providers.base import Candle, HttpClient, MarketDataProvider, ProviderError, Quote

REST = "https://api.kraken.com"
INTERVALS = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": 1440}   # 6h is aggregated from 1h


def aggregate(candles: list[Candle], tf_sec: int) -> list[Candle]:
    out: list[Candle] = []
    for c in candles:
        bucket = c.ts - c.ts % tf_sec
        if out and out[-1].ts == bucket:
            b = out[-1]
            b.high = max(b.high, c.high)
            b.low = min(b.low, c.low)
            b.close = c.close
            b.volume += c.volume
        else:
            out.append(Candle(ts=bucket, open=c.open, high=c.high, low=c.low, close=c.close, volume=c.volume))
    return out


class KrakenProvider(MarketDataProvider):
    name = "kraken"

    def __init__(self, user_agent: str, rest_url: str = REST):
        self.http = HttpClient(user_agent, base_url=rest_url)
        self._keys: dict[str, str] = {}     # Kraken result key (e.g. XXBTZUSD) -> altname (XBTUSD)

    async def _ensure_keys(self, pairs: list[str]) -> None:
        missing = [p for p in pairs if p not in self._keys.values()]
        if not missing:
            return
        res = self._result(await self.http.get_json("/0/public/AssetPairs", params={"pair": ",".join(missing)}))
        for key, info in res.items():
            self._keys[key] = info.get("altname", key)

    @staticmethod
    def _pair(inst: Instrument) -> str:
        if not inst.kraken_pair:
            raise ProviderError(f"{inst.symbol} has no Kraken mapping")
        return inst.kraken_pair

    @staticmethod
    def _result(d: dict) -> dict:
        if d.get("error"):
            raise ProviderError(f"kraken: {d['error']}")
        return d["result"]

    async def fetch_candles(self, inst, timeframe, start=None, end=None, limit=300):
        if timeframe == "6h":
            hourly = await self.fetch_candles(inst, "1h", start, end, limit=min(720, limit * 6))
            return aggregate(hourly, tf_seconds("6h"))[-limit:]
        params = {"pair": self._pair(inst), "interval": INTERVALS[timeframe]}
        if start:
            params["since"] = int(start) - 1
        res = self._result(await self.http.get_json("/0/public/OHLC", params=params))
        key = next(k for k in res if k != "last")
        # [time, open, high, low, close, vwap, volume, count]
        rows = [Candle(ts=int(r[0]), open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]),
                       volume=float(r[6])) for r in res[key]]
        if end:
            rows = [c for c in rows if c.ts < end]
        return rows[-limit:]

    async def fetch_quote(self, inst: Instrument) -> Quote:
        res = self._result(await self.http.get_json("/0/public/Ticker", params={"pair": self._pair(inst)}))
        t = next(iter(res.values()))
        return Quote(symbol=inst.symbol, bid=float(t["b"][0]), ask=float(t["a"][0]), last=float(t["c"][0]),
                     ts=time.time(), source=self.name)

    async def fetch_quotes(self, insts):
        mapped = {self._pair(i): i for i in insts if i.kraken_pair}
        if not mapped:
            return {}
        await self._ensure_keys(list(mapped))
        res = self._result(await self.http.get_json("/0/public/Ticker", params={"pair": ",".join(mapped)}))
        out = {}
        for key, t in res.items():
            inst = mapped.get(self._keys.get(key, key))
            if inst is None:
                continue
            out[inst.symbol] = Quote(symbol=inst.symbol, bid=float(t["b"][0]), ask=float(t["a"][0]),
                                     last=float(t["c"][0]), ts=time.time(), source=self.name)
        return out

    def stats(self) -> dict:
        return self.http.stats()

    async def close(self) -> None:
        await self.http.aclose()
