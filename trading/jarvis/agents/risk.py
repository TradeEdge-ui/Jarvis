from __future__ import annotations

from jarvis.agents.base import Agent
from jarvis.timeutil import utcnow
from jarvis.trading.risk import PositionView, RiskContext, RiskEngine, TradeProposal


class RiskManagementAgent(Agent):
    name = "risk"
    title = "Risk Management Agent"
    role = "Has the final say on every entry and guards the account against drawdowns."
    responsibilities = [
        "Run ~20 deterministic pre-trade checks: e-stop, market hours, stale data, news blackout, stop side, "
        "reward:risk, stop distance vs ATR, volatility, exposure, correlation, daily trade count, loss cooldown",
        "Enforce risk per trade and the daily-loss room left",
        "Monitor equity every 5 s: daily loss limit halts new entries; max drawdown engages the emergency stop",
        "Explain every rejection in plain language",
    ]
    inputs = ["trade proposals", "portfolio state", "market clock", "economic calendar", "correlations"]
    outputs = ["risk verdicts", "risk.breach"]
    interval = 5.0
    initial_delay = 8.0
    color = "#fb7185"
    icon = "shield"

    def __init__(self, app):
        super().__init__(app)
        self.engine = RiskEngine()

    async def context(self, symbol: str) -> RiskContext:
        inst = self.app.registry.get(symbol)
        summary = await self.app.portfolio.summary()
        positions = [PositionView(p["symbol"], p["qty"], p["avg_price"], p["market_price"] or p["avg_price"],
                                  p.get("asset_class") or "") for p in summary["positions"]]
        now = utcnow()
        st = self.app.market_calendar.status(inst.calendar, now)
        ev = self.app.econ.blackout(inst, self.app.settings.risk.news_blackout_minutes, now)
        corr = (self.app.supervisor.get("research").memory.get("correlations") or {}).get(symbol, {})
        return RiskContext(now=now, instrument=inst, equity=summary["equity"], buying_power=summary["buying_power"],
                           positions=positions, quote_age=self.app.market.quote_age(symbol), market_open=st.is_open,
                           market_reason=st.reason, blackout_event=ev.to_dict() if ev else None,
                           trades_today=await self.app.portfolio.entries_today(), day_pnl_pct=summary["day_pnl_pct"],
                           drawdown_pct=summary["drawdown_pct"], halted_today=summary["halted_today"],
                           emergency=self.app.settings.emergency.engaged,
                           last_loss_at=await self.app.portfolio.last_loss_at(symbol), correlations=corr)

    async def on_evaluate(self, payload: dict, msg) -> dict:
        p = payload["proposal"]
        prop = TradeProposal(symbol=p["symbol"], direction=int(p["direction"]), entry=float(p["entry"]),
                             stop_loss=p.get("stop_loss"), take_profit=p.get("take_profit"), qty=p.get("qty"),
                             strategy=p.get("strategy"), confidence=float(p.get("confidence") or 0), atr=p.get("atr"))
        ctx = await self.context(prop.symbol)
        ctx.atr_pct = p.get("atr_pct")
        verdict = self.engine.evaluate_entry(prop, ctx, self.app.settings.risk, self.app.settings.trading)
        d = verdict.to_dict()
        self.log(f"{prop.symbol} {'long' if prop.direction > 0 else 'short'}: {verdict.summary}",
                 level="decision", data=d, correlation_id=msg.correlation_id)
        return d

    async def on_status(self, payload: dict, msg) -> dict:
        s = self.app.portfolio.last_summary or await self.app.portfolio.summary()
        r = self.app.settings.risk
        return {"drawdown_pct": s["drawdown_pct"], "max_drawdown_pct": r.max_drawdown_pct,
                "day_pnl_pct": s["day_pnl_pct"], "daily_loss_limit_pct": r.daily_loss_limit_pct,
                "gross_exposure_pct": s["gross_exposure_pct"], "max_gross_exposure_pct": r.max_gross_exposure_pct,
                "open_positions": s["open_positions"], "max_open_positions": r.max_open_positions,
                "halted_today": s["halted_today"], "emergency": self.app.settings.emergency.model_dump(),
                "risk_per_trade_pct": r.risk_per_trade_pct}

    async def run_cycle(self) -> None:
        s = await self.app.portfolio.summary()
        r = self.app.settings.risk
        self.metrics.update(drawdown_pct=round(s["drawdown_pct"], 3), day_pnl_pct=round(s["day_pnl_pct"], 3),
                            exposure_pct=round(s["gross_exposure_pct"], 2))
        if self.app.settings.emergency.engaged:
            return
        for b in self.engine.protections(s["equity"], s["peak_equity"], s["day_start_equity"], r):
            if b.kind == "daily_loss" and not s["halted_today"]:
                await self.app.portfolio.set_halted_today()
                self.log(b.message, level="decision", data=b.__dict__)
                await self.publish("risk.breach", b.__dict__)
                await self.app.audit.record("agent", self.name, "risk.daily_halt", details=b.__dict__)
                await self.app.notifier.notify("Daily loss limit reached — entries halted", b.message,
                                               severity="critical", category="risk", data={"url": "/"})
            elif b.kind == "max_drawdown":
                self.log(b.message, level="decision", data=b.__dict__)
                await self.publish("risk.breach", b.__dict__)
                await self.app.emergency.engage(actor=f"agent:{self.name}", reason=b.message,
                                                flatten=b.action == "emergency_flatten")
                return
        for p in s["positions"]:
            if p.get("stop_loss") is None and p["broker"] == "paper":
                self.log(f"{p['symbol']} position has no stop-loss", level="warning",
                         data={"symbol": p["symbol"], "qty": p["qty"]})
