from __future__ import annotations

from jarvis.agents.base import Agent
from jarvis.trading.sizing import size_position


class CapitalManagementAgent(Agent):
    name = "capital"
    title = "Capital Management Agent"
    role = "Decides how much capital each trade gets and keeps the portfolio's cash reserve intact."
    responsibilities = [
        "Size positions by fixed-fractional risk, volatility scaling or fractional Kelly (never above the risk limit)",
        "Scale size by signal confidence",
        "Cap by max position %, buying power after the cash reserve, gross exposure and exchange minimums",
        "Report capital utilisation and exposure by asset class",
    ]
    inputs = ["portfolio summary", "risk settings", "strategy backtest statistics"]
    outputs = ["allocations", "capital.report"]
    interval = 60.0
    initial_delay = 10.0
    color = "#2dd4bf"
    icon = "wallet"

    async def on_size(self, payload: dict, msg) -> dict:
        inst = self.app.registry.get(payload["symbol"])
        summary = await self.app.portfolio.summary()
        stats = None
        evaluation = self.app.supervisor.get("strategy").memory.get("evaluation") or {}
        ev = evaluation.get(inst.symbol, {}).get(payload.get("strategy") or "", {})
        if ev:
            stats = ev.get("out_of_sample") or ev.get("in_sample")
        alloc = size_position(inst, float(payload["entry"]), float(payload["stop"]), summary["equity"],
                              summary["buying_power"], self.app.settings.risk,
                              confidence=float(payload.get("confidence", 1.0)), atr_pct=payload.get("atr_pct"),
                              strategy_stats=stats, gross_exposure=summary["gross_exposure"])
        d = alloc.to_dict()
        d.update(equity=summary["equity"], buying_power=summary["buying_power"])
        self.log(f"sized {inst.symbol}: qty {alloc.qty} (${alloc.notional:,.2f}, risk ${alloc.risk_amount:,.2f} = "
                 f"{alloc.risk_pct:.3f}% via {alloc.method})" + (f"; capped by {', '.join(alloc.capped_by)}" if alloc.capped_by else ""),
                 data=d, correlation_id=msg.correlation_id)
        return d

    async def run_cycle(self) -> None:
        s = self.app.portfolio.last_summary or await self.app.portfolio.summary()
        eq = s["equity"] or 0
        report = {"equity": eq, "cash": s["cash"], "cash_pct": s["cash"] / eq * 100 if eq else None,
                  "buying_power": s["buying_power"], "gross_exposure_pct": s["gross_exposure_pct"],
                  "exposure_by_class": s["exposure_by_class"],
                  "reserve_required": eq * self.app.settings.risk.cash_reserve_pct / 100,
                  "utilisation_pct": s["gross_exposure_pct"] / self.app.settings.risk.max_gross_exposure_pct * 100}
        await self.memory.set("report", report)
        self.metrics.update(utilisation_pct=round(report["utilisation_pct"], 2), cash_pct=report["cash_pct"])
        await self.publish("capital.report", report)

    async def on_report(self, payload: dict, msg) -> dict:
        return self.memory.get("report") or {}
