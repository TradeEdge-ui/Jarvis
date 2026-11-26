"""Event-driven bar backtester.

Rules (chosen to avoid flattering results):
* Signals are computed on bar ``i``'s close and executed at bar ``i+1``'s open (no look-ahead).
* Entry/exit prices include slippage; every fill pays the fee (bps of notional).
* Stops/targets are checked intrabar starting with the entry bar (after its open); a gap through a level fills
  at the open.
  If a bar touches both stop and target, the STOP is assumed to fill first (conservative).
* Position size = equity × risk_per_trade / stop distance, capped at max_position_pct of equity (no leverage).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from jarvis.trading import metrics as M
from jarvis.trading import strategies as S


@dataclass
class BacktestConfig:
    initial_capital: float = 10_000.0
    risk_per_trade: float = 0.01
    fee_bps: float = 10.0
    slippage_bps: float = 2.0
    allow_short: bool = False
    max_position_pct: float = 1.0
    warmup: int = S.WARMUP


@dataclass
class BacktestResult:
    metrics: dict
    equity_curve: list[list[float]]
    trades: list[dict]
    bars: int
    start_ts: int
    end_ts: int
    benchmark_return_pct: float | None
    exposure_pct: float
    signals: int
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return M.clean({"metrics": self.metrics, "equity_curve": self.equity_curve, "trades": self.trades,
                        "bars": self.bars, "start_ts": self.start_ts, "end_ts": self.end_ts,
                        "benchmark_return_pct": self.benchmark_return_pct, "exposure_pct": self.exposure_pct,
                        "signals": self.signals, "warnings": self.warnings})


def _signals_for(strategy: str, ohlcv: np.ndarray, params: dict | None, weights: dict | None) -> S.Signals:
    if strategy == "ensemble":
        sigs = {name: S.compute(name, ohlcv, (params or {}).get(name)) for name in S.FUNCS}
        return S.ensemble(sigs, weights or {n: 1.0 for n in S.FUNCS})
    return S.compute(strategy, ohlcv, params)


def run_backtest(ohlcv: list | np.ndarray, strategy: str, params: dict | None = None,
                 config: BacktestConfig | None = None, weights: dict | None = None) -> BacktestResult:
    cfg = config or BacktestConfig()
    arr = np.asarray(ohlcv, dtype=float)
    n = len(arr)
    warnings: list[str] = []
    if n < cfg.warmup + 20:
        raise ValueError(f"need at least {cfg.warmup + 20} bars, got {n}")
    ts, o, h, l, c = arr[:, 0], arr[:, 1], arr[:, 2], arr[:, 3], arr[:, 4]
    sig = _signals_for(strategy, arr, params, weights)
    slip = cfg.slippage_bps / 1e4
    fee_rate = cfg.fee_bps / 1e4

    cash = cfg.initial_capital
    pos: dict | None = None
    pending: tuple | None = None
    trades: list[dict] = []
    curve: list[list[float]] = []
    bars_in_market = 0
    signal_count = 0

    def close(price: float, i: int, reason: str):
        nonlocal cash, pos
        d, qty = pos["dir"], pos["qty"]
        fill = price * (1 - slip) if d > 0 else price * (1 + slip)
        fee = abs(qty * fill) * fee_rate
        cash += d * qty * fill - fee
        pnl = d * qty * (fill - pos["entry"]) - pos["fee"] - fee
        risk = pos["risk"]
        trades.append({"direction": d, "entry_ts": int(ts[pos["i"]]), "exit_ts": int(ts[i]), "entry": pos["entry"],
                       "exit": fill, "qty": qty, "pnl": pnl, "pnl_pct": pnl / pos["equity_at_entry"] * 100,
                       "r_multiple": pnl / risk if risk > 0 else None, "fees": pos["fee"] + fee,
                       "holding_seconds": int(ts[i] - ts[pos["i"]]), "exit_reason": reason})
        pos = None

    for i in range(cfg.warmup, n):
        # 1) execute the order decided at the previous close, at this bar's open
        if pending is not None:
            kind = pending[0]
            if kind == "exit" and pos is not None:
                close(o[i], i, pending[1])
            elif kind == "enter" and pos is None:
                _, d, stop_d, tp_d = pending
                entry = o[i] * (1 + slip) if d > 0 else o[i] * (1 - slip)
                equity = cash
                qty = (equity * cfg.risk_per_trade) / stop_d
                qty = min(qty, equity * cfg.max_position_pct / entry)
                if qty > 0:
                    fee = qty * entry * fee_rate
                    cash -= d * qty * entry + fee
                    pos = {"dir": d, "qty": qty, "entry": entry, "stop": entry - d * stop_d,
                           "tp": entry + d * tp_d if tp_d and np.isfinite(tp_d) else None, "i": i, "fee": fee,
                           "risk": qty * stop_d, "equity_at_entry": equity}
            pending = None

        # 2) protective orders inside this bar
        if pos is not None:
            d, stop, tp = pos["dir"], pos["stop"], pos["tp"]
            if d > 0:
                if l[i] <= stop:
                    close(o[i] if o[i] < stop else stop, i, "stop_loss")
                elif tp is not None and h[i] >= tp:
                    close(o[i] if o[i] > tp else tp, i, "take_profit")
            else:
                if h[i] >= stop:
                    close(o[i] if o[i] > stop else stop, i, "stop_loss")
                elif tp is not None and l[i] <= tp:
                    close(o[i] if o[i] < tp else tp, i, "take_profit")

        # 3) mark to market at the close
        equity = cash + (pos["dir"] * pos["qty"] * c[i] if pos else 0.0)
        curve.append([float(ts[i]), float(equity)])
        if pos is not None:
            bars_in_market += 1

        # 4) decide for the next bar
        if i < n - 1:
            if pos is not None:
                if (pos["dir"] > 0 and sig.exit_long[i]) or (pos["dir"] < 0 and sig.exit_short[i]):
                    pending = ("exit", "signal")
            else:
                d = int(sig.entry[i])
                if d != 0:
                    signal_count += 1
                    if d < 0 and not cfg.allow_short:
                        continue
                    stop_d, tp_d = float(sig.stop_dist[i]), float(sig.tp_dist[i])
                    if np.isfinite(stop_d) and stop_d > 0:
                        pending = ("enter", d, stop_d, tp_d)

    if pos is not None:
        close(c[-1], n - 1, "end_of_test")
        curve[-1][1] = cash
        warnings.append("position still open at the end was closed at the last close")

    eq = [p[1] for p in curve]
    tss = [p[0] for p in curve]
    m = {**M.equity_stats(tss, eq), **M.trade_stats(trades)}
    m["final_equity"] = eq[-1] if eq else cfg.initial_capital
    if len(trades) < 20:
        warnings.append(f"only {len(trades)} trades — statistics are not reliable")
    bench = (c[-1] / c[cfg.warmup] - 1) * 100 if c[cfg.warmup] > 0 else None
    step = max(1, len(curve) // 600)          # keep payloads small for the UI
    sampled = curve[::step]
    if sampled[-1] != curve[-1]:
        sampled.append(curve[-1])
    return BacktestResult(metrics=M.clean(m), equity_curve=sampled, trades=trades, bars=n,
                          start_ts=int(ts[cfg.warmup]), end_ts=int(ts[-1]), benchmark_return_pct=bench,
                          exposure_pct=bars_in_market / max(1, n - cfg.warmup) * 100, signals=signal_count,
                          warnings=warnings)


def walk_forward(ohlcv, strategy: str, params: dict | None = None, config: BacktestConfig | None = None,
                 split: float = 0.7, weights: dict | None = None) -> dict:
    """In-sample / out-of-sample split. The OOS run gets ``warmup`` bars of the IS tail for indicator history."""
    cfg = config or BacktestConfig()
    arr = np.asarray(ohlcv, dtype=float)
    cut = int(len(arr) * split)
    out = {}
    try:
        out["in_sample"] = run_backtest(arr[:cut], strategy, params, cfg, weights).metrics
    except ValueError as e:
        out["in_sample"] = {"error": str(e)}
    try:
        out["out_of_sample"] = run_backtest(arr[max(0, cut - cfg.warmup):], strategy, params, cfg, weights).metrics
    except ValueError as e:
        out["out_of_sample"] = {"error": str(e)}
    return out
