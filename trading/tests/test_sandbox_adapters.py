"""Contract tests for the broker sandboxes, built from the documented OANDA v20 and Alpaca v2 response shapes.
(Live verification needs the owner's practice/paper keys — see docs/TESTING.md.)"""
import json
import re

import httpx
import pytest
from sqlalchemy import select

from jarvis.db.base import make_engine, make_sessionmaker, run_migrations
from jarvis.db.models import Trade
from jarvis.market.instruments import InstrumentRegistry
from jarvis.market.providers.oanda import OandaProvider
from jarvis.trading.brokers.alpaca import AlpacaPaperBroker
from jarvis.trading.brokers.base import OrderRequest
from jarvis.trading.brokers.oanda import OandaPracticeBroker

OANDA = "https://api-fxpractice.oanda.com/v3/accounts/101-001-1234567-001"
ALPACA = "https://paper-api.alpaca.markets"


@pytest.fixture
async def sm(tmp_path):
    eng = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'a.db'}")
    await run_migrations(eng)
    yield make_sessionmaker(eng)
    await eng.dispose()


def test_live_endpoints_are_refused():
    with pytest.raises(RuntimeError):
        OandaProvider("t", "tok", "acct", rest_url="https://api-fxtrade.oanda.com")
    with pytest.raises(RuntimeError):
        OandaPracticeBroker(None, InstrumentRegistry(oanda=True), "t", "tok", "acct", rest_url="https://api-fxtrade.oanda.com")
    with pytest.raises(RuntimeError):
        AlpacaPaperBroker(None, InstrumentRegistry(alpaca=True), "t", "k", "s", rest_url="https://api.alpaca.markets")


async def test_oanda_market_order_with_bracket_and_close(sm, no_network):
    reg = InstrumentRegistry(oanda=True)
    sent = {}

    def order(request: httpx.Request):
        sent["body"] = json.loads(request.content)
        sent["auth"] = request.headers["authorization"]
        return httpx.Response(201, json={
            "orderCreateTransaction": {"id": "6356"},
            "orderFillTransaction": {"id": "6357", "orderID": "6356", "instrument": "XAU_USD", "units": "3",
                                     "price": "2650.125", "pl": "0.0000", "commission": "0.0000",
                                     "halfSpreadCost": "0.4500", "tradeOpened": {"tradeID": "6357", "units": "3"}},
            "lastTransactionID": "6358"})
    no_network.get(f"{OANDA}/summary").respond(200, json={"account": {"lastTransactionID": "6355", "NAV": "100000",
                                                                       "balance": "100000", "marginRate": "0.05",
                                                                       "marginAvailable": "100000", "currency": "USD"}})
    no_network.post(f"{OANDA}/orders").mock(side_effect=order)
    b = OandaPracticeBroker(sm, reg, "test", "practice-token", "101-001-1234567-001")
    await b.start()
    assert b.connected and b.last_txn == "6355"
    fills = []
    b.on_fill(lambda ev: _append(fills, ev))
    r = await b.place_order(OrderRequest("XAU_USD", "buy", 3, stop_loss=2600.0, take_profit=2750.0, decision_id=4))
    assert r.ok and r.avg_price == 2650.125 and r.broker == "oanda"
    o = sent["body"]["order"]
    assert o["type"] == "MARKET" and o["units"] == "3" and o["stopLossOnFill"]["price"] == "2600.00"
    assert o["takeProfitOnFill"]["price"] == "2750.00" and sent["auth"] == "Bearer practice-token"
    assert fills and fills[0].reason == "entry"
    # broker-side stop-loss detected through the transaction stream
    no_network.get(f"{OANDA}/transactions/sinceid").respond(200, json={"transactions": [
        {"type": "ORDER_FILL", "reason": "STOP_LOSS_ORDER", "instrument": "XAU_USD", "units": "-3", "price": "2600.000",
         "commission": "0.0", "tradesClosed": [{"tradeID": "6357", "units": "-3", "realizedPL": "-150.3750"}]}],
        "lastTransactionID": "6400"})
    await b.sync()
    assert b.last_txn == "6400" and fills[-1].reason == "stop_loss" and fills[-1].realized_pnl == pytest.approx(-150.375)
    async with sm() as s:
        t = (await s.execute(select(Trade))).scalar()
    assert t.broker == "oanda" and t.pnl == pytest.approx(-150.375) and t.exit_reason == "stop_loss"
    await b.close()


