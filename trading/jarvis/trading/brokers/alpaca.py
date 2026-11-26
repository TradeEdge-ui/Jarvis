"""Alpaca **Paper** trading broker (US equities/ETFs, bracket orders). The live endpoint is refused."""
from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import Order, SystemKV
from jarvis.market.instruments import InstrumentRegistry
from jarvis.market.providers.base import HttpClient, ProviderError
from jarvis.timeutil import parse_iso, utcnow
from jarvis.trading.brokers.base import BrokerAccount, BrokerPosition, OrderRequest, OrderResult
from jarvis.trading.brokers.external import ExternalBroker

log = logging.getLogger("jarvis.alpaca")
PAPER_REST = "https://paper-api.alpaca.markets"


def assert_paper(url: str) -> None:
    if url.rstrip("/") != PAPER_REST:
        raise RuntimeError("Alpaca live trading is not allowed: JARVIS only trades on paper-api.alpaca.markets")


class AlpacaPaperBroker(ExternalBroker):
    name = "alpaca"
    sandbox = True

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], registry: InstrumentRegistry, user_agent: str,
                 key_id: str, secret: str, rest_url: str = PAPER_REST, fill_wait_seconds: float = 10.0):
        assert_paper(rest_url)
        super().__init__(sessionmaker)
        self.registry = registry
        self.fill_wait = fill_wait_seconds
        self.http = HttpClient(user_agent, base_url=rest_url, headers={
            "APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret, "Content-Type": "application/json"})
        self.last_sync: str | None = None

    async def start(self) -> None:
        try:
            await self.http.get_json("/v2/account")
            self.connected = True
        except Exception as e:
            self.connected = False
            self.last_error = str(e)[:300]
            log.warning("Alpaca paper account unreachable: %s", e)
        async with self._sm() as s:
            row = await s.get(SystemKV, "alpaca_last_sync")
        self.last_sync = row.value if row else utcnow().isoformat()

    async def clock(self) -> dict | None:
        try:
            return await self.http.get_json("/v2/clock")
        except Exception:
            return None

    async def calendar(self, start: str, end: str) -> list[dict]:
        try:
            return await self.http.get_json("/v2/calendar", params={"start": start, "end": end})
        except Exception:
            return []

    async def account(self) -> BrokerAccount:
        try:
            a = await self.http.get_json("/v2/account")
            pos = await self.http.get_json("/v2/positions")
            self.connected = True
        except Exception as e:
            self.connected = False
            self.last_error = str(e)[:300]
            return BrokerAccount(self.name, "USD", 0, 0, 0, 0, 0, 0, None, connected=False, error=self.last_error)
        unreal = sum(float(p.get("unrealized_pl") or 0) for p in pos)
        from sqlalchemy import func
        from jarvis.db.models import Trade
        async with self._sm() as s:
            realized = (await s.execute(select(func.coalesce(func.sum(Trade.pnl), 0.0))
                                        .where(Trade.broker == self.name))).scalar() or 0.0
        equity = float(a["equity"])
        return BrokerAccount(broker=self.name, currency=a.get("currency", "USD"), cash=float(a["cash"]), equity=equity,
                             buying_power=min(equity, float(a.get("buying_power", equity))), realized_pnl=float(realized),
                             unrealized_pnl=unreal, fees_paid=0.0, starting_balance=None)

    async def _protection(self) -> dict[str, tuple[float | None, float | None]]:
        out: dict[str, tuple[float | None, float | None]] = {}
        try:
            orders = await self.http.get_json("/v2/orders", params={"status": "open", "nested": "true", "limit": 500})
        except ProviderError:
            return out
        for o in orders:
            legs = [o] + (o.get("legs") or [])
            sl = next((float(x["stop_price"]) for x in legs if x.get("type") in ("stop", "stop_limit") and x.get("stop_price")), None)
            tp = next((float(x["limit_price"]) for x in legs if x.get("type") == "limit" and x.get("limit_price")), None)
            if sl or tp:
                out[o["symbol"]] = (sl, tp)
        return out

    async def positions(self) -> list[BrokerPosition]:
        rows = await self.http.get_json("/v2/positions")
        prot = await self._protection()
        mirror = await self._mirror_positions()
        out = []
        for p in rows:
            qty = float(p["qty"]) * (-1 if p.get("side") == "short" else 1) if float(p["qty"]) > 0 else float(p["qty"])
            m = mirror.get(p["symbol"])
            sl, tp = prot.get(p["symbol"], (None, None))
            out.append(BrokerPosition(broker=self.name, symbol=p["symbol"], qty=qty, avg_price=float(p["avg_entry_price"]),
                                      market_price=float(p.get("current_price") or 0) or None,
                                      unrealized_pnl=float(p.get("unrealized_pl") or 0), stop_loss=sl, take_profit=tp,
                                      opened_at=m.opened_at if m else None, strategy=m.strategy if m else None,
                                      decision_id=m.decision_id if m else None, asset_class="equity"))
        await self._sync_mirror({p.symbol: (p.qty, p.avg_price) for p in out})
        return out

    async def _wait_fill(self, broker_id: str) -> dict:
        o: dict = {}
        deadline = asyncio.get_running_loop().time() + self.fill_wait
        while True:
            o = await self.http.get_json(f"/v2/orders/{broker_id}")
            if o.get("status") in ("filled", "canceled", "rejected", "expired") or \
                    asyncio.get_running_loop().time() > deadline:
                return o
            await asyncio.sleep(0.5)

    async def place_order(self, req: OrderRequest) -> OrderResult:
        inst = self.registry.get(req.symbol)
        qty = inst.round_qty(req.qty)
        if qty <= 0:
            return OrderResult(False, "rejected", message="quantity rounds to zero", broker=self.name)
        body: dict = {"symbol": req.symbol, "qty": str(int(qty)) if qty == int(qty) else str(qty), "side": req.side,
                      "type": "market", "time_in_force": "day", "client_order_id": req.client_order_id}
        if not req.reduce_only and req.stop_loss and req.take_profit:
            body.update(order_class="bracket", take_profit={"limit_price": f"{req.take_profit:.2f}"},
                        stop_loss={"stop_price": f"{req.stop_loss:.2f}"})
        elif not req.reduce_only and req.stop_loss:
            body.update(order_class="oto", stop_loss={"stop_price": f"{req.stop_loss:.2f}"})
        local = await self._record_order(req, qty, "submitted", None)
        try:
            o = (await self.http.request("POST", "/v2/orders", content=json.dumps(body), retries=0)).json()
        except ProviderError as e:
            await self._status(local.id, "rejected", str(e)[:300], None)
            return OrderResult(False, "rejected", order_id=local.id, message=str(e)[:300], broker=self.name)
        o = await self._wait_fill(o["id"])
        status = o.get("status")
        if status == "filled":
            price, filled = float(o["filled_avg_price"]), float(o["filled_qty"])
            await self._status(local.id, "filled", None, o["id"])
            await self._record_fill(local.id, req.symbol, req.side, filled, price, 0.0,
                                    "close" if req.reduce_only else "entry", req.decision_id, req.strategy,
                                    stop_loss=req.stop_loss, take_profit=req.take_profit)
            return OrderResult(True, "filled", order_id=local.id, filled_qty=filled, avg_price=price, broker=self.name,
                               broker_order_id=o["id"], message=f"Alpaca paper filled {req.side} {filled} {req.symbol} @ {price}")
        if status in ("canceled", "rejected", "expired"):
            await self._status(local.id, "rejected", f"Alpaca status {status}", o["id"])
            return OrderResult(False, "rejected", order_id=local.id, message=f"Alpaca: {status}", broker=self.name)
        await self._status(local.id, "open", f"Alpaca status {status} (queued until market open)", o["id"])
        return OrderResult(True, "accepted", order_id=local.id, broker=self.name, broker_order_id=o["id"],
                           message=f"Alpaca accepted the order ({status}); it will fill when the market is open")

    async def _status(self, order_id: int, status: str, reason: str | None, broker_id: str | None) -> None:
        async with self._sm() as s:
            o = await s.get(Order, order_id)
            o.status = status
            o.reason = reason
            if broker_id:
                o.broker_order_id = broker_id
            o.updated_at = utcnow()
            await s.commit()

    async def close_position(self, symbol: str, reason: str = "close", decision_id: int | None = None) -> OrderResult | None:
        pos = next((p for p in await self.positions() if p.symbol == symbol), None)
        if pos is None:
            return None
        side = "sell" if pos.qty > 0 else "buy"
        req = OrderRequest(symbol=symbol, side=side, qty=abs(pos.qty), reduce_only=True, source=reason,
                           decision_id=decision_id, reason=reason)
        local = await self._record_order(req, abs(pos.qty), "submitted", None)
        try:
            o = (await self.http.request("DELETE", f"/v2/positions/{symbol}", retries=0)).json()
        except ProviderError as e:
            await self._status(local.id, "rejected", str(e)[:300], None)
            return OrderResult(False, "rejected", order_id=local.id, message=str(e)[:300], broker=self.name)
        o = await self._wait_fill(o["id"])
        if o.get("status") != "filled":
            await self._status(local.id, "open", f"Alpaca status {o.get('status')}", o["id"])
            return OrderResult(True, "accepted", order_id=local.id, broker=self.name, broker_order_id=o["id"],
                               message="close order queued at Alpaca")
        await self._status(local.id, "filled", None, o["id"])
        await self._record_fill(local.id, symbol, side, float(o["filled_qty"]), float(o["filled_avg_price"]), 0.0,
                                reason, decision_id)
        return OrderResult(True, "filled", order_id=local.id, filled_qty=float(o["filled_qty"]),
                           avg_price=float(o["filled_avg_price"]), broker=self.name, broker_order_id=o["id"])

    async def sync(self) -> None:
        """Record bracket legs (stop/target) and queued orders that filled at Alpaca since the last sync."""
        params = {"status": "closed", "nested": "true", "direction": "asc", "limit": 200}
        if self.last_sync:
            params["after"] = self.last_sync
        orders = await self.http.get_json("/v2/orders", params=params)
        async with self._sm() as s:
            known = set((await s.execute(select(Order.broker_order_id).where(Order.broker == self.name,
                                                                              Order.status == "filled"))).scalars())
            pending = {o.broker_order_id: o for o in (await s.execute(select(Order).where(
                Order.broker == self.name, Order.status == "open"))).scalars()}
        newest = self.last_sync
        for o in orders:
            for leg in [o] + (o.get("legs") or []):
                if leg.get("status") != "filled" or leg["id"] in known:
                    continue
                local = pending.get(leg["id"])
                reason = "entry" if leg is o and not (local and local.reduce_only) else (
                    "stop_loss" if leg.get("type") in ("stop", "stop_limit") else
                    "take_profit" if leg.get("type") == "limit" else "close")
                await self._record_fill(local.id if local else None, leg["symbol"], leg["side"], float(leg["filled_qty"]),
                                        float(leg["filled_avg_price"]), 0.0, reason, local.decision_id if local else None)
                known.add(leg["id"])
            ts = o.get("updated_at") or o.get("filled_at")
            if ts and (newest is None or parse_iso(ts) > parse_iso(newest)):
                newest = ts
        if newest and newest != self.last_sync:
            self.last_sync = newest
            async with self._sm() as s:
                row = await s.get(SystemKV, "alpaca_last_sync")
                if row:
                    row.value = newest
                else:
                    s.add(SystemKV(key="alpaca_last_sync", value=newest))
                await s.commit()

    async def close(self) -> None:
        await self.http.aclose()
