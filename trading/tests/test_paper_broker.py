import time

import pytest

from jarvis.db.base import make_engine, make_sessionmaker, run_migrations
from jarvis.db.models import Fill, Trade
from jarvis.market.instruments import InstrumentRegistry
from jarvis.market.providers.base import Quote
from jarvis.trading.brokers.base import OrderRequest
from jarvis.trading.brokers.paper import PaperBroker
from sqlalchemy import select


class Book:
    def __init__(self):
        self.q: dict[str, Quote] = {}

    def set(self, sym, bid, ask, age=0.0):
        q = Quote(sym, bid, ask, (bid + ask) / 2, time.time(), "test")
        q.received_at = time.time() - age
        self.q[sym] = q
        return q

    def __call__(self, sym):
        return self.q.get(sym)


@pytest.fixture
async def broker(tmp_path):
    eng = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'b.db'}")
    await run_migrations(eng)
    sm = make_sessionmaker(eng)
    book = Book()
    reg = InstrumentRegistry()
    b = PaperBroker(sm, reg, book, 100_000.0, fee_bps_fn=lambda i: 10.0, slippage_bps_fn=lambda: 2.0)
    await b.start()
    fills = []

    async def on_fill(ev):
        fills.append(ev)
    b.on_fill(on_fill)
    b.book, b.fills, b.sm = book, fills, sm
    yield b
    await eng.dispose()


async def equity_identity(b):
    a = await b.account()
    assert a.equity == pytest.approx(a.starting_balance + a.realized_pnl + a.unrealized_pnl, rel=1e-9, abs=1e-6)
    return a


async def test_market_buy_fills_at_ask_plus_slippage_with_fee(broker):
    broker.book.set("BTC-USD", 60_000.0, 60_001.0)
    r = await broker.place_order(OrderRequest("BTC-USD", "buy", 0.5, stop_loss=58_000, take_profit=64_000))
    assert r.ok and r.status == "filled"
    assert r.avg_price == pytest.approx(60_001.0 * 1.0002, abs=0.01)
    assert r.fees == pytest.approx(0.5 * r.avg_price * 0.001, rel=1e-9)
    a = await equity_identity(broker)
    assert a.cash == pytest.approx(100_000 - 0.5 * r.avg_price - r.fees)
    p = (await broker.positions())[0]
    assert p.qty == 0.5 and p.stop_loss == 58_000 and p.take_profit == 64_000


async def test_round_trip_profit_and_trade_record(broker):
    broker.book.set("ETH-USD", 1_700.0, 1_700.2)
    await broker.place_order(OrderRequest("ETH-USD", "buy", 10, stop_loss=1_600, take_profit=1_900))
    broker.book.set("ETH-USD", 1_800.0, 1_800.2)
    await equity_identity(broker)
    r = await broker.close_position("ETH-USD", "close")
    assert r.ok
    a = await equity_identity(broker)
    async with broker.sm() as s:
        t = (await s.execute(select(Trade))).scalar()
    assert t.direction == 1 and t.exit_reason == "close"
    gross = 10 * (t.exit_price - t.entry_price)
    assert t.pnl == pytest.approx(gross - t.fees)
    assert a.realized_pnl == pytest.approx(t.pnl)
    assert t.r_multiple == pytest.approx(t.pnl / (10 * (t.entry_price - 1_600)), rel=1e-6)
    assert not await broker.positions()


async def test_stop_loss_triggers_on_tick_and_fills_at_or_below_stop(broker):
    broker.book.set("BTC-USD", 60_000.0, 60_001.0)
    await broker.place_order(OrderRequest("BTC-USD", "buy", 0.2, stop_loss=59_000, take_profit=62_000, decision_id=7))
    q = broker.book.set("BTC-USD", 58_950.0, 58_951.0)     # gapped through the stop
    await broker.on_quote(q)
    assert not await broker.positions()
    ev = broker.fills[-1]
    assert ev.reason == "stop_loss" and ev.price <= 59_000 and ev.decision_id == 7 and ev.realized_pnl < 0
    await equity_identity(broker)


async def test_take_profit_triggers(broker):
    broker.book.set("SOL-USD", 70.0, 70.01)
    await broker.place_order(OrderRequest("SOL-USD", "buy", 100, stop_loss=68.0, take_profit=72.0))
    await broker.on_quote(broker.book.set("SOL-USD", 72.05, 72.06))
    assert broker.fills[-1].reason == "take_profit" and broker.fills[-1].price == pytest.approx(72.0)
    assert broker.fills[-1].realized_pnl > 0


