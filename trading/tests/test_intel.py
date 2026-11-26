import json
from datetime import timedelta

import pytest

from jarvis.db.base import make_engine, make_sessionmaker, run_migrations
from jarvis.intel.econ_calendar import EconomicCalendar, EconEvent, affected_currencies
from jarvis.intel.fear_greed import FearGreedIndex
from jarvis.intel.fundamentals import FundamentalsService, score_crypto, score_equity
from jarvis.intel.news import Feed, NewsService, parse_feeds
from jarvis.intel.sentiment import SentimentScorer, clean_text
from jarvis.market.instruments import InstrumentRegistry, OANDA
from jarvis.timeutil import utcnow
from tests.conftest import FIX


@pytest.fixture
async def sm(tmp_path):
    eng = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'i.db'}")
    await run_migrations(eng)
    yield make_sessionmaker(eng)
    await eng.dispose()


def test_sentiment_lexicon_direction():
    s = SentimentScorer()
    assert s.score("Bitcoin surges to record high as ETF inflows soar") > 0.4
    assert s.score("Exchange hacked, $200 million stolen as prices plunge") < -0.4
    assert abs(s.score("Federal Reserve publishes meeting schedule")) < 0.3
    assert clean_text("<p>Hello &amp; <b>world</b></p>") == "Hello & world"


async def test_rss_parsing_tagging_dedupe_and_sentiment(sm):
    reg = InstrumentRegistry()
    svc = NewsService(sm, reg, "test", [Feed("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss", "crypto"),
                                         Feed("Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml", "macro")])
    new = await svc.poll()                            # served from recorded feeds by the no_network fixture
    assert len(new) >= 20
    assert all(n.title and n.url.startswith("http") for n in new)
    assert any("BTC-USD" in n.symbols for n in new)
    assert all(-1 <= n.sentiment <= 1 and 0 <= n.impact <= 1 for n in new)
    fed = [n for n in new if n.source == "Federal Reserve"]
    assert fed and all(n.impact >= 0.55 for n in fed)
    again = await svc.poll()
    assert again == []                                # de-duplicated by GUID/link hash
    s = await svc.symbol_sentiment("BTC-USD")
    assert s["items"] >= s["direct_items"] >= 1 and -1 <= s["score"] <= 1
    await svc.close()


def test_tagging_word_boundaries():
    svc = NewsService(None, InstrumentRegistry(), "test", [])
    syms, tags = svc.tag("Solana and Ether rally while the Fed signals a rate cut")
    assert "SOL-USD" in syms and "ETH-USD" in syms and "macro" in tags
    syms, _ = svc.tag("Consolidation continues in thin trading")       # 'sol' inside a word must not match
    assert "SOL-USD" not in syms


def test_custom_feed_spec():
    feeds = parse_feeds("A|https://a.example/rss|crypto;bad|http://insecure|x")
    assert [f.name for f in feeds] == ["A"]


async def test_economic_calendar_parse_upcoming_and_blackout(sm):
    cal = EconomicCalendar(sm, "test")
    assert await cal.refresh(force=True)
    assert len(cal.events) == len(json.loads((FIX / "ff_calendar.json").read_text()))
    ev = EconEvent("CPI m/m", "USD", utcnow() + timedelta(minutes=10), "High", "0.3%", "0.2%")
    cal.events = [ev, EconEvent("GDP", "EUR", utcnow() + timedelta(minutes=5), "High", "", "")]
    reg = InstrumentRegistry(oanda=True)
    assert cal.blackout(reg.get("BTC-USD"), 15) is ev          # crypto reacts to USD releases
    assert cal.blackout(reg.get("XAU_USD"), 15) is ev
    assert cal.blackout(reg.get("BTC-USD"), 5) is None
    assert cal.blackout(reg.get("EUR_USD"), 6).currency == "EUR"
    assert affected_currencies(next(i for i in OANDA if i.symbol == "USD_JPY")) == {"USD", "JPY"}
    cal2 = EconomicCalendar(sm, "test")
    await cal2.load_cached()                                    # persisted for restarts
    assert len(cal2.events) == len(json.loads((FIX / "ff_calendar.json").read_text()))
    await cal.close()


async def test_fear_greed_and_fundamentals():
    fg = FearGreedIndex("test")
    await fg.refresh()
    assert 0 <= fg.latest["value"] <= 100 and fg.latest["label"]
    f = FundamentalsService("test", None)
    reg = InstrumentRegistry()
    await f.refresh_crypto(reg.all())
    r = await f.analyze(reg.get("BTC-USD"))
    assert r["coverage"] and -1 <= r["score"] <= 1 and r["factors"]
    eq = await f.analyze(InstrumentRegistry(alpaca=True).get("AAPL"))
    assert not eq["coverage"] and "JARVIS_SEC_USER_AGENT" in eq["summary"]
    fx = await f.analyze(InstrumentRegistry(oanda=True).get("EUR_USD"))
    assert not fx["coverage"] and fx["confidence"] == 0       # no invented view
    await fg.close()
    await f.close()


def test_crypto_and_equity_scoring_are_explainable():
    m = json.loads((FIX / "coingecko_markets.json").read_text())[0]
    r = score_crypto(m)
    assert abs(sum(x["contribution"] for x in r["factors"]) - r["score"]) < 1e-6 or abs(r["score"]) == 1
    facts = {"entityName": "Example Corp", "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [
            {"start": "2024-01-01", "end": "2024-12-31", "val": 100.0, "form": "10-K", "fp": "FY"},
            {"start": "2025-01-01", "end": "2025-12-31", "val": 125.0, "form": "10-K", "fp": "FY"}]}},
        "NetIncomeLoss": {"units": {"USD": [
            {"start": "2025-01-01", "end": "2025-12-31", "val": 25.0, "form": "10-K", "fp": "FY"}]}}}}}
    e = score_equity(facts)
    names = {x["factor"] for x in e["factors"]}
    assert {"revenue growth YoY", "net margin"} <= names and e["score"] > 0
