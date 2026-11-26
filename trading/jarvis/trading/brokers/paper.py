"""Internal paper broker: simulated execution against LIVE market prices, fully persisted.

* Market orders fill immediately at the live ask (buy) / bid (sell) plus slippage; fees in bps of notional.
* Limit and stop orders rest until the live price crosses them.
* Positions carry stop-loss / take-profit / optional trailing stop, evaluated on every tick.
* Accounting: cash + Σ signed_qty × mark = equity; unrealised P&L is reported net of entry fees so that
  equity == starting balance + realised + unrealised holds exactly.
Nothing here can reach a real exchange.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import Account, Fill, Order, Position, Trade
from jarvis.market.instruments import Instrument, InstrumentRegistry
from jarvis.market.providers.base import Quote
from jarvis.timeutil import utcnow
from jarvis.trading.brokers.base import (Broker, BrokerAccount, BrokerPosition, FillEvent, OrderRequest,
                                         OrderResult)

log = logging.getLogger("jarvis.paper")
EPS = 1e-12
MAX_QUOTE_AGE = 60.0


class PaperBroker(Broker):
    name = "paper"
    sandbox = True

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], registry: InstrumentRegistry,
                 quote_fn: Callable[[str], Quote | None], starting_balance: float,
                 fee_bps_fn: Callable[[Instrument], float], slippage_bps_fn: Callable[[], float],
                 currency: str = "USD"):
        super().__init__()
        self._sm = sessionmaker
        self.registry = registry
        self._quote = quote_fn
        self.starting_balance = starting_balance
        self._fee_bps = fee_bps_fn
        self._slip_bps = slippage_bps_fn
        self.currency = currency
        self._lock = asyncio.Lock()
        self._positions: dict[str, dict] = {}       # symbol -> plain dict snapshot of Position
        self._resting: dict[int, dict] = {}         # order id -> snapshot of resting order
        self._trail_persist: dict[str, float] = {}

    # ------------------------------------------------------------------ state
    async def start(self) -> None:
        async with self._sm() as s:
            acct = await s.get(Account, self.name)
            if acct is None:
                s.add(Account(broker=self.name, currency=self.currency, cash=self.starting_balance,
                              starting_balance=self.starting_balance))
                await s.commit()
        await self._reload()

    async def _reload(self) -> None:
        async with self._sm() as s:
            pos = (await s.execute(select(Position).where(Position.broker == self.name))).scalars().all()
            orders = (await s.execute(select(Order).where(Order.broker == self.name,
                                                          Order.status == "open"))).scalars().all()
        self._positions = {p.symbol: _pos_dict(p) for p in pos}
        self._resting = {o.id: _order_dict(o) for o in orders}

    async def reset(self, starting_balance: float | None = None) -> None:
        """Wipe the paper account (admin action)."""
        async with self._lock:
            async with self._sm() as s:
                for model in (Position,):
                    for row in (await s.execute(select(model).where(model.broker == self.name))).scalars():
                        await s.delete(row)
                for row in (await s.execute(select(Order).where(Order.broker == self.name, Order.status == "open"))).scalars():
                    row.status = "cancelled"
                    row.reason = "account reset"
                acct = await s.get(Account, self.name)
                bal = starting_balance or self.starting_balance
                acct.cash = bal
                acct.starting_balance = bal
                acct.realized_pnl = 0.0
                acct.fees_paid = 0.0
                acct.updated_at = utcnow()
                await s.commit()
            await self._reload()

    def _mark(self, symbol: str, fallback: float) -> float:
        q = self._quote(symbol)
        return q.mid if q else fallback

    async def account(self) -> BrokerAccount:
        async with self._sm() as s:
            acct = await s.get(Account, self.name)
        mv = unreal = 0.0
        gross = 0.0
        for p in self._positions.values():
            m = self._mark(p["symbol"], p["avg_price"])
            mv += p["quantity"] * m
            gross += abs(p["quantity"]) * m
            unreal += p["quantity"] * (m - p["avg_price"]) - p["entry_fees"]
        equity = acct.cash + mv
        return BrokerAccount(broker=self.name, currency=acct.currency, cash=acct.cash, equity=equity,
                             buying_power=max(0.0, min(acct.cash, equity - gross)) if gross else max(0.0, acct.cash),
                             realized_pnl=acct.realized_pnl, unrealized_pnl=unreal, fees_paid=acct.fees_paid,
                             starting_balance=acct.starting_balance)

    async def positions(self) -> list[BrokerPosition]:
        out = []
        for p in self._positions.values():
            inst = self.registry.maybe(p["symbol"])
            m = self._mark(p["symbol"], p["avg_price"])
            out.append(BrokerPosition(
                broker=self.name, symbol=p["symbol"], qty=p["quantity"], avg_price=p["avg_price"], market_price=m,
                unrealized_pnl=p["quantity"] * (m - p["avg_price"]) - p["entry_fees"], stop_loss=p["stop_loss"],
                take_profit=p["take_profit"], trailing_distance=p["trailing_distance"], opened_at=p["opened_at"],
                strategy=p["strategy"], decision_id=p["decision_id"], asset_class=inst.asset_class if inst else ""))
        return out

    def has_position(self, symbol: str) -> bool:
        return symbol in self._positions

    # ------------------------------------------------------------------ pricing
    def _exec_price(self, inst: Instrument, side: str, q: Quote) -> float:
        slip = self._slip_bps() / 1e4
        if side == "buy":
            base = q.ask or q.last * (1 + 0.0001)
            return base * (1 + slip)
        base = q.bid or q.last * (1 - 0.0001)
        return base * (1 - slip)

    def _fee(self, inst: Instrument, notional: float) -> float:
        return abs(notional) * self._fee_bps(inst) / 1e4

    # ------------------------------------------------------------------ orders
    async def place_order(self, req: OrderRequest) -> OrderResult:
        inst = self.registry.maybe(req.symbol)
        if inst is None:
            return OrderResult(False, "rejected", message=f"unknown instrument {req.symbol}", broker=self.name)
        if req.qty <= 0 or req.side not in ("buy", "sell") or req.type not in ("market", "limit", "stop"):
            return OrderResult(False, "rejected", message="invalid order parameters", broker=self.name)
        qty = inst.round_qty(req.qty)
        if qty <= 0:
            return OrderResult(False, "rejected", message=f"quantity rounds to zero (increment {inst.size_increment})",
                               broker=self.name)
        async with self._lock:
            pos = self._positions.get(req.symbol)
            if req.reduce_only:
                if pos is None or (pos["quantity"] > 0) == (req.side == "buy"):
                    return await self._record_rejected(req, qty, "reduce-only order would open or increase a position")
                qty = min(qty, abs(pos["quantity"]))
            if req.type != "market":
                price = req.limit_price if req.type == "limit" else req.stop_price
                if not price or price <= 0:
                    return await self._record_rejected(req, qty, f"{req.type} order needs a price")
                return await self._rest(req, qty, inst)
            q = self._quote(req.symbol)
            if q is None or time.time() - q.received_at > MAX_QUOTE_AGE:
                return await self._record_rejected(req, qty, "no live price (feed stale) — order not filled")
            price = inst.round_price(self._exec_price(inst, req.side, q))
            err = await self._check_funds(inst, req.side, qty, price, pos)
            if err:
                return await self._record_rejected(req, qty, err)
            return await self._fill_new_order(req, qty, price, inst, "entry" if not req.reduce_only else "close")

    async def _check_funds(self, inst, side, qty, price, pos) -> str | None:
        increases = pos is None or (pos["quantity"] > 0) == (side == "buy")
        if not increases:
            closing = min(qty, abs(pos["quantity"]))
            if qty - closing <= EPS:
                return None
            qty = qty - closing
        acct = await self.account()
        notional = qty * price
        fee = self._fee(inst, notional)
        if side == "buy" and notional + fee > acct.cash + EPS:
            return f"insufficient cash: need {notional + fee:,.2f}, have {acct.cash:,.2f}"
        gross = sum(abs(p["quantity"]) * self._mark(p["symbol"], p["avg_price"]) for p in self._positions.values())
        if notional > max(0.0, acct.equity - gross) + EPS:
            return f"insufficient buying power at 1× leverage: need {notional:,.2f}, have {max(0.0, acct.equity - gross):,.2f}"
        return None

    async def _record_rejected(self, req: OrderRequest, qty: float, message: str) -> OrderResult:
        async with self._sm() as s:
            o = _new_order_row(self.name, req, qty, "rejected")
            o.reason = message
            s.add(o)
            await s.commit()
            await s.refresh(o)
        return OrderResult(False, "rejected", order_id=o.id, message=message, broker=self.name)

    async def _rest(self, req: OrderRequest, qty: float, inst: Instrument) -> OrderResult:
        async with self._sm() as s:
            o = _new_order_row(self.name, req, qty, "open")
            s.add(o)
            await s.commit()
            await s.refresh(o)
        self._resting[o.id] = _order_dict(o)
        return OrderResult(True, "accepted", order_id=o.id, message=f"{req.type} order resting", broker=self.name)

    async def cancel_order(self, order_id: int) -> bool:
        async with self._lock:
            if order_id not in self._resting:
                return False
            async with self._sm() as s:
                o = await s.get(Order, order_id)
                o.status = "cancelled"
                o.updated_at = utcnow()
                await s.commit()
            self._resting.pop(order_id, None)
            return True

    async def cancel_all(self, reason: str = "cancelled") -> int:
        ids = list(self._resting)
        for i in ids:
            await self.cancel_order(i)
        return len(ids)

    async def close_position(self, symbol: str, reason: str = "close", decision_id: int | None = None) -> OrderResult | None:
        inst = self.registry.get(symbol)
        async with self._lock:
            pos = self._positions.get(symbol)      # re-read under the lock: a stop may have just closed it
            if pos is None:
                return None
            side = "sell" if pos["quantity"] > 0 else "buy"
            req = OrderRequest(symbol=symbol, side=side, qty=abs(pos["quantity"]), reduce_only=True, source=reason,
                               decision_id=decision_id, reason=reason)
            q = self._quote(symbol)
            if q is None or time.time() - q.received_at > MAX_QUOTE_AGE:
                return await self._record_rejected(req, req.qty, "no live price (feed stale) — cannot close now")
            price = inst.round_price(self._exec_price(inst, side, q))
            return await self._fill_new_order(req, req.qty, price, inst, reason)

    async def update_protection(self, symbol: str, stop_loss: float | None, take_profit: float | None) -> bool:
        async with self._lock:
            p = self._positions.get(symbol)
            if p is None:
                return False
            async with self._sm() as s:
                row = (await s.execute(select(Position).where(Position.broker == self.name,
                                                              Position.symbol == symbol))).scalar()
                row.stop_loss, row.take_profit = stop_loss, take_profit
                row.updated_at = utcnow()
                await s.commit()
                self._positions[symbol] = _pos_dict(row)
            return True

    # ------------------------------------------------------------------ fills
    async def _fill_new_order(self, req: OrderRequest, qty: float, price: float, inst: Instrument,
                              reason: str) -> OrderResult:
        async with self._sm() as s:
            o = _new_order_row(self.name, req, qty, "filled")
            s.add(o)
            await s.flush()
            ev = await self._apply_fill(s, o, inst, req.side, qty, price, reason, req)
            await s.commit()
        self._after_commit(ev)
        await self._emit(ev)
        return OrderResult(True, "filled", order_id=o.id, filled_qty=qty, avg_price=price, fees=ev.fee,
                           message=f"filled {req.side} {qty} {inst.symbol} @ {price}", broker=self.name)

    def _after_commit(self, ev: FillEvent) -> None:
        pass

    async def _apply_fill(self, s: AsyncSession, o: Order, inst: Instrument, side: str, qty: float, price: float,
                          reason: str, req: OrderRequest | None) -> FillEvent:
        now = utcnow()
        fee = self._fee(inst, qty * price)
        signed = qty if side == "buy" else -qty
        acct = await s.get(Account, self.name)
        row = (await s.execute(select(Position).where(Position.broker == self.name,
                                                      Position.symbol == inst.symbol))).scalar()
        realized_total = 0.0
        trade_id = None
        decision_id = (req.decision_id if req else None) or (row.decision_id if row else None)
        if row is None or abs(row.quantity) < EPS:
            row = row or Position(broker=self.name, symbol=inst.symbol)
            _open(row, signed, price, fee, now, req)
            s.add(row)
            acct.cash -= signed * price + fee
        elif (row.quantity > 0) == (signed > 0):
            new_q = row.quantity + signed
            row.avg_price = (row.avg_price * abs(row.quantity) + price * qty) / abs(new_q)
            row.quantity = new_q
            row.entry_fees += fee
            acct.cash -= signed * price + fee
        else:
            d = 1 if row.quantity > 0 else -1
            closing = min(qty, abs(row.quantity))
            exit_fee = fee * closing / qty
            entry_fee_share = row.entry_fees * closing / abs(row.quantity)
            gross = d * closing * (price - row.avg_price)
            pnl = gross - entry_fee_share - exit_fee
            acct.cash += d * closing * price - exit_fee
            acct.realized_pnl += pnl
            realized_total = pnl
            t = Trade(broker=self.name, symbol=inst.symbol, direction=d, quantity=closing, entry_price=row.avg_price,
                      exit_price=price, entry_time=row.opened_at, exit_time=now, pnl=pnl,
                      pnl_pct=gross / (closing * row.avg_price) * 100 if row.avg_price else 0.0,
                      fees=entry_fee_share + exit_fee,
                      r_multiple=(pnl / (row.initial_risk * closing / max(EPS, abs(row.quantity))))
                      if row.initial_risk else None,
                      strategy=row.strategy, decision_id=row.decision_id, exit_reason=reason)
            s.add(t)
            await s.flush()
            trade_id = t.id
            row.entry_fees -= entry_fee_share
            if row.initial_risk:
                row.initial_risk *= (abs(row.quantity) - closing) / abs(row.quantity)
            row.quantity += d * -1 * closing
            remaining = qty - closing
            if remaining > EPS:
                # flipped through zero: reuse the row (a delete + insert in one flush can violate the
                # unique (broker, symbol) constraint because the unit of work may order the INSERT first)
                rem_fee = fee - exit_fee
                signed_rem = remaining if side == "buy" else -remaining
                _open(row, signed_rem, price, rem_fee, now, req)
                acct.cash -= signed_rem * price + rem_fee
            elif abs(row.quantity) < EPS:
                await s.delete(row)
                row = None
        acct.fees_paid += fee
        acct.updated_at = now
        o.filled_qty = qty
        o.avg_fill_price = price
        o.fees = fee
        o.status = "filled"
        o.updated_at = now
        s.add(Fill(order_id=o.id, ts=now, broker=self.name, symbol=inst.symbol, side=side, quantity=qty, price=price,
                   fee=fee, realized_pnl=realized_total, reason=reason))
        await s.flush()
        if row is not None:
            self._positions[inst.symbol] = _pos_dict(row)
        else:
            self._positions.pop(inst.symbol, None)
        return FillEvent(broker=self.name, order_id=o.id, symbol=inst.symbol, side=side, qty=qty, price=price,
                         fee=fee, reason=reason, realized_pnl=realized_total, trade_id=trade_id,
                         decision_id=decision_id, position_qty_after=row.quantity if row is not None else 0.0)

    # ------------------------------------------------------------------ live price hook
    async def on_quote(self, q: Quote) -> None:
        """Evaluate protective and resting orders for this symbol against the live bid/ask."""
        sym = q.symbol
        pos = self._positions.get(sym)
        resting = [o for o in self._resting.values() if o["symbol"] == sym]
        if pos is None and not resting:
            return
        inst = self.registry.maybe(sym)
        if inst is None:
            return
        bid = q.bid or q.last
        ask = q.ask or q.last
        if pos is not None:
            long_ = pos["quantity"] > 0
            # trailing stop ratchet
            td = pos["trailing_distance"]
            if td:
                candidate = (bid - td) if long_ else (ask + td)
                cur = pos["stop_loss"]
                if cur is None or (long_ and candidate > cur) or (not long_ and candidate < cur):
                    pos["stop_loss"] = inst.round_price(candidate)
                    last = self._trail_persist.get(sym, 0.0)
                    if cur is None or abs(candidate - (cur or candidate)) >= td * 0.1 or time.time() - last > 30:
                        self._trail_persist[sym] = time.time()
                        asyncio.create_task(self.update_protection(sym, pos["stop_loss"], pos["take_profit"]))
            sl, tp = pos["stop_loss"], pos["take_profit"]
            trigger = None
            if long_:
                if sl is not None and bid <= sl:
                    trigger = ("stop_loss", min(sl, bid))
                elif tp is not None and bid >= tp:
                    trigger = ("take_profit", tp)
            else:
                if sl is not None and ask >= sl:
                    trigger = ("stop_loss", max(sl, ask))
                elif tp is not None and ask <= tp:
                    trigger = ("take_profit", tp)
            if trigger:
                await self._protective_exit(sym, inst, trigger[0], trigger[1])
        for o in resting:
            price = None
            if o["type"] == "limit":
                if o["side"] == "buy" and ask <= o["limit_price"]:
                    price = o["limit_price"]
                elif o["side"] == "sell" and bid >= o["limit_price"]:
                    price = o["limit_price"]
            elif o["type"] == "stop":
                if o["side"] == "buy" and ask >= o["stop_price"]:
                    price = ask
                elif o["side"] == "sell" and bid <= o["stop_price"]:
                    price = bid
            if price is not None:
                await self._fill_resting(o["id"], inst, price)

    async def _protective_exit(self, sym: str, inst: Instrument, reason: str, level: float) -> None:
        async with self._lock:
            pos = self._positions.get(sym)
            if pos is None:
                return
            side = "sell" if pos["quantity"] > 0 else "buy"
            slip = self._slip_bps() / 1e4 if reason == "stop_loss" else 0.0
            price = level * (1 - slip) if side == "sell" else level * (1 + slip)
            price = inst.round_price(price)
            req = OrderRequest(symbol=sym, side=side, qty=abs(pos["quantity"]), reduce_only=True, source=reason,
                               decision_id=pos["decision_id"], reason=reason, type="market")
            async with self._sm() as s:
                o = _new_order_row(self.name, req, req.qty, "filled")
                o.type = "stop" if reason == "stop_loss" else "limit"
                s.add(o)
                await s.flush()
                ev = await self._apply_fill(s, o, inst, side, req.qty, price, reason, req)
                await s.commit()
        await self._emit(ev)

    async def _fill_resting(self, order_id: int, inst: Instrument, price: float) -> None:
        async with self._lock:
            snap = self._resting.get(order_id)
            if snap is None:
                return
            pos = self._positions.get(inst.symbol)
            err = await self._check_funds(inst, snap["side"], snap["quantity"], price, pos)
            async with self._sm() as s:
                o = await s.get(Order, order_id)
                if err:
                    o.status = "rejected"
                    o.reason = err
                    await s.commit()
                    self._resting.pop(order_id, None)
                    return
                req = OrderRequest(symbol=o.symbol, side=o.side, qty=o.quantity, stop_loss=o.stop_loss,
                                   take_profit=o.take_profit, trailing_distance=o.trailing_distance,
                                   decision_id=o.decision_id, strategy=o.strategy, source=o.source)
                ev = await self._apply_fill(s, o, inst, o.side, o.quantity, inst.round_price(price), o.type, req)
                await s.commit()
            self._resting.pop(order_id, None)
        await self._emit(ev)


def _open(row: Position, signed: float, price: float, fee: float, now, req: OrderRequest | None) -> None:
    row.quantity = signed
    row.avg_price = price
    row.entry_fees = fee
    row.opened_at = now
    row.updated_at = now
    row.stop_loss = req.stop_loss if req else None
    row.take_profit = req.take_profit if req else None
    row.trailing_distance = req.trailing_distance if req else None
    row.strategy = req.strategy if req else None
    row.decision_id = req.decision_id if req else None
    row.initial_risk = abs(signed) * abs(price - req.stop_loss) if req and req.stop_loss else None


def _new_order_row(broker: str, req: OrderRequest, qty: float, status: str) -> Order:
    return Order(client_order_id=req.client_order_id, broker=broker, decision_id=req.decision_id, symbol=req.symbol,
                 side=req.side, type=req.type, quantity=qty, limit_price=req.limit_price, stop_price=req.stop_price,
                 stop_loss=req.stop_loss, take_profit=req.take_profit, trailing_distance=req.trailing_distance,
                 status=status, source=req.source, strategy=req.strategy, reduce_only=req.reduce_only,
                 reason=req.reason)


def _pos_dict(p: Position) -> dict:
    return {"symbol": p.symbol, "quantity": p.quantity, "avg_price": p.avg_price, "stop_loss": p.stop_loss,
            "take_profit": p.take_profit, "trailing_distance": p.trailing_distance, "entry_fees": p.entry_fees or 0.0,
            "opened_at": p.opened_at, "strategy": p.strategy, "decision_id": p.decision_id,
            "initial_risk": p.initial_risk}


def _order_dict(o: Order) -> dict:
    return {"id": o.id, "symbol": o.symbol, "side": o.side, "type": o.type, "quantity": o.quantity,
            "limit_price": o.limit_price, "stop_price": o.stop_price}
