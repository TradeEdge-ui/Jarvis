"""Portfolio aggregation, high-water mark / day-start tracking, equity snapshots and performance analytics."""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import Decision, EquitySnapshot, Order, PortfolioState, Trade
from jarvis.market.instruments import InstrumentRegistry
from jarvis.timeutil import utcnow
from jarvis.trading import metrics as M
from jarvis.trading.brokers.router import BrokerRouter


def trade_to_dict(t: Trade) -> dict:
    return {"id": t.id, "broker": t.broker, "symbol": t.symbol, "direction": t.direction, "side": "long" if t.direction > 0 else "short",
            "quantity": t.quantity, "entry_price": t.entry_price, "exit_price": t.exit_price,
            "entry_time": t.entry_time.isoformat(), "exit_time": t.exit_time.isoformat(), "pnl": t.pnl,
            "pnl_pct": t.pnl_pct, "fees": t.fees, "r_multiple": t.r_multiple, "strategy": t.strategy,
            "decision_id": t.decision_id, "exit_reason": t.exit_reason,
            "holding_seconds": (t.exit_time - t.entry_time).total_seconds()}


class PortfolioService:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], router: BrokerRouter, registry: InstrumentRegistry):
        self._sm = sessionmaker
        self.router = router
        self.registry = registry
        self.last_summary: dict | None = None

    async def state(self, equity: float) -> PortfolioState:
        today = utcnow().date().isoformat()
        async with self._sm() as s:
            st = await s.get(PortfolioState, 1)
            if st is None:
                st = PortfolioState(id=1, peak_equity=equity, day_start_equity=equity, day=today)
                s.add(st)
            if st.day != today:
                st.day, st.day_start_equity = today, equity
            if equity > st.peak_equity:
                st.peak_equity = equity
            st.updated_at = utcnow()
            await s.commit()
            await s.refresh(st)
            return st

    async def set_halted_today(self) -> None:
        async with self._sm() as s:
            st = await s.get(PortfolioState, 1)
            if st:
                st.halted_day = utcnow().date().isoformat()
                await s.commit()

    async def reset_peak(self, equity: float) -> None:
        async with self._sm() as s:
            st = await s.get(PortfolioState, 1)
            if st:
                st.peak_equity = equity
                st.day_start_equity = equity
                st.halted_day = None
                await s.commit()

    async def summary(self) -> dict:
        accounts = await self.router.accounts()
        positions = await self.router.positions()
        connected = [a for a in accounts if a.connected]
        equity = sum(a.equity for a in connected)
        cash = sum(a.cash for a in connected)
        st = await self.state(equity)
        gross = sum(abs(p.market_value) for p in positions)
        by_class: dict[str, float] = {}
        for p in positions:
            by_class[p.asset_class or "other"] = by_class.get(p.asset_class or "other", 0.0) + abs(p.market_value)
        dd = (1 - equity / st.peak_equity) * 100 if st.peak_equity > 0 else 0.0
        day_pnl = equity - st.day_start_equity
        today = utcnow().date().isoformat()
        out = {
            "equity": equity, "cash": cash, "buying_power": sum(a.buying_power for a in connected),
            "realized_pnl": sum(a.realized_pnl for a in connected),
            "unrealized_pnl": sum(a.unrealized_pnl for a in connected),
            "fees_paid": sum(a.fees_paid for a in connected),
            "starting_balance": sum(a.starting_balance or 0 for a in connected),
            "peak_equity": st.peak_equity, "drawdown_pct": max(0.0, dd), "day_start_equity": st.day_start_equity,
            "day_pnl": day_pnl, "day_pnl_pct": (day_pnl / st.day_start_equity * 100) if st.day_start_equity else 0.0,
            "halted_today": st.halted_day == today, "gross_exposure": gross,
            "gross_exposure_pct": gross / equity * 100 if equity else 0.0, "exposure_by_class": by_class,
            "open_positions": len(positions), "accounts": [a.to_dict() for a in accounts],
            "positions": [p.to_dict() for p in positions], "ts": utcnow().isoformat(),
        }
        # paper account: equity vs its starting balance; sandbox venues: their own realised + unrealised P&L
        total = sum((a.equity - a.starting_balance) if a.starting_balance else (a.realized_pnl + a.unrealized_pnl)
                    for a in connected) if connected else None
        base = sum((a.starting_balance or (a.equity - a.realized_pnl - a.unrealized_pnl)) for a in connected)
        out["total_pnl"] = total
        out["total_return_pct"] = (total / base * 100) if total is not None and base else None
        self.last_summary = out
        return out

    async def snapshot(self, summary: dict | None = None) -> None:
        s0 = summary or self.last_summary or await self.summary()
        async with self._sm() as s:
            s.add(EquitySnapshot(ts=utcnow(), equity=s0["equity"], cash=s0["cash"], unrealized_pnl=s0["unrealized_pnl"],
                                 realized_pnl=s0["realized_pnl"], drawdown_pct=s0["drawdown_pct"],
                                 gross_exposure=s0["gross_exposure"]))
            await s.commit()

    async def equity_curve(self, since: datetime | None = None, max_points: int = 1500) -> list[list]:
        q = select(EquitySnapshot.ts, EquitySnapshot.equity, EquitySnapshot.drawdown_pct).order_by(EquitySnapshot.ts)
        if since:
            q = q.where(EquitySnapshot.ts >= since)
        async with self._sm() as s:
            rows = (await s.execute(q)).all()
        step = max(1, len(rows) // max_points)
        pts = [[r[0].timestamp(), r[1], r[2]] for r in rows[::step]]
        if rows and (not pts or pts[-1][0] != rows[-1][0].timestamp()):
            pts.append([rows[-1][0].timestamp(), rows[-1][1], rows[-1][2]])
        return pts

    async def trades(self, since: datetime | None = None, symbol: str | None = None, limit: int = 1000) -> list[Trade]:
        q = select(Trade).order_by(Trade.exit_time.desc()).limit(limit)
        if since:
            q = q.where(Trade.exit_time >= since)
        if symbol:
            q = q.where(Trade.symbol == symbol)
        async with self._sm() as s:
            return list((await s.execute(q)).scalars())

    async def entries_today(self) -> int:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        async with self._sm() as s:
            return (await s.execute(select(func.count(Order.id)).where(
                Order.created_at >= start, Order.status == "filled", Order.reduce_only.is_(False),
                Order.source.in_(["agent", "manual", "approval"])))).scalar() or 0

    async def last_loss_at(self, symbol: str) -> datetime | None:
        async with self._sm() as s:
            return (await s.execute(select(func.max(Trade.exit_time)).where(Trade.symbol == symbol, Trade.pnl < 0))).scalar()

    async def performance(self, days: int | None = None) -> dict:
        since = utcnow() - timedelta(days=days) if days else None
        trades = [trade_to_dict(t) for t in reversed(await self.trades(since=since, limit=100_000))]
        curve = await self.equity_curve(since=since, max_points=100_000)
        stats = M.trade_stats(trades)
        eq = M.equity_stats([p[0] for p in curve], [p[1] for p in curve]) if len(curve) > 2 else {}
        by_symbol: dict[str, dict] = {}
        by_strategy: dict[str, dict] = {}
        for t in trades:
            for key, bucket in ((t["symbol"], by_symbol), (t["strategy"] or "manual", by_strategy)):
                b = bucket.setdefault(key, {"trades": 0, "pnl": 0.0, "wins": 0})
                b["trades"] += 1
                b["pnl"] += t["pnl"]
                b["wins"] += t["pnl"] > 0
        for b in list(by_symbol.values()) + list(by_strategy.values()):
            b["win_rate"] = b["wins"] / b["trades"] if b["trades"] else None
        monthly: dict[str, float] = {}
        for t in trades:
            k = t["exit_time"][:7]
            monthly[k] = monthly.get(k, 0.0) + t["pnl"]
        daily: dict[str, float] = {}
        for t in trades:
            k = t["exit_time"][:10]
            daily[k] = daily.get(k, 0.0) + t["pnl"]
        mc = M.monte_carlo([t["pnl"] for t in trades], (self.last_summary or {}).get("equity") or 0)
        async with self._sm() as s:
            dq = select(Decision.status, func.count(Decision.id)).group_by(Decision.status)
            if since:
                dq = dq.where(Decision.ts >= since)
            decisions = {k: v for k, v in (await s.execute(dq)).all()}
        return M.clean({"trade_stats": stats, "equity_stats": eq, "by_symbol": by_symbol, "by_strategy": by_strategy,
                        "monthly_pnl": monthly, "daily_pnl": daily, "monte_carlo": mc, "decisions": decisions,
                        "equity_points": len(curve), "period_days": days})