async def test_oanda_rejection_is_reported(sm, no_network):
    no_network.get(f"{OANDA}/summary").respond(200, json={"account": {"lastTransactionID": "1"}})
    no_network.post(f"{OANDA}/orders").respond(201, json={"orderCancelTransaction": {"reason": "INSUFFICIENT_MARGIN"},
                                                          "lastTransactionID": "2"})
    b = OandaPracticeBroker(sm, InstrumentRegistry(oanda=True), "t", "tok", "101-001-1234567-001")
    await b.start()
    r = await b.place_order(OrderRequest("EUR_USD", "sell", 1000, stop_loss=1.2, take_profit=1.0))
    assert not r.ok and "INSUFFICIENT_MARGIN" in r.message



async def test_oanda_protection_update_sets_both_orders(sm, no_network):
    """PUT /trades/{id}/orders carries the new stop and target; a removed target is sent as null (OANDA cancels it)."""
    no_network.get(f"{OANDA}/summary").respond(200, json={"account": {"lastTransactionID": "1"}})
    no_network.get(f"{OANDA}/openTrades").respond(200, json={"trades": [
        {"id": "6357", "instrument": "XAU_USD", "currentUnits": "3", "price": "2650.125"},
        {"id": "6360", "instrument": "EUR_USD", "currentUnits": "-1000", "price": "1.08500"}], "lastTransactionID": "6400"})
    bodies = []

    def put(request: httpx.Request):
        bodies.append((request.url.path.rsplit("/", 2)[-2], json.loads(request.content)))
        return httpx.Response(200, json={"lastTransactionID": "6401"})
    no_network.put(url__regex=re.escape(OANDA) + r"/trades/\d+/orders").mock(side_effect=put)
    b = OandaPracticeBroker(sm, InstrumentRegistry(oanda=True), "t", "tok", "101-001-1234567-001")
    await b.start()
    assert await b.update_protection("XAU_USD", 2620.0, 2760.0)
    assert bodies[-1] == ("6357", {"stopLoss": {"price": "2620.00", "timeInForce": "GTC"},
                                   "takeProfit": {"price": "2760.00", "timeInForce": "GTC"}})
    assert await b.update_protection("XAU_USD", 2630.0, None)
    assert bodies[-1][1]["takeProfit"] is None and bodies[-1][1]["stopLoss"]["price"] == "2630.00"
    assert not await b.update_protection("GBP_USD", 1.3, None)       # no open trade on that instrument
    assert len(bodies) == 2
    await b.close()

async def test_alpaca_bracket_order_fill(sm, no_network):
    sent = {}

    def create(request):
        sent["body"] = json.loads(request.content)
        sent["key"] = request.headers["apca-api-key-id"]
        return httpx.Response(200, json={"id": "ord-1", "status": "accepted"})
    no_network.get(f"{ALPACA}/v2/account").respond(200, json={"cash": "100000", "equity": "100000", "buying_power": "200000"})
    no_network.post(f"{ALPACA}/v2/orders").mock(side_effect=create)
    no_network.get(f"{ALPACA}/v2/orders/ord-1").respond(200, json={"id": "ord-1", "status": "filled", "filled_qty": "10",
                                                                   "filled_avg_price": "231.45", "symbol": "AAPL"})
    b = AlpacaPaperBroker(sm, InstrumentRegistry(alpaca=True), "t", "key-id", "secret", fill_wait_seconds=2)
    await b.start()
    r = await b.place_order(OrderRequest("AAPL", "buy", 10, stop_loss=225.0, take_profit=245.0))
    assert r.ok and r.avg_price == 231.45
    body = sent["body"]
    assert body["order_class"] == "bracket" and body["stop_loss"]["stop_price"] == "225.00"
    assert body["take_profit"]["limit_price"] == "245.00" and body["qty"] == "10" and sent["key"] == "key-id"


async def _append(lst, ev):
    lst.append(ev)
