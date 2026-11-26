"""Performance and risk statistics (used by backtests, the P&L agent and the mathematics agent)."""
from __future__ import annotations

import math

import numpy as np

YEAR_SECONDS = 365.25 * 86400


def periods_per_year(timestamps: list[float] | np.ndarray) -> float | None:
    ts = np.asarray(timestamps, dtype=float)
    if len(ts) < 3:
        return None
    span = ts[-1] - ts[0]
    if span <= 0:
        return None
    return (len(ts) - 1) / (span / YEAR_SECONDS)


def returns_from_equity(equity) -> np.ndarray:
    e = np.asarray(equity, dtype=float)
    if len(e) < 2:
        return np.array([])
    prev = e[:-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(prev > 0, e[1:] / prev - 1.0, 0.0)
    return r


def max_drawdown(equity) -> tuple[float, int]:
    """(max drawdown as a positive fraction, longest drawdown length in periods)."""
    e = np.asarray(equity, dtype=float)
    if len(e) == 0:
        return 0.0, 0
    peak = np.maximum.accumulate(e)
    with np.errstate(divide="ignore", invalid="ignore"):
        dd = np.where(peak > 0, (peak - e) / peak, 0.0)
    longest = cur = 0
    for v in dd:
        cur = cur + 1 if v > 0 else 0
        longest = max(longest, cur)
    return float(dd.max()), longest


def sharpe(returns, ppy: float | None) -> float | None:
    r = np.asarray(returns, dtype=float)
    if len(r) < 3 or not ppy:
        return None
    sd = r.std(ddof=1)
    if sd == 0:
        return None
    return float(r.mean() / sd * math.sqrt(ppy))


def sortino(returns, ppy: float | None) -> float | None:
    r = np.asarray(returns, dtype=float)
    if len(r) < 3 or not ppy:
        return None
    downside = np.sqrt(np.mean(np.minimum(r, 0.0) ** 2))
    if downside == 0:
        return None
    return float(r.mean() / downside * math.sqrt(ppy))


def var_cvar(returns, level: float = 0.95) -> tuple[float | None, float | None]:
    """Historical VaR/CVaR as positive loss fractions per period."""
    r = np.asarray(returns, dtype=float)
    if len(r) < 20:
        return None, None
    q = np.quantile(r, 1 - level)
    tail = r[r <= q]
    return float(-q), float(-tail.mean()) if len(tail) else None


def parametric_var(returns, level: float = 0.95) -> float | None:
    r = np.asarray(returns, dtype=float)
    if len(r) < 20:
        return None
    z = {0.95: 1.6448536, 0.99: 2.3263479}.get(level, 1.6448536)
    return float(-(r.mean() - z * r.std(ddof=1)))


def trade_stats(trades: list[dict]) -> dict:
    pnls = np.array([t["pnl"] for t in trades], dtype=float)
    n = len(pnls)
    if n == 0:
        return {"trades": 0, "win_rate": None, "profit_factor": None, "expectancy": None, "avg_win": None,
                "avg_loss": None, "payoff_ratio": None, "best": None, "worst": None, "avg_r": None,
                "gross_profit": 0.0, "gross_loss": 0.0, "avg_holding_hours": None, "max_consecutive_losses": 0}
    wins, losses = pnls[pnls > 0], pnls[pnls <= 0]
    gp, gl = float(wins.sum()), float(-losses.sum())
    rs = [t["r_multiple"] for t in trades if t.get("r_multiple") is not None]
    holds = [t["holding_seconds"] for t in trades if t.get("holding_seconds") is not None]
    streak = worst_streak = 0
    for p in pnls:
        streak = streak + 1 if p <= 0 else 0
        worst_streak = max(worst_streak, streak)
    avg_win = float(wins.mean()) if len(wins) else None
    avg_loss = float(losses.mean()) if len(losses) else None
    return {
        "trades": n, "win_rate": float(len(wins) / n), "profit_factor": (gp / gl) if gl > 0 else (None if gp == 0 else math.inf),
        "expectancy": float(pnls.mean()), "avg_win": avg_win, "avg_loss": avg_loss,
        "payoff_ratio": (avg_win / abs(avg_loss)) if avg_win and avg_loss else None,
        "best": float(pnls.max()), "worst": float(pnls.min()), "avg_r": float(np.mean(rs)) if rs else None,
        "gross_profit": gp, "gross_loss": gl, "avg_holding_hours": float(np.mean(holds)) / 3600 if holds else None,
        "max_consecutive_losses": worst_streak,
    }


def equity_stats(timestamps, equity) -> dict:
    e = np.asarray(equity, dtype=float)
    if len(e) < 2:
        return {"total_return_pct": 0.0, "cagr_pct": None, "volatility_pct": None, "sharpe": None, "sortino": None,
                "max_drawdown_pct": 0.0, "max_drawdown_periods": 0, "calmar": None, "var95_pct": None,
                "cvar95_pct": None}
    ppy = periods_per_year(timestamps)
    r = returns_from_equity(e)
    total = e[-1] / e[0] - 1 if e[0] > 0 else 0.0
    span_years = (float(timestamps[-1]) - float(timestamps[0])) / YEAR_SECONDS
    cagr = (e[-1] / e[0]) ** (1 / span_years) - 1 if span_years >= 30 / 365.25 and e[0] > 0 and e[-1] > 0 else None
    mdd, mdd_len = max_drawdown(e)
    vol = float(r.std(ddof=1) * math.sqrt(ppy)) if ppy and len(r) > 2 else None
    v, cv = var_cvar(r)
    return {
        "total_return_pct": float(total * 100), "cagr_pct": float(cagr * 100) if cagr is not None else None,
        "volatility_pct": vol * 100 if vol is not None else None, "sharpe": sharpe(r, ppy), "sortino": sortino(r, ppy),
        "max_drawdown_pct": mdd * 100, "max_drawdown_periods": mdd_len,
        "calmar": (cagr / mdd) if cagr is not None and mdd > 0 else None,
        "var95_pct": v * 100 if v is not None else None, "cvar95_pct": cv * 100 if cv is not None else None,
    }


def monte_carlo(trade_pnls: list[float], start_equity: float, runs: int = 2000, seed: int = 7) -> dict | None:
    """Bootstrap the trade sequence (with replacement) to estimate outcome dispersion."""
    p = np.asarray(trade_pnls, dtype=float)
    if len(p) < 5 or start_equity <= 0:
        return None
    rng = np.random.default_rng(seed)
    samples = rng.choice(p, size=(runs, len(p)), replace=True)
    paths = start_equity + np.cumsum(samples, axis=1)
    finals = paths[:, -1]
    peaks = np.maximum.accumulate(np.concatenate([np.full((runs, 1), start_equity), paths], axis=1), axis=1)[:, 1:]
    dds = np.max((peaks - paths) / peaks, axis=1)
    pct = lambda a, q: float(np.percentile(a, q))
    return {"runs": runs, "trades_per_run": len(p),
            "final_return_pct": {"p5": pct(finals / start_equity - 1, 5) * 100,
                                 "p50": pct(finals / start_equity - 1, 50) * 100,
                                 "p95": pct(finals / start_equity - 1, 95) * 100},
            "max_drawdown_pct": {"p50": pct(dds, 50) * 100, "p95": pct(dds, 95) * 100},
            "probability_of_loss": float(np.mean(finals < start_equity))}


def correlation_matrix(series: dict[str, list[float]], min_points: int = 20) -> dict[str, dict[str, float]]:
    """Pearson correlation of simple returns for aligned close series (same length, same timestamps)."""
    names = [k for k, v in series.items() if len(v) >= min_points + 1]
    if len(names) < 2:
        return {}
    n = min(len(series[k]) for k in names)
    rets = np.array([returns_from_equity(np.asarray(series[k][-n:], dtype=float)) for k in names])
    with np.errstate(divide="ignore", invalid="ignore"):
        c = np.corrcoef(rets)
    out: dict[str, dict[str, float]] = {}
    for i, a in enumerate(names):
        out[a] = {}
        for j, b in enumerate(names):
            v = c[i, j]
            out[a][b] = round(float(v), 4) if np.isfinite(v) else 0.0
    return out


def clean(d):
    """JSON-safe: replace inf/nan with None, round floats."""
    if isinstance(d, dict):
        return {k: clean(v) for k, v in d.items()}
    if isinstance(d, list):
        return [clean(v) for v in d]
    if isinstance(d, float):
        if not math.isfinite(d):
            return None
        return round(d, 6)
    return d
