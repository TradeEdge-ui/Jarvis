"""Shared persistence for sandbox brokers: every order/fill/trade executed at a venue is mirrored locally so the
history, analytics and audit trail are identical regardless of venue."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import Fill, Order, Position, Trade
from jarvis.timeutil import utcnow
from jarvis.trading.brokers.base import Broker, FillEvent, OrderRequest


class ExternalBroker(Broker):
    external = True

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]):
        super().__init__()
        self._sm = sessionmaker
        self.connected = False
        self.last_error: str | None = None

    async def _record_order(self, req: OrderRequest, qty: float, status: str, broker_order_id: str | None,
                            reason: str | None = None) -> Order:
        async with self._sm() as s:
            o = Order(client_order_id=req.client_order_id, broker=self.name, broker_order_id=broker_order_id,
                      decision_id=req.decision_id, symbol=req.symbol, side=req.side, type=req.type, quantity=qty,
                      limit_price=req.limit_price, stop_price=req.stop_price, stop_loss=req.stop_loss,
                      take_profit=req.take_profit, status=status, source=req.source, strategy=req.strategy,
                      reduce_only=req.reduce_only, reason=reason)
            s.add(o)
            await s.commit()
            await s.refresh(o)
            return o

    async def _record_fill(self, order_id: int | None, symbol: str, side: str, qty: float, price: float, fee: float,
                           reason: str, decision_id: int | None, strategy: str | None = None,
                           realized_pnl: float | None = None, stop_loss: float | None = None,
                           take_profit: float | None = None) -> FillEvent:
        """Apply a venue fill to the local position mirror; create a Trade when it reduces a position."""
        now = utcnow()
        signed = qty if side == "buy" else -qty
        trade_id = None
        realized = 0.0
        async with self._sm() as s:
            if order_id is not None:
                o = await s.get(Order, order_id)
                if o:
                    o.status, o.filled_qty, o.avg_fill_price, o.fees, o.updated_at = "filled", qty, price, fee, now
            pos = (await s.execute(select(Position).where(Position.broker == self.name, Position.symbol == symbol))).scalar()
            if pos is None or abs(pos.quantity) < 1e-12:
                pos = pos or Position(broker=self.name, symbol=symbol)
                pos.quantity, pos.avg_price, pos.entry_fees, pos.opened_at = signed, price, fee, now
                pos.strategy, pos.decision_id = strategy, decision_id
                pos.stop_loss, pos.take_profit = stop_loss, take_profit
                pos.initial_risk = qty * abs(price - stop_loss) if stop_loss else None
                s.add(pos)
            elif (pos.quantity > 0) == (signed > 0):
                nq = pos.quantity + signed
                pos.avg_price = (pos.avg_price * abs(pos.quantity) + price * qty) / abs(nq)
                pos.quantity = nq
                pos.entry_fees += fee
            else:
                d = 1 if pos.quantity > 0 else -1
                closing = min(qty, abs(pos.quantity))
                gross = d * closing * (price - pos.avg_price)
                entry_fee = pos.entry_fees * closing / abs(pos.quantity)
                pnl = realized_pnl if realized_pnl is not None else gross - entry_fee - fee
                realized = pnl
                t = Trade(broker=self.name, symbol=symbol, direction=d, quantity=closing, entry_price=pos.avg_price,
                          exit_price=price, entry_time=pos.opened_at, exit_time=now, pnl=pnl,
                          pnl_pct=gross / (closing * pos.avg_price) * 100 if pos.avg_price else 0.0,
                          fees=entry_fee + fee, r_multiple=(pnl / (pos.initial_risk * closing / abs(pos.quantity)))
                          if pos.initial_risk else None, strategy=pos.strategy, decision_id=pos.decision_id,
                          exit_reason=reason)
                s.add(t)
                await s.flush()
                trade_id = t.id
                decision_id = decision_id or pos.decision_id
                pos.entry_fees -= entry_fee
                pos.quantity -= d * closing
                if abs(pos.quantity) < 1e-12:
                    await s.delete(pos)
            if order_id is not None:
                s.add(Fill(order_id=order_id, ts=now, broker=self.name, symbol=symbol, side=side, quantity=qty,
                           price=price, fee=fee, realized_pnl=realized, reason=reason))
            await s.commit()
        ev = FillEvent(broker=self.name, order_id=order_id, symbol=symbol, side=side, qty=qty, price=price, fee=fee,
                       reason=reason, realized_pnl=realized, trade_id=trade_id, decision_id=decision_id)
        await self._emit(ev)
        return ev

    async def _mirror_positions(self) -> dict[str, Position]:
        async with self._sm() as s:
            rows = (await s.execute(select(Position).where(Position.broker == self.name))).scalars().all()
        return {r.symbol: r for r in rows}

    async def _sync_mirror(self, live: dict[str, tuple[float, float]]) -> None:
        """Make the local mirror match the venue (positions closed or changed outside JARVIS)."""
        async with self._sm() as s:
            rows = (await s.execute(select(Position).where(Position.broker == self.name))).scalars().all()
            for r in rows:
                if r.symbol not in live:
                    await s.delete(r)
                else:
                    r.quantity, r.avg_price = live[r.symbol]
            known = {r.symbol for r in rows}
            for sym, (q, p) in live.items():
                if sym not in known:
                    s.add(Position(broker=self.name, symbol=sym, quantity=q, avg_price=p, opened_at=utcnow(),
                                   strategy="external"))
            await s.commit()
