"""OANDA fxTrade **Practice** broker (v20 REST). Real-money endpoints are refused at construction."""
from __future__ import annotations

import json
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import SystemKV
from jarvis.market.instruments import InstrumentRegistry
from jarvis.market.providers.base import HttpClient, ProviderError
from jarvis.market.providers.oanda import PRACTICE_REST, assert_practice
from jarvis.trading.brokers.base import BrokerAccount, BrokerPosition, OrderRequest, OrderResult
from jarvis.trading.brokers.external import ExternalBroker

log = logging.getLogger("jarvis.oanda")
CLOSE_REASONS = {"STOP_LOSS_ORDER": "stop_loss", "TAKE_PROFIT_ORDER": "take_profit",
                 "TRAILING_STOP_LOSS_ORDER": "stop_loss", "MARKET_ORDER_TRADE_CLOSE": "close",
                 "MARKET_ORDER_POSITION_CLOSEOUT": "close", "MARGIN_CLOSEOUT": "margin_closeout"}


def _fmt(value: float, increment: float) -> str:
    decimals = 0
    inc = increment
    while inc < 1 and decimals < 10:
        inc *= 10
        decimals += 1
    return f"{value:.{decimals}f}"


class OandaPracticeBroker(ExternalBroker):
    name = "oanda"
    sandbox = True

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], registry: InstrumentRegistry, user_agent: str,
                 token: str, account_id: str, rest_url: str = PRACTICE_REST):
        assert_practice(rest_url)
        super().__init__(sessionmaker)
        self.registry = registry
        self.account_id = account_id
        self.http = HttpClient(user_agent, base_url=rest_url, headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept-Datetime-Format": "UNIX"})
        self.last_txn: str | None = None

    def _p(self, path: str) -> str:
        return f"/v3/accounts/{self.account_id}{path}"

    async def start(self) -> None:
        async with self._sm() as s:
            row = await s.get(SystemKV, "oanda_last_txn")
        try:
            summary = (await self.http.get_json(self._p("/summary")))["account"]
            self.connected = True
            self.last_txn = row.value if row else summary.get("lastTransactionID") if isinstance(summary, dict) else None
            if row is None and self.last_txn:
                await self._save_txn()
        except Exception as e:
            self.connected = False
            self.last_error = str(e)[:300]
            log.warning("OANDA practice account unreachable: %s", e)

    async def _save_txn(self) -> None:
        async with self._sm() as s:
            row = await s.get(SystemKV, "oanda_last_txn")
            if row:
                row.value = self.last_txn
            else:
                s.add(SystemKV(key="oanda_last_txn", value=self.last_txn))
            await s.commit()

    async def account(self) -> BrokerAccount:
        try:
            a = (await self.http.get_json(self._p("/summary")))["account"]
            self.connected = True
        except Exception as e:
            self.connected = False
            self.last_error = str(e)[:300]
            return BrokerAccount(self.name, "USD", 0, 0, 0, 0, 0, 0, None, connected=False, error=self.last_error)
        nav = float(a["NAV"])
        margin_rate = float(a.get("marginRate") or 0) or None
        bp = float(a.get("marginAvailable", 0)) / margin_rate if margin_rate else nav
        return BrokerAccount(broker=self.name, currency=a.get("currency", "USD"), cash=float(a["balance"]), equity=nav,
                             buying_power=min(nav, bp), realized_pnl=float(a.get("pl", 0)),
                             unrealized_pnl=float(a.get("unrealizedPL", 0)),
                             fees_paid=-float(a.get("commission", 0)) - float(a.get("financing", 0)),
                             starting_balance=None)

    async def positions(self) -> list[BrokerPosition]:
        trades = (await self.http.get_json(self._p("/openTrades"))).get("trades", [])
        agg: dict[str, dict] = {}
        for t in trades:
            sym = t["instrument"]
            units = float(t["currentUnits"])
            a = agg.setdefault(sym, {"units": 0.0, "cost": 0.0, "upl": 0.0, "sl": None, "tp": None, "opened": None})
            a["units"] += units
            a["cost"] += units * float(t["price"])
            a["upl"] += float(t.get("unrealizedPL", 0))
            if t.get("stopLossOrder"):
                a["sl"] = float(t["stopLossOrder"]["price"])
            if t.get("takeProfitOrder"):
                a["tp"] = float(t["takeProfitOrder"]["price"])
        mirror = await self._mirror_positions()
        out = []
        for sym, a in agg.items():
            if abs(a["units"]) < 1e-12:
                continue
            avg = a["cost"] / a["units"]
            m = mirror.get(sym)
            out.append(BrokerPosition(broker=self.name, symbol=sym, qty=a["units"], avg_price=avg, market_price=None,
                                      unrealized_pnl=a["upl"], stop_loss=a["sl"], take_profit=a["tp"],
                                      opened_at=m.opened_at if m else None, strategy=m.strategy if m else None,
                                      decision_id=m.decision_id if m else None,
                                      asset_class=(self.registry.maybe(sym).asset_class if self.registry.maybe(sym) else "fx")))
        await self._sync_mirror({p.symbol: (p.qty, p.avg_price) for p in out})
        return out

    async def place_order(self, req: OrderRequest) -> OrderResult:
        inst = self.registry.get(req.symbol)
        qty = inst.round_qty(req.qty)
        if qty <= 0:
            return OrderResult(False, "rejected", message="quantity rounds to zero", broker=self.name)
        units = qty if req.side == "buy" else -qty
        order: dict = {"type": "MARKET", "instrument": inst.symbol, "units": _fmt(units, inst.size_increment),
                       "timeInForce": "FOK", "positionFill": "REDUCE_ONLY" if req.reduce_only else "DEFAULT",
                       "clientExtensions": {"id": req.client_order_id, "tag": "jarvis"}}
        if req.stop_loss and not req.reduce_only:
            order["stopLossOnFill"] = {"price": _fmt(req.stop_loss, inst.price_increment), "timeInForce": "GTC"}
        if req.take_profit and not req.reduce_only:
            order["takeProfitOnFill"] = {"price": _fmt(req.take_profit, inst.price_increment), "timeInForce": "GTC"}
        local = await self._record_order(req, qty, "submitted", None)
        try:
            r = await self.http.request("POST", self._p("/orders"), content=json.dumps({"order": order}), retries=0)
            d = r.json()
        except ProviderError as e:
            await self._set_status(local.id, "rejected", str(e)[:300])
            return OrderResult(False, "rejected", order_id=local.id, message=str(e)[:300], broker=self.name)
        fill = d.get("orderFillTransaction")
        if not fill:
            reason = (d.get("orderCancelTransaction") or {}).get("reason", "not filled")
            await self._set_status(local.id, "rejected", reason)
            return OrderResult(False, "rejected", order_id=local.id, message=f"OANDA: {reason}", broker=self.name)
        price = float(fill["price"])
        filled = abs(float(fill["units"]))
        fee = abs(float(fill.get("commission", 0))) + abs(float(fill.get("halfSpreadCost", 0)))
        self.last_txn = d.get("lastTransactionID", self.last_txn)
        await self._save_txn()
        await self._record_fill(local.id, inst.symbol, req.side, filled, price, fee,
                                "close" if req.reduce_only else "entry", req.decision_id, req.strategy,
                                realized_pnl=float(fill["pl"]) if req.reduce_only else None,
                                stop_loss=req.stop_loss, take_profit=req.take_profit)
        return OrderResult(True, "filled", order_id=local.id, filled_qty=filled, avg_price=price, fees=fee,
                           broker=self.name, broker_order_id=fill.get("orderID"),
                           message=f"OANDA practice filled {req.side} {filled} {inst.symbol} @ {price}")

    async def _set_status(self, order_id: int, status: str, reason: str) -> None:
        from jarvis.db.models import Order
        async with self._sm() as s:
            o = await s.get(Order, order_id)
            o.status, o.reason = status, reason
            await s.commit()

    async def close_position(self, symbol: str, reason: str = "close", decision_id: int | None = None) -> OrderResult | None:
        pos = next((p for p in await self.positions() if p.symbol == symbol), None)
        if pos is None:
            return None
        side = "sell" if pos.qty > 0 else "buy"
        body = {"longUnits": "ALL"} if pos.qty > 0 else {"shortUnits": "ALL"}
        req = OrderRequest(symbol=symbol, side=side, qty=abs(pos.qty), reduce_only=True, source=reason,
                           decision_id=decision_id, reason=reason)
        local = await self._record_order(req, abs(pos.qty), "submitted", None)
        try:
            d = (await self.http.request("PUT", self._p(f"/positions/{symbol}/close"), content=json.dumps(body),
                                         retries=0)).json()
        except ProviderError as e:
            await self._set_status(local.id, "rejected", str(e)[:300])
            return OrderResult(False, "rejected", order_id=local.id, message=str(e)[:300], broker=self.name)
        fill = d.get("longOrderFillTransaction") or d.get("shortOrderFillTransaction")
        if not fill:
            await self._set_status(local.id, "rejected", "close not filled")
            return OrderResult(False, "rejected", order_id=local.id, message="OANDA did not fill the close", broker=self.name)
        price, units = float(fill["price"]), abs(float(fill["units"]))
        self.last_txn = d.get("lastTransactionID", self.last_txn)
        await self._save_txn()
        await self._record_fill(local.id, symbol, side, units, price, abs(float(fill.get("commission", 0))), reason,
                                decision_id, realized_pnl=float(fill.get("pl", 0)))
        return OrderResult(True, "filled", order_id=local.id, filled_qty=units, avg_price=price, broker=self.name)

    async def update_protection(self, symbol: str, stop_loss: float | None, take_profit: float | None) -> bool:
        inst = self.registry.get(symbol)
        trades = (await self.http.get_json(self._p("/openTrades"))).get("trades", [])
        ok = False
        for t in trades:
            if t["instrument"] != symbol:
                continue
            # Sets the complete protection state: an omitted order is left alone by OANDA, null cancels it.
            body: dict = {"takeProfit": {"price": _fmt(take_profit, inst.price_increment), "timeInForce": "GTC"}
                          if take_profit else None}
            if stop_loss:
                body["stopLoss"] = {"price": _fmt(stop_loss, inst.price_increment), "timeInForce": "GTC"}
            await self.http.request("PUT", self._p(f"/trades/{t['id']}/orders"), content=json.dumps(body), retries=0)
            ok = True
        return ok

    async def sync(self) -> None:
        """Pick up stop-loss / take-profit / other closes executed by OANDA since the last seen transaction."""
        if not self.last_txn:
            return
        d = await self.http.get_json(self._p("/transactions/sinceid"), params={"id": self.last_txn})
        for t in d.get("transactions", []):
            if t.get("type") == "ORDER_FILL" and t.get("reason") in CLOSE_REASONS and t.get("tradesClosed"):
                units = sum(abs(float(x["units"])) for x in t["tradesClosed"])
                pnl = sum(float(x.get("realizedPL", 0)) for x in t["tradesClosed"])
                side = "buy" if float(t["units"]) > 0 else "sell"
                await self._record_fill(None, t["instrument"], side, units, float(t["price"]),
                                        abs(float(t.get("commission", 0))), CLOSE_REASONS[t["reason"]], None,
                                        realized_pnl=pnl)
        self.last_txn = d.get("lastTransactionID", self.last_txn)
        await self._save_txn()

    async def close(self) -> None:
        await self.http.aclose()
