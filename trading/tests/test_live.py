"""Live integration tests against the real public services. Opt-in: ``pytest -m live``.

These prove the adapters work against production market data today (they are what a deployment depends on)."""
import asyncio
import os
import time

import pytest

from jarvis.market.instruments import InstrumentRegistry
from jarvis.market.providers.coinbase import CoinbaseProvider
from jarvis.market.providers.kraken import KrakenProvider

pytestmark = pytest.mark.live
UA = "JarvisTradingPlatform/1.0 (tests)"
REG = InstrumentRegistry()


async def test_coinbase_rest_and_websocket():
    p = CoinbaseProvider(UA)
    btc = REG.get("BTC-USD")
    candles = await p.fetch_candles(btc, "1h")
    assert len(candles) >= 200 and candles[-1].ts > time.time() - 3 * 3600
    assert all(c.low <= min(c.open, c.close) and c.high >= max(c.open, c.close) for c in candles)
    hist = await p.fetch_candles(btc, "1h", start=int(time.time()) - 20 * 86400, end=int(time.time()))
    assert len(hist) >= 20 * 24 - 5                                   # paginated beyond the 300-bucket limit
    q = await p.fetch_quote(btc)
    assert q.bid <= q.ask and abs(q.mid - candles[-1].close) / q.mid < 0.05
    meta = await p.fetch_meta(REG.get("PAXG-USD"))
    assert meta["size_increment"] > 0
    ticks = []

    async def on_quote(qq):
        ticks.append(qq)
        if len(ticks) >= 3:
            raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(p.stream_quotes([btc, REG.get("ETH-USD")], on_quote), timeout=30)
    assert ticks and ticks[0].source == "coinbase"
    await p.close()


async def test_kraken_fallback():
    p = KrakenProvider(UA)
    qs = await p.fetch_quotes([REG.get("BTC-USD"), REG.get("DOGE-USD"), REG.get("LTC-USD")])
    assert set(qs) == {"BTC-USD", "DOGE-USD", "LTC-USD"}
    c = await p.fetch_candles(REG.get("ETH-USD"), "6h", limit=50)
    assert len(c) >= 40 and all(x.ts % 21600 == 0 for x in c)
    await p.close()


async def test_intelligence_sources(tmp_path):
    from jarvis.db.base import make_engine, make_sessionmaker, run_migrations
    from jarvis.intel.econ_calendar import EconomicCalendar
    from jarvis.intel.fear_greed import FearGreedIndex
    from jarvis.intel.fundamentals import FundamentalsService
    from jarvis.intel.news import NewsService, parse_feeds
    eng = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'live.db'}")
    await run_migrations(eng)
    sm = make_sessionmaker(eng)
    news = NewsService(sm, REG, UA, parse_feeds(None))
    items = await news.poll()
    ok = [k for k, v in news.feed_status.items() if v["ok"]]
    assert len(ok) >= 3 and len(items) >= 10, news.feed_status
    cal = EconomicCalendar(sm, UA)
    assert await cal.refresh(force=True) and cal.events
    fg = FearGreedIndex(UA)
    await fg.refresh(force=True)
    assert fg.latest and 0 <= fg.latest["value"] <= 100
    f = FundamentalsService(UA, os.environ.get("JARVIS_SEC_USER_AGENT"))
    await f.refresh_crypto(REG.all(), force=True)
    assert (await f.analyze(REG.get("ETH-USD")))["coverage"]
    for c in (news, cal, fg, f):
        await c.close()
    await eng.dispose()


async def test_full_platform_live_for_45_seconds(tmp_path):
    """Boot the real application against live data and let all 15 agents work."""
    from jarvis.app_state import AppState
    from tests.conftest import make_config
    app = AppState(make_config(tmp_path, start_agents=True))
    await app.startup()
    try:
        await asyncio.sleep(45)
        assert app.runtime_active
        assert len(app.market.quotes) >= 8                          # live prices for the default watchlist
        assert all(a.error_count == 0 for a in app.supervisor.agents.values()), \
            {a.name: a.last_error for a in app.supervisor.agents.values() if a.error_count}
        assert app.supervisor.get("research").memory.get("scan")["rows"]
        assert app.supervisor.get("news").metrics.get("new_items", 0) >= 0
        assert app.last_health and app.last_health["status"] in ("ok", "degraded")
        assert app.market.feed_status()["coinbase"]["mode"] == "streaming"
    finally:
        await app.shutdown()
