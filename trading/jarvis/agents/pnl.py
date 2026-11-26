from __future__ import annotations

import time

from jarvis.agents.base import Agent
from jarvis.timeutil import utcnow


class ProfitLossAgent(Agent):
    name = "pnl"
    title = "Profit & Loss Agent"
    role = "Marks every position to market and keeps the books: equity, P&L, drawdown, attribution."
    responsibilities = [
        "Mark all positions to the live mid every 5 s and stream balance/equity/P&L to every device",
        "Maintain the equity high-water mark, day-start equity and drawdown",
        "Snapshot equity every minute for the equity curve and statistics",
        "Attribute performance by instrument and strategy; post a daily P&L summary",
    ]
    inputs = ["broker accounts and positions", "live quotes", "execution.fill"]
    outputs = ["account / positions stream", "pnl.update", "performance reports"]
    interval = 5.0
    initial_delay = 2.0
    subscriptions = ("execution.fill",)
    color = "#10b981"
    icon = "trending-up"

    def __init__(self, app):
        super().__init__(app)
        self._last_snapshot = 0.0
        self._last_day = None

    async def refresh(self) -> dict:
        s = await self.app.portfolio.summary()
        acct = {k: v for k, v in s.items() if k != "positions"}
        self.app.hub.broadcast("account", acct, key="account")
        self.app.hub.broadcast("positions", {"positions": s["positions"]}, key="positions")
        self.metrics.update(equity=round(s["equity"], 2), day_pnl=round(s["day_pnl"], 2),
                            drawdown_pct=round(s["drawdown_pct"], 3), positions=s["open_positions"])
        return s

    async def run_cycle(self) -> None:
        s = await self.refresh()
        now = time.time()
        if now - self._last_snapshot >= 60:
            self._last_snapshot = now
            await self.app.portfolio.snapshot(s)
            await self.publish("pnl.update", {k: s[k] for k in ("equity", "day_pnl", "day_pnl_pct", "drawdown_pct",
                                                                 "unrealized_pnl", "realized_pnl")})
        day = utcnow().date().isoformat()
        if self._last_day and day != self._last_day:
            prev = self.memory.get("last_day_summary")
            self.log(f"new UTC day {day}: equity {s['equity']:,.2f}", level="decision")
            if prev:
                await self.app.notifier.notify(f"Daily P&L {prev['day']}: {prev['day_pnl']:+,.2f} ({prev['day_pnl_pct']:+.2f}%)",
                                               f"Equity {prev['equity']:,.2f}, drawdown {prev['drawdown_pct']:.2f}%.",
                                               category="trade", severity="info", data={"url": "/analytics"})
        self._last_day = day
        if int(now) % 300 < 5:
            await self.memory.set("last_day_summary", {"day": day, "day_pnl": s["day_pnl"], "day_pnl_pct": s["day_pnl_pct"],
                                                       "equity": s["equity"], "drawdown_pct": s["drawdown_pct"]})

    async def on_execution_fill(self, payload: dict, msg) -> None:
        s = await self.refresh()
        if payload.get("reason") != "entry":
            self.log(f"realised {payload.get('realized_pnl', 0):+,.2f} on {payload['symbol']}; equity now {s['equity']:,.2f}",
                     level="decision", data=payload)

    async def on_performance(self, payload: dict, msg) -> dict:
        return await self.app.portfolio.performance(payload.get("days"))

    async def on_summary(self, payload: dict, msg) -> dict:
        return self.app.portfolio.last_summary or await self.app.portfolio.summary()
