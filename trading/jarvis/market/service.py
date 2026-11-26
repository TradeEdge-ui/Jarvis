"""Market data service: one place that knows the latest price and candles of every instrument.

* Live quotes from the provider's stream (Coinbase WebSocket), reconnected with backoff.
* A staleness guard polls REST quotes for any symbol whose last tick is older than 10 s, falling back to the
  secondary provider (Kraken) if the primary fails — prices never silently freeze.
* Candle series are cached in memory, updated tick-by-tick for the forming bar, re-fetched from REST at each bar
  boundary (the exchange's official OHLCV replaces tick-built values), and persisted to the database.
* ``history()`` serves backtests from the database and fills gaps from the provider (paginated).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.core.realtime import RealtimeHub
from jarvis.db.models import CandleRow
from jarvis.market.instruments import Instrument, InstrumentRegistry, tf_seconds
from jarvis.market.providers.base import Candle, MarketDataProvider, ProviderError, Quote

log = logging.getLogger("jarvis.market")

QuoteListener = Callable[[Quote], Awaitable[None] | None]
MAX_BARS = 1000


@dataclass
class CandleSeries:
    symbol: str
    tf: str
    candles: list[Candle] = field(default_factory=list)
    source: str = ""
    last_refresh: float = 0.0
    last_access: float = field(default_factory=time.time)
    last_error: str | None = None
    persisted_until: int = 0

    @property
    def tf_sec(self) -> int:
        return tf_seconds(self.tf)

    def merge(self, new: list[Candle]) -> None:
        if not new:
            return
        by_ts = {c.ts: c for c in self.candles}
        for c in new:
            by_ts[c.ts] = Candle(c.ts, c.open, c.high, c.low, c.close, c.volume)
        self.candles = [by_ts[k] for k in sorted(by_ts)][-MAX_BARS:]

    def apply_tick(self, price: float, ts: float) -> Candle | None:
        if not self.candles:
            return None
        bucket = int(ts) - int(ts) % self.tf_sec
        last = self.candles[-1]
        if bucket == last.ts:
            last.high = max(last.high, price)
            last.low = min(last.low, price)
            last.close = price
            return last
        if bucket > last.ts:
            c = Candle(bucket, price, price, price, price, 0.0)
            self.candles.append(c)
            if len(self.candles) > MAX_BARS:
                self.candles = self.candles[-MAX_BARS:]
            return c
        return None

    def closed(self, now: float | None = None) -> list[Candle]:
        now = now or time.time()
        return [c for c in self.candles if c.ts + self.tf_sec <= now]

    def next_boundary(self) -> float:
        if not self.candles:
            return 0.0
        return self.candles[-1].ts + self.tf_sec


@dataclass
class FeedStatus:
    provider: str
    mode: str = "idle"              # idle | connecting | streaming | polling | reconnecting | error
    connected_since: float | None = None
    last_message: float | None = None
    errors: int = 0
    reconnects: int = 0
    last_error: str | None = None
    symbols: list[str] = field(default_factory=list)


class MarketDataService:
    def __init__(self, registry: InstrumentRegistry, providers: dict[str, MarketDataProvider],
                 sessionmaker: async_sessionmaker[AsyncSession], hub: RealtimeHub,
                 fallbacks: dict[str, str] | None = None, live: bool = True):
        self.registry = registry
        self.providers = providers
        self.fallbacks = fallbacks or {}
        self._sm = sessionmaker
        self._hub = hub
        self.live = live
        self.quotes: dict[str, Quote] = {}
        self.series: dict[tuple[str, str], CandleSeries] = {}
        self.feeds: dict[str, FeedStatus] = {}
        self.symbols: list[str] = []
        self.active_timeframes: set[str] = set()
        self._listeners: list[QuoteListener] = []
        self._tasks: list[asyncio.Task] = []
        self._stream_tasks: dict[str, asyncio.Task] = {}
        self._sem = asyncio.Semaphore(3)
        self._last_quote_push: dict[str, float] = {}
        self._last_candle_push: dict[tuple[str, str], float] = {}
        self._series_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self.degraded: dict[str, str] = {}        # symbol -> reason (using fallback provider)
        self.started = False

    # ------------------------------------------------------------------ lifecycle
    def add_quote_listener(self, fn: QuoteListener) -> None:
        self._listeners.append(fn)

    def provider_for(self, inst: Instrument) -> MarketDataProvider:
        p = self.providers.get(inst.provider)
        if p is None:
            raise ProviderError(f"no market-data provider configured for {inst.symbol} ({inst.provider})")
        return p

    def fallback_for(self, inst: Instrument) -> MarketDataProvider | None:
        name = self.fallbacks.get(inst.provider)
        return self.providers.get(name) if name else None

    async def start(self, symbols: list[str], timeframes: set[str]) -> None:
        self.active_timeframes = set(timeframes)
        await self._load_meta(symbols)
        await self.set_symbols(symbols)
        if self.live:
            self._tasks.append(asyncio.create_task(self._refresh_loop(), name="candle-refresh"))
            self._tasks.append(asyncio.create_task(self._staleness_guard(), name="quote-guard"))
        self.started = True

    async def stop(self) -> None:
        for t in list(self._stream_tasks.values()) + self._tasks:
            t.cancel()
        for t in list(self._stream_tasks.values()) + self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._stream_tasks.clear()
        self._tasks.clear()
        for p in self.providers.values():
            try:
                await p.close()
            except Exception:
                pass

    async def _load_meta(self, symbols: list[str]) -> None:
        async def one(sym):
            inst = self.registry.maybe(sym)
            if inst is None:
                return
            try:
                meta = await self.provider_for(inst).fetch_meta(inst)
            except Exception as e:
                log.info("instrument metadata for %s unavailable: %s", sym, e)
                return
            if meta:
                self.registry.update_meta(sym, price_increment=meta.get("price_increment"),
                                          size_increment=meta.get("size_increment"),
                                          min_notional=meta.get("min_notional"), min_size=meta.get("min_size"))
        if self.live:
            await asyncio.gather(*(one(s) for s in symbols))

    async def set_symbols(self, symbols: list[str]) -> None:
        valid = [s for s in symbols if self.registry.maybe(s)]
        self.symbols = valid
        # warm candles for active timeframes
        await asyncio.gather(*(self._safe_load(s, tf) for s in valid for tf in self.active_timeframes))
        if not self.live:
            return
        by_provider: dict[str, list[Instrument]] = {}
        for s in valid:
            inst = self.registry.get(s)
            by_provider.setdefault(inst.provider, []).append(inst)
        for name, task in list(self._stream_tasks.items()):
            task.cancel()
            self._stream_tasks.pop(name)
        for name, insts in by_provider.items():
            prov = self.providers.get(name)
            if prov is None:
                continue
            self.feeds.setdefault(name, FeedStatus(provider=name)).symbols = [i.symbol for i in insts]
            self._stream_tasks[name] = asyncio.create_task(self._stream_loop(prov, insts), name=f"stream-{name}")

    async def _safe_load(self, symbol: str, tf: str) -> None:
        try:
            await self.candles(symbol, tf)
        except Exception as e:
            log.warning("initial candles %s %s failed: %s", symbol, tf, e)

    # ------------------------------------------------------------------ quotes
    async def _stream_loop(self, prov: MarketDataProvider, insts: list[Instrument]) -> None:
        fs = self.feeds.setdefault(prov.name, FeedStatus(provider=prov.name))
        backoff = 1.0
        while True:
            started = time.time()
            fs.mode = "connecting"

            def status(mode: str, fs=fs):
                fs.mode = mode
                fs.connected_since = fs.connected_since or time.time()

            try:
                await prov.stream_quotes(insts, self._on_quote, on_status=status)
                fs.last_error = "stream ended"
            except asyncio.CancelledError:
                fs.mode = "idle"
                raise
            except Exception as e:
                fs.errors += 1
                fs.last_error = f"{type(e).__name__}: {e}"[:300]
                log.warning("%s stream error: %s", prov.name, fs.last_error)
            fs.mode = "reconnecting"
            fs.connected_since = None
            fs.reconnects += 1
            if time.time() - started > 60:
                backoff = 1.0
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30.0)

    async def _on_quote(self, q: Quote) -> None:
        self.quotes[q.symbol] = q
        fs = self.feeds.get(q.source)
        if fs:
            fs.last_message = q.received_at
        price = q.last
        now = time.time()
        for tf in list(self.active_timeframes) + ["1m"]:
            s = self.series.get((q.symbol, tf))
            if s is None:
                continue
            c = s.apply_tick(price, q.ts)
            if c and now - self._last_candle_push.get((q.symbol, tf), 0) >= 1.0:
                self._last_candle_push[(q.symbol, tf)] = now
                self._hub.broadcast("candle", {"symbol": q.symbol, "timeframe": tf, "candle": c.to_list()},
                                    key=f"{q.symbol}:{tf}")
        if now - self._last_quote_push.get(q.symbol, 0) >= 0.25:
            self._last_quote_push[q.symbol] = now
            self._hub.broadcast("quote", q.to_dict(), key=q.symbol)
        for fn in self._listeners:
            try:
                res = fn(q)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                log.exception("quote listener failed")

    async def inject_quote(self, q: Quote) -> None:
        """Feed a quote through the same path as live ticks (used by polling and tests)."""
        await self._on_quote(q)

    async def _staleness_guard(self) -> None:
        while True:
            await asyncio.sleep(5)
            stale = [s for s in self.symbols if (self.quote_age(s) or 1e9) > 10]
            if not stale:
                continue
            by_provider: dict[str, list[Instrument]] = {}
            for s in stale:
                inst = self.registry.get(s)
                by_provider.setdefault(inst.provider, []).append(inst)
            for name, insts in by_provider.items():
                got: dict[str, Quote] = {}
                prov = self.providers.get(name)
                if prov:
                    try:
                        got = await prov.fetch_quotes(insts)
                    except Exception as e:
                        log.warning("REST quote poll via %s failed: %s", name, e)
                missing = [i for i in insts if i.symbol not in got]
                if missing:
                    fb = self.fallback_for(missing[0])
                    if fb:
                        try:
                            fq = await fb.fetch_quotes(missing)
                            got.update(fq)
                            for sym in fq:
                                self.degraded[sym] = f"quotes from fallback provider {fb.name}"
                        except Exception as e:
                            log.warning("fallback quote poll via %s failed: %s", fb.name, e)
                for q in got.values():
                    q.received_at = time.time()
                    await self._on_quote(q)

    def quote(self, symbol: str) -> Quote | None:
        return self.quotes.get(symbol)

    def quote_age(self, symbol: str) -> float | None:
        q = self.quotes.get(symbol)
        return None if q is None else time.time() - q.received_at

    def price(self, symbol: str) -> float | None:
        q = self.quotes.get(symbol)
        if q:
            return q.mid
        s = self.series.get((symbol, "1h")) or next((v for (sym, _), v in self.series.items() if sym == symbol), None)
        return s.candles[-1].close if s and s.candles else None

    # ------------------------------------------------------------------ candles
    def _lock(self, key) -> asyncio.Lock:
        if key not in self._series_locks:
            self._series_locks[key] = asyncio.Lock()
        return self._series_locks[key]

    async def candles(self, symbol: str, tf: str, limit: int = 300, closed_only: bool = False) -> list[Candle]:
        tf_seconds(tf)
        key = (symbol, tf)
        s = self.series.get(key)
        stale = s is None or not s.candles or (time.time() >= s.next_boundary() + 2 and
                                                time.time() - s.last_refresh > 10)
        if stale:
            async with self._lock(key):
                s = self.series.get(key)
                if s is None or not s.candles or time.time() - s.last_refresh > 10:
                    s = await self._fetch_series(symbol, tf, s)
        s.last_access = time.time()
        bars = s.closed() if closed_only else list(s.candles)
        return [Candle(c.ts, c.open, c.high, c.low, c.close, c.volume) for c in bars[-limit:]]

    async def _fetch_series(self, symbol: str, tf: str, s: CandleSeries | None) -> CandleSeries:
        inst = self.registry.get(symbol)
        s = s or CandleSeries(symbol=symbol, tf=tf)
        if not self.live:
            if not s.candles:
                s.merge(await self._db_candles(symbol, tf, limit=MAX_BARS))
                s.source = s.source or "database"
            self.series[(symbol, tf)] = s
            s.last_refresh = time.time()
            return s
        async with self._sem:
            try:
                new = await self.provider_for(inst).fetch_candles(inst, tf, limit=300)
                s.source = inst.provider
                self.degraded.pop(symbol, None)
            except Exception as e:
                s.last_error = f"{type(e).__name__}: {e}"[:300]
                fb = self.fallback_for(inst)
                if fb is None:
                    if s.candles:
                        self.series[(symbol, tf)] = s
                        return s
                    raise
                new = await fb.fetch_candles(inst, tf, limit=300)
                s.source = fb.name
                self.degraded[symbol] = f"candles from fallback provider {fb.name}: {s.last_error}"
        if not s.candles:
            # extend with persisted history so indicators have a long lookback
            older = await self._db_candles(symbol, tf, limit=MAX_BARS, before=new[0].ts if new else None)
            s.merge(older)
        s.merge(new)
        s.last_refresh = time.time()
        s.last_error = None if s.source == inst.provider else s.last_error
        self.series[(symbol, tf)] = s
        await self._persist(s)
        return s

    async def _refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            now = time.time()
            due = []
            for key, s in list(self.series.items()):
                active = key[1] in self.active_timeframes and key[0] in self.symbols
                recently_used = now - s.last_access < 600
                if not (active or recently_used):
                    continue
                if now >= s.next_boundary() + 3 and now - s.last_refresh > 10:
                    due.append(key)
            for symbol, tf in due:
                try:
                    async with self._lock((symbol, tf)):
                        await self._fetch_series(symbol, tf, self.series.get((symbol, tf)))
                except Exception as e:
                    log.warning("refresh %s %s failed: %s", symbol, tf, e)

    async def _persist(self, s: CandleSeries) -> None:
        closed = [c for c in s.closed() if c.ts > s.persisted_until]
        if not closed:
            return
        try:
            await upsert_candles(self._sm, s.symbol, s.tf, closed, s.source)
            s.persisted_until = closed[-1].ts
        except Exception:
            log.exception("persisting candles failed")

    async def _db_candles(self, symbol: str, tf: str, limit: int, before: int | None = None,
                          start: int | None = None, end: int | None = None) -> list[Candle]:
        q = select(CandleRow).where(CandleRow.symbol == symbol, CandleRow.timeframe == tf)
        if before is not None:
            q = q.where(CandleRow.ts < before)
        if start is not None:
            q = q.where(CandleRow.ts >= start)
        if end is not None:
            q = q.where(CandleRow.ts < end)
        q = q.order_by(CandleRow.ts.desc()).limit(limit)
        async with self._sm() as ses:
            rows = (await ses.execute(q)).scalars().all()
        return [Candle(r.ts, r.open, r.high, r.low, r.close, r.volume) for r in reversed(rows)]

    async def history(self, symbol: str, tf: str, start: int, end: int) -> list[Candle]:
        """Closed candles in [start, end) for backtesting: database first, provider for gaps."""
        inst = self.registry.get(symbol)
        tfs = tf_seconds(tf)
        end = min(end, int(time.time()) - int(time.time()) % tfs)
        have = await self._db_candles(symbol, tf, limit=200_000, start=start, end=end)
        expected = max(1, (end - start) // tfs)
        coverage = len(have) / expected
        enough = coverage >= 0.95 if inst.calendar == "crypto" else (
            bool(have) and have[0].ts <= start + 4 * 86400 and have[-1].ts >= end - 4 * 86400 - tfs)
        if not enough and self.live:
            prov = self.provider_for(inst)
            try:
                fetched = await prov.fetch_candles(inst, tf, start=start, end=end)
            except Exception:
                fb = self.fallback_for(inst)
                if fb is None:
                    raise
                fetched = await fb.fetch_candles(inst, tf, start=start, end=end)
            fetched = [c for c in fetched if start <= c.ts < end and c.ts + tfs <= time.time()]
            await upsert_candles(self._sm, symbol, tf, fetched, prov.name)
            have = await self._db_candles(symbol, tf, limit=200_000, start=start, end=end)
        return have

    # ------------------------------------------------------------------ status
    def feed_status(self) -> dict:
        out = {}
        for name, p in self.providers.items():
            fs = self.feeds.get(name)
            out[name] = {"mode": fs.mode if fs else "idle", "errors": fs.errors if fs else 0,
                         "reconnects": fs.reconnects if fs else 0, "last_error": fs.last_error if fs else None,
                         "last_message": fs.last_message if fs else None, "symbols": fs.symbols if fs else [],
                         "http": p.stats()}
        return out

    def snapshot(self) -> dict:
        return {"quotes": {k: v.to_dict() for k, v in self.quotes.items()}, "feeds": self.feed_status(),
                "degraded": self.degraded,
                "quote_ages": {s: round(self.quote_age(s), 1) if self.quote_age(s) is not None else None
                               for s in self.symbols}}


async def upsert_candles(sm: async_sessionmaker[AsyncSession], symbol: str, tf: str, candles: list[Candle],
                         source: str) -> None:
    if not candles:
        return
    async with sm() as s:
        dialect = s.bind.dialect.name
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        rows = [{"symbol": symbol, "timeframe": tf, "ts": c.ts, "open": c.open, "high": c.high, "low": c.low,
                 "close": c.close, "volume": c.volume, "source": source} for c in candles]
        for i in range(0, len(rows), 500):
            stmt = insert(CandleRow).values(rows[i:i + 500])
            stmt = stmt.on_conflict_do_update(
                index_elements=["symbol", "timeframe", "ts"],
                set_={k: getattr(stmt.excluded, k) for k in ("open", "high", "low", "close", "volume", "source")})
            await s.execute(stmt)
        await s.commit()
