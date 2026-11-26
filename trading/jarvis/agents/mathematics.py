from __future__ import annotations

from datetime import timedelta

import numpy as np

from jarvis.agents.base import Agent
from jarvis.timeutil import utcnow
from jarvis.trading import metrics as M


class MathematicalCalculationAgent(Agent):
    name = "math"
    title = "Mathematical Calculation Agent"
    role = "Independently re-computes every trade's numbers and keeps the portfolio's statistics."
    responsibilities = [
        "Verify each proposal before execution: stop/target sides, risk amount, risk %, reward:risk, notional, "
        "increment rounding, and agreement with the Capital and Risk agents' figures",
        "Compute portfolio statistics: volatility, Sharpe, Sortino, max drawdown, historical & parametric VaR/CVaR",
        "Estimate correlation (beta) of the portfolio to Bitcoin",
        "Run Monte Carlo resampling of the trade history",
    ]
    inputs = ["proposals + allocations", "equity snapshots", "trade history"]
    outputs = ["verification reports", "math.portfolio_stats"]
    interval = 60.0
    initial_delay = 20.0
    color = "#818cf8"
    icon = "sigma"

    async def on_verify(self, payload: dict, msg) -> dict:
        p, a = payload["proposal"], payload["allocation"]
        inst = self.app.registry.get(p["symbol"])
        d, entry, sl, tp = int(p["direction"]), float(p["entry"]), p.get("stop_loss"), p.get("take_profit")
        qty, equity = float(a["qty"]), float(a["equity"])
        checks = []

        def add(name, ok, detail):
            checks.append({"name": name, "passed": bool(ok), "detail": detail})

        add("stop_side", sl is not None and (sl < entry if d > 0 else sl > entry), f"stop {sl} vs entry {entry}")
        if tp is not None:
            add("target_side", tp > entry if d > 0 else tp < entry, f"target {tp} vs entry {entry}")
        risk_amt = qty * abs(entry - sl) if sl is not None else float("nan")
        add("risk_amount", abs(risk_amt - float(a["risk_amount"])) <= max(0.01, 0.005 * risk_amt),
            f"recomputed {risk_amt:,.4f} vs capital agent {float(a['risk_amount']):,.4f}")
        risk_pct = risk_amt / equity * 100 if equity else float("inf")
        add("risk_pct_limit", risk_pct <= self.app.settings.risk.risk_per_trade_pct * 1.001,
            f"{risk_pct:.4f}% of equity (limit {self.app.settings.risk.risk_per_trade_pct}%)")
        notional = qty * entry
        add("notional", abs(notional - float(a["notional"])) <= max(0.01, 0.005 * notional),
            f"recomputed {notional:,.2f} vs {float(a['notional']):,.2f}")
        add("increment", abs(inst.round_qty(qty) - qty) < 1e-12, f"qty {qty} on increment {inst.size_increment}")
        if tp is not None and sl is not None and abs(entry - sl) > 0:
            rr = abs(tp - entry) / abs(entry - sl)
            add("reward_risk", rr >= self.app.settings.risk.min_reward_risk,
                f"{rr:.3f} (min {self.app.settings.risk.min_reward_risk})")
        add("finite", all(np.isfinite(x) for x in (entry, qty, equity, risk_amt)), "all figures finite")
        ok = all(c["passed"] for c in checks)
        out = {"ok": ok, "checks": checks, "risk_amount": risk_amt, "risk_pct": risk_pct, "notional": notional}
        self.log(f"verification {'passed' if ok else 'FAILED'} for {p['symbol']} ({len(checks)} checks)",
                 level="decision" if not ok else "info", data=out, correlation_id=msg.correlation_id)
        return out

    async def portfolio_stats(self) -> dict:
        since = utcnow() - timedelta(days=30)
        curve = await self.app.portfolio.equity_curve(since=since, max_points=100_000)
        if len(curve) < 30:
            return {"points": len(curve), "note": "need at least 30 equity snapshots (1 per minute) for statistics"}
        ts, eq = [p[0] for p in curve], [p[1] for p in curve]
        # resample to hourly to avoid minute-level noise dominating the ratios
        hourly: dict[int, float] = {}
        for t, e in zip(ts, eq):
            hourly[int(t // 3600)] = e
        hk = sorted(hourly)
        he = [hourly[k] for k in hk]
        stats = M.equity_stats([k * 3600 for k in hk], he) if len(he) >= 3 else M.equity_stats(ts, eq)
        stats["parametric_var95_pct"] = (M.parametric_var(M.returns_from_equity(he)) or 0) * 100 if len(he) >= 20 else None
        beta = None
        try:
            btc = await self.app.market.candles("BTC-USD", "1h", 720, closed_only=True)
            bmap = {int(c.ts // 3600): c.close for c in btc}
            common = [k for k in hk if k in bmap and k - 1 in bmap and k - 1 in hourly]
            if len(common) >= 24:
                pr = np.array([hourly[k] / hourly[k - 1] - 1 for k in common])
                br = np.array([bmap[k] / bmap[k - 1] - 1 for k in common])
                if br.std() > 0:
                    beta = float(np.cov(pr, br)[0, 1] / br.var())
        except Exception:
            pass
        trades = await self.app.portfolio.trades(limit=10_000)
        mc = M.monte_carlo([t.pnl for t in trades], eq[-1])
        return M.clean({**stats, "beta_to_btc": beta, "points": len(curve), "hourly_points": len(he), "monte_carlo": mc})

    async def run_cycle(self) -> None:
        stats = await self.portfolio_stats()
        await self.memory.set("portfolio_stats", stats)
        self.metrics.update(sharpe=stats.get("sharpe"), var95_pct=stats.get("var95_pct"))
        await self.publish("math.portfolio_stats", stats)

    async def on_stats(self, payload: dict, msg) -> dict:
        return self.memory.get("portfolio_stats") or await self.portfolio_stats()

    async def on_monte_carlo(self, payload: dict, msg) -> dict:
        return M.monte_carlo(payload.get("pnls", []), float(payload.get("equity", 0))) or {"note": "need ≥ 5 trades"}
