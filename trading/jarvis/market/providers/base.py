"""Market-data provider contract and a resilient shared HTTP client."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx

from jarvis.market.instruments import Instrument

log = logging.getLogger("jarvis.market")


@dataclass
class Candle:
    ts: int          # bar OPEN time, epoch seconds (UTC)
    open: float
    high: float
    low: float
    close: float
    volume: float

    def to_list(self) -> list:
        return [self.ts, self.open, self.high, self.low, self.close, self.volume]


@dataclass
class Quote:
    symbol: str
    bid: float | None
    ask: float | None
    last: float
    ts: float                     # exchange timestamp (epoch seconds)
    source: str
    received_at: float = field(default_factory=time.time)

    @property
    def mid(self) -> float:
        if self.bid and self.ask:
            return (self.bid + self.ask) / 2
        return self.last

    @property
    def spread(self) -> float | None:
        if self.bid and self.ask:
            return self.ask - self.bid
        return None

    def to_dict(self) -> dict:
        return {"symbol": self.symbol, "bid": self.bid, "ask": self.ask, "last": self.last, "mid": self.mid,
                "ts": self.ts, "source": self.source}


class ProviderError(RuntimeError):
    pass


class HttpClient:
    """httpx wrapper: honours HTTPS_PROXY/SSL_CERT_FILE (trust_env), retries 429/5xx/network errors with jittered
    exponential backoff, tracks latency and error counts for the monitor agent."""

    def __init__(self, user_agent: str, timeout: float = 15.0, headers: dict | None = None, base_url: str = ""):
        self._client = httpx.AsyncClient(timeout=timeout, headers={"User-Agent": user_agent, **(headers or {})},
                                         base_url=base_url, follow_redirects=True, trust_env=True)
        self.requests = 0
        self.errors = 0
        self.last_error: str | None = None
        self.last_latency_ms: float | None = None
        self.last_success: float | None = None

    async def request(self, method: str, url: str, *, retries: int = 2, **kw) -> httpx.Response:
        delay = 0.5
        for attempt in range(retries + 1):
            t0 = time.perf_counter()
            try:
                self.requests += 1
                r = await self._client.request(method, url, **kw)
                self.last_latency_ms = (time.perf_counter() - t0) * 1000
                if r.status_code == 429 or r.status_code >= 500:
                    raise ProviderError(f"HTTP {r.status_code} from {r.request.url.host}")
                if r.status_code >= 400:
                    self.errors += 1
                    self.last_error = f"HTTP {r.status_code}: {r.text[:200]}"
                    raise ProviderError(f"HTTP {r.status_code} from {r.request.url.host}: {r.text[:300]}")
                self.last_success = time.time()
                return r
            except (httpx.TransportError, ProviderError) as e:
                retryable = isinstance(e, httpx.TransportError) or "HTTP 429" in str(e) or "HTTP 5" in str(e)
                if not retryable or attempt == retries:
                    self.errors += 1
                    self.last_error = f"{type(e).__name__}: {e}"
                    raise ProviderError(str(e)) from e
                await asyncio.sleep(delay + random.random() * 0.25)
                delay *= 2
        raise ProviderError("unreachable")

    async def get_json(self, url: str, **kw):
        return (await self.request("GET", url, **kw)).json()

    async def aclose(self) -> None:
        await self._client.aclose()

    def stats(self) -> dict:
        return {"requests": self.requests, "errors": self.errors, "last_error": self.last_error,
                "last_latency_ms": round(self.last_latency_ms, 1) if self.last_latency_ms else None,
                "last_success": self.last_success}


QuoteCallback = Callable[[Quote], Awaitable[None] | None]


class MarketDataProvider(ABC):
    name: str = "base"
    streaming = False

    @abstractmethod
    async def fetch_candles(self, inst: Instrument, timeframe: str, start: int | None = None,
                            end: int | None = None, limit: int = 300) -> list[Candle]:
        """Candles in ascending time order. May include the still-forming latest bar."""

    @abstractmethod
    async def fetch_quote(self, inst: Instrument) -> Quote:
        ...

    async def fetch_quotes(self, insts: list[Instrument]) -> dict[str, Quote]:
        out: dict[str, Quote] = {}
        for inst in insts:
            try:
                out[inst.symbol] = await self.fetch_quote(inst)
            except ProviderError as e:
                log.warning("%s quote %s failed: %s", self.name, inst.symbol, e)
        return out

    async def stream_quotes(self, insts: list[Instrument], on_quote: QuoteCallback,
                            on_status: Callable[[str], None] | None = None) -> None:
        """Run until cancelled, invoking on_quote for every update. Default: REST polling every 3 s."""
        while True:
            quotes = await self.fetch_quotes(insts)
            if on_status:
                on_status("polling")
            for q in quotes.values():
                res = on_quote(q)
                if asyncio.iscoroutine(res):
                    await res
            await asyncio.sleep(3.0)

    async def fetch_meta(self, inst: Instrument) -> dict | None:
        return None

    async def fetch_24h(self, inst: Instrument) -> dict | None:
        return None

    def stats(self) -> dict:
        return {}

    async def close(self) -> None:
        pass
