from __future__ import annotations

import asyncio
import time

import numpy as np

from jarvis.agents.base import Agent
from jarvis.db.models import Backtest
from jarvis.timeutil import utcnow
from jarvis.trading import strategies as S
from jarvis.trading.backtest import BacktestConfig, run_backtest, walk_forward


class BacktestingAgent(Agent):
    name = "backtest"
    title = "Backtesting & Testing Agent"
    role = "Tests every strategy on real history and decides which ones have earned the right to trade."
    responsibilities = [
        "Every 6 h: walk-forward test (70% in-sample / 30% out-of-sample) of every enabled strategy on every "
        "watchlist instrument at the trading timeframe, with fees and slippage",
        "Publish the evaluation that drives the Strategy agent's evidence gate and weights",
        "Run on-demand backtests from the UI or voice and store full results (metrics, equity curve, trades)",
        "Flag unreliable samples (too few trades) instead of over-reading them",
    ]
    inputs = ["historical candles (database + exchange history)"]
    outputs = ["backtest.evaluation", "backtest results"]
    interval = 6 * 3600.0
    initial_delay = 45.0
    color = "#c084fc"
    icon = "flask"

    def __init__(self, app):
        super().__init__(app)
        self._jobs: asyncio.Queue[int] = asyncio.Queue()
        self._worker: asyncio.Task | None = None

    async def setup(self) -> None:
        self._worker = asyncio.create_task(self._job_loop(), name="backtest-jobs")
        # resume jobs that were queued/running when the process stopped
        from sqlalchemy import select
        async with self.app.sm() as s:
            for b in (await s.execute(select(Backtest).where(Backtest.status.in_(["queued", "running"])))).scalars():
                b.status = "queued"
                await self._jobs.put(b.id)
            await s.commit()

    def _config(self, symbol: str) -> BacktestConfig:
        inst = self.app.registry.get(symbol)
        ts = self.app.settings.trading
        return BacktestConfig(initial_capital=10_000.0, risk_per_trade=self.app.settings.risk.risk_per_trade_pct / 100,
                              fee_bps=ts.paper_fee_bps.get(inst.asset_class, 0.0), slippage_bps=ts.paper_slippage_bps,
                              allow_short=inst.allow_short or (ts.allow_short and inst.asset_class == "crypto"),
                              max_position_pct=self.app.settings.risk.max_position_pct / 100)

    async def run_cycle(self) -> None:
        ts = self.app.settings.trading
        tf = ts.timeframe
        end = int(time.time())
        start = end - ts.evaluation_days * 86400
        results: dict[str, dict] = {}
        enabled = [n for n, c in ts.strategies.items() if c.enabled and n in S.FUNCS]
        t0 = time.time()
        for sym in ts.watchlist:
            if self.app.registry.maybe(sym) is None:
                continue
            try:
                hist = await self.app.market.history(sym, tf, start, end)
            except Exception as e:
                self.log(f"history for {sym} unavailable: {e}", level="warning")
                continue
            if len(hist) < S.WARMUP * 2:
                self.log(f"{sym}: only {len(hist)} {tf} bars — skipped", level="warning")
                continue
            rows = np.array([c.to_list() for c in hist])
            cfg = self._config(sym)
            results[sym] = {}
            for name in enabled:
                wf = await asyncio.to_thread(walk_forward, rows, name, ts.strategies[name].params, cfg)
                results[sym][name] = {"in_sample": _compact(wf["in_sample"]), "out_of_sample": _compact(wf["out_of_sample"]),
                                      "bars": len(rows), "timeframe": tf}
            await asyncio.sleep(0)
        if not results:
            self.log("evaluation skipped: no history available", level="warning")
            return
        payload = {"results": results, "timeframe": tf, "days": ts.evaluation_days, "ts": utcnow().isoformat(),
                   "duration_s": round(time.time() - t0, 1)}
        await self.memory.set("evaluation", payload)
        passing = [(s, n, r["out_of_sample"].get("profit_factor"), r["out_of_sample"].get("trades"))
                   for s, strats in results.items() for n, r in strats.items()
                   if (r["out_of_sample"].get("profit_factor") or 0) >= max(ts.evidence_gate_pf, 1e-9)
                   and (r["out_of_sample"].get("trades") or 0) >= ts.evidence_min_trades]
        self.metrics.update(evaluated=sum(len(v) for v in results.values()), passing=len(passing),
                            duration_s=payload["duration_s"])
        self.log(f"walk-forward evaluation on {tf} over {ts.evaluation_days}d: {len(passing)} of "
                 f"{sum(len(v) for v in results.values())} instrument×strategy pairs pass the evidence gate "
                 f"(OOS PF ≥ {ts.evidence_gate_pf}, ≥ {ts.evidence_min_trades} trades)", level="decision",
                 data={"passing": passing})
        await self.publish("backtest.evaluation", payload)

    async def on_evaluation(self, payload: dict, msg) -> dict:
        return self.memory.get("evaluation") or {}

    async def on_run(self, payload: dict, msg) -> dict:
        await self._jobs.put(int(payload["backtest_id"]))
        return {"queued": True, "position": self._jobs.qsize()}

    async def _job_loop(self) -> None:
        while True:
            bid = await self._jobs.get()
            try:
                await self._run_job(bid)
            except Exception as e:
                self.record_error(e, f"backtest #{bid}")

    async def _run_job(self, bid: int) -> None:
        async with self.app.sm() as s:
            b = await s.get(Backtest, bid)
            if b is None or b.status not in ("queued", "running"):
                return
            b.status = "running"
            await s.commit()
            symbol, tf, strategy, params, start, end = b.symbol, b.timeframe, b.strategy, b.params, b.start_ts, b.end_ts
        self.app.hub.broadcast("backtest", {"id": bid, "status": "running"})
        try:
            hist = await self.app.market.history(symbol, tf, start, end)
            rows = np.array([c.to_list() for c in hist])
            cfg = self._config(symbol)
            if params.get("initial_capital"):
                cfg.initial_capital = float(params["initial_capital"])
            strat_params = params.get("params") or {}
            weights = None
            if strategy == "ensemble":
                weights = {n: 1.0 for n in S.FUNCS}
            res = await asyncio.to_thread(run_backtest, rows, strategy, strat_params, cfg, weights)
            wf = await asyncio.to_thread(walk_forward, rows, strategy, strat_params, cfg, 0.7, weights)
            out = res.to_dict()
            metrics = {**out["metrics"], "benchmark_return_pct": out["benchmark_return_pct"],
                       "exposure_pct": out["exposure_pct"], "signals": out["signals"], "bars": out["bars"],
                       "warnings": out["warnings"], "walk_forward": {k: _compact(v) for k, v in wf.items()},
                       "fee_bps": cfg.fee_bps, "slippage_bps": cfg.slippage_bps, "allow_short": cfg.allow_short}
            status, error = "done", None
            trades = out["trades"][-2000:]
            curve = out["equity_curve"]
        except Exception as e:
            status, error, metrics, trades, curve = "failed", f"{type(e).__name__}: {e}", {}, [], []
        async with self.app.sm() as s:
            b = await s.get(Backtest, bid)
            b.status, b.error, b.metrics, b.trades, b.equity_curve = status, error, metrics, trades, curve
            b.finished_at = utcnow()
            await s.commit()
        summary = (f"backtest #{bid} {strategy} on {symbol} {tf}: return {metrics.get('total_return_pct', 0):+.2f}%, "
                   f"{metrics.get('trades', 0)} trades, max DD {metrics.get('max_drawdown_pct', 0):.2f}%") \
            if status == "done" else f"backtest #{bid} failed: {error}"
        self.log(summary, level="decision" if status == "done" else "error", data={"id": bid, "metrics": metrics})
        self.app.hub.broadcast("backtest", {"id": bid, "status": status, "summary": summary})
        await self.app.notifier.notify(f"Backtest #{bid} {status}", summary, category="system",
                                       severity="info" if status == "done" else "warning",
                                       data={"url": f"/backtests/{bid}"}, push=False)


def _compact(m: dict) -> dict:
    keys = ("trades", "win_rate", "profit_factor", "expectancy", "total_return_pct", "max_drawdown_pct", "sharpe",
            "sortino", "payoff_ratio", "avg_r", "error")
    return {k: m.get(k) for k in keys if k in m}
