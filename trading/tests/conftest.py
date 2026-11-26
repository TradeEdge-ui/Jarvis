"""Test harness.

* ``ReplayProvider`` — a market-data test double that serves REAL recorded Coinbase candles from tests/fixtures
  (no synthetic prices). Quotes are injected explicitly by tests through the same path live ticks take.
* ``no_network`` — every outbound HTTP call is intercepted (respx); known hosts answer with recorded real payloads,
  anything else fails the test. Live-network tests live in test_live.py and are opt-in (``pytest -m live``).
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
import respx

from jarvis.config import Config
from jarvis.market.instruments import Instrument, tf_seconds
from jarvis.market.providers.base import Candle, MarketDataProvider, ProviderError, Quote

FIX = Path(__file__).parent / "fixtures"


def load_candles(name: str) -> list[list[float]]:
    return json.loads((FIX / name).read_text())["candles"]


SERIES = {"BTC-USD": "btc_usd_1h.json", "ETH-USD": "eth_usd_1h.json", "SOL-USD": "sol_usd_1h.json"}


class ReplayProvider(MarketDataProvider):
    """Serves recorded real 1h candles (and 6h/1d aggregates). A per-symbol cursor lets a test 'stop time' at a bar."""

    name = "coinbase"

    def __init__(self):
        self.data = {s: load_candles(f) for s, f in SERIES.items()}
        self.cursor: dict[str, int] = {}
        self.calls = 0

    def upto(self, symbol: str) -> list[list[float]]:
        rows = self.data[symbol]
        return rows[: self.cursor.get(symbol, len(rows))]

    async def fetch_candles(self, inst: Instrument, timeframe: str, start=None, end=None, limit=300):
        self.calls += 1
        if inst.symbol not in self.data:
            raise ProviderError(f"no recorded data for {inst.symbol}")
        rows = self.upto(inst.symbol)
        if timeframe != "1h":
            tfs = tf_seconds(timeframe)
            if tfs < 3600:
                raise ProviderError(f"recorded fixtures are hourly; {timeframe} unavailable")
            agg: dict[int, list[float]] = {}
            for r in rows:
                b = int(r[0]) - int(r[0]) % tfs
                if b not in agg:
                    agg[b] = [b, r[1], r[2], r[3], r[4], r[5]]
                else:
                    a = agg[b]
                    a[2], a[3], a[4], a[5] = max(a[2], r[2]), min(a[3], r[3]), r[4], a[5] + r[5]
            rows = [agg[k] for k in sorted(agg)]
        if start is not None:
            rows = [r for r in rows if r[0] >= start and (end is None or r[0] < end)]
            return [Candle(int(r[0]), *map(float, r[1:6])) for r in rows]
        return [Candle(int(r[0]), *map(float, r[1:6])) for r in rows[-1000:]]

    async def fetch_quote(self, inst: Instrument) -> Quote:
        last = self.upto(inst.symbol)[-1]
        px = float(last[4])
        return Quote(inst.symbol, px * 0.99995, px * 1.00005, px, time.time(), self.name)

    async def stream_quotes(self, insts, on_quote, on_status=None):
        if on_status:
            on_status("streaming")
        await asyncio.Event().wait()     # tests inject quotes explicitly


def make_config(tmp_path: Path, **overrides) -> Config:
    base = dict(_env_file=None, env="test", data_dir=tmp_path / "data", secret_key="test-secret-key-not-for-production",
                live_data=True, start_agents=False, llm_enabled=False, anthropic_api_key=None, oanda_api_token=None,
                oanda_account_id=None, alpaca_api_key_id=None, alpaca_api_secret_key=None, sec_user_agent=None,
                admin_username="owner", admin_password="correct-horse-battery-9", timezone="UTC")
    base.update(overrides)
    return Config(**base)


def _routes(router: respx.MockRouter) -> None:
    rss = (FIX / "rss_coindesk.xml").read_bytes()
    fed = (FIX / "rss_fed.xml").read_bytes()
    router.get("https://www.coindesk.com/arc/outboundfeeds/rss").respond(200, content=rss)
    router.get("https://cointelegraph.com/rss").respond(200, content=rss)
    router.get("https://feeds.content.dowjones.io/public/rss/mw_topstories").respond(200, content=fed)
    router.get("https://www.federalreserve.gov/feeds/press_all.xml").respond(200, content=fed)
    router.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json").respond(200, content=(FIX / "ff_calendar.json").read_bytes())
    router.get(url__startswith="https://api.alternative.me/fng/").respond(200, content=(FIX / "fear_greed.json").read_bytes())
    router.get(url__startswith="https://api.coingecko.com/api/v3/coins/markets").respond(
        200, content=(FIX / "coingecko_markets.json").read_bytes())


@pytest.fixture(autouse=True)
def no_network(request):
    if request.node.get_closest_marker("live"):
        yield None
        return
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        _routes(router)
        yield router


async def start_runtime(app, cycles: bool = False, symbols=("BTC-USD", "ETH-USD", "SOL-USD")):
    """Start market data + agents. With cycles=False only the agents' inbox workers run (deterministic tests)."""
    await app.settings.update("trading", {"watchlist": list(symbols)}, "test")
    ts = app.settings.trading
    await app.market.start(list(symbols), {ts.timeframe, ts.trend_timeframe, "1h"})
    if not cycles:
        for a in app.supervisor.agents.values():
            a.interval = None
    await app.supervisor.start()
    app.runtime_active = True


async def inject_price(app, symbol: str, price: float, spread_bps: float = 1.0):
    half = price * spread_bps / 2e4
    await app.market.inject_quote(Quote(symbol, price - half, price + half, price, time.time(), "coinbase"))


@pytest.fixture
async def app(tmp_path):
    from jarvis.app_state import AppState
    state = AppState(make_config(tmp_path), providers={"coinbase": ReplayProvider()})
    await state.startup()
    yield state
    await state.shutdown()


@pytest.fixture
def replay():
    return ReplayProvider()


__all__ = ["ReplayProvider", "make_config", "start_runtime", "inject_price", "load_candles", "httpx"]