async def test_trailing_stop_ratchets_and_exits(broker):
    broker.book.set("BTC-USD", 60_000.0, 60_001.0)
    await broker.place_order(OrderRequest("BTC-USD", "buy", 0.1, stop_loss=59_000, trailing_distance=500))
    await broker.on_quote(broker.book.set("BTC-USD", 61_000.0, 61_001.0))
    p = (await broker.positions())[0]
    assert p.stop_loss == pytest.approx(60_500.0)
    await broker.on_quote(broker.book.set("BTC-USD", 60_499.0, 60_500.0))
    assert broker.fills[-1].reason == "stop_loss" and broker.fills[-1].realized_pnl > 0   # locked-in gain


async def test_short_position_accounting_and_stop(broker):
    broker.book.set("ETH-USD", 1_700.0, 1_700.2)
    r = await broker.place_order(OrderRequest("ETH-USD", "sell", 5, stop_loss=1_750, take_profit=1_600))
    assert r.ok and r.avg_price == pytest.approx(1_700.0 * 0.9998)
    p = (await broker.positions())[0]
    assert p.qty == -5
    broker.book.set("ETH-USD", 1_650.0, 1_650.2)
    a = await equity_identity(broker)
    assert a.unrealized_pnl > 0
    await broker.on_quote(broker.book.set("ETH-USD", 1_760.0, 1_760.5))
    assert broker.fills[-1].reason == "stop_loss" and broker.fills[-1].side == "buy"
    await equity_identity(broker)


async def test_flip_through_zero_creates_trade_and_new_position(broker):
    broker.book.set("SOL-USD", 70.0, 70.01)
    await broker.place_order(OrderRequest("SOL-USD", "buy", 10))
    await broker.place_order(OrderRequest("SOL-USD", "sell", 25))
    p = (await broker.positions())[0]
    assert p.qty == pytest.approx(-15)
    async with broker.sm() as s:
        assert len((await s.execute(select(Trade))).scalars().all()) == 1
    await equity_identity(broker)


async def test_rejections(broker):
    broker.book.set("BTC-USD", 60_000.0, 60_001.0)
    r = await broker.place_order(OrderRequest("BTC-USD", "buy", 5))          # $300k > cash
    assert not r.ok and "insufficient" in r.message
    r = await broker.place_order(OrderRequest("BTC-USD", "sell", 0.1, reduce_only=True))
    assert not r.ok and "reduce-only" in r.message
    broker.book.set("ETH-USD", 1_700.0, 1_700.2, age=120)                     # stale price
    r = await broker.place_order(OrderRequest("ETH-USD", "buy", 1))
    assert not r.ok and "stale" in r.message
    r = await broker.place_order(OrderRequest("NOPE-USD", "buy", 1))
    assert not r.ok
    r = await broker.place_order(OrderRequest("BTC-USD", "buy", 1e-12))
    assert not r.ok and "rounds to zero" in r.message


async def test_limit_order_rests_then_fills(broker):
    broker.book.set("BTC-USD", 60_000.0, 60_001.0)
    r = await broker.place_order(OrderRequest("BTC-USD", "buy", 0.1, type="limit", limit_price=59_500, stop_loss=58_000))
    assert r.status == "accepted"
    await broker.on_quote(broker.book.set("BTC-USD", 59_800.0, 59_801.0))
    assert not await broker.positions()
    await broker.on_quote(broker.book.set("BTC-USD", 59_400.0, 59_401.0))
    p = (await broker.positions())[0]
    assert p.qty == 0.1 and p.avg_price == pytest.approx(59_500)


async def test_state_survives_restart(broker, tmp_path):
    broker.book.set("BTC-USD", 60_000.0, 60_001.0)
    await broker.place_order(OrderRequest("BTC-USD", "buy", 0.3, stop_loss=58_000))
    again = PaperBroker(broker.sm, InstrumentRegistry(), broker.book, 100_000.0, lambda i: 10.0, lambda: 2.0)
    await again.start()
    p = (await again.positions())[0]
    assert p.qty == 0.3 and p.stop_loss == 58_000
    async with broker.sm() as s:
        assert len((await s.execute(select(Fill))).scalars().all()) == 1
