"""Strategy library. Each strategy is a pure, causal, vectorised function of OHLCV arrays.

The SAME code runs live (Trading Strategy agent, last closed bar) and in backtests (every bar), so a backtest is an
honest evaluation of the live rule. For every bar ``i`` (using data up to and including ``i``) a strategy returns:

* ``entry[i]``      +1 enter long, −1 enter short, 0 nothing (an *event*: fresh signal on this bar)
* ``exit_long[i]`` / ``exit_short[i]`` — rule-based exit for an open position
* ``bias[i]``       current directional lean in [−1, 1] (used for ensemble voting and UI)
* ``stop_dist[i]`` / ``tp_dist[i]`` — protective distances in price units (ATR-based)
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from jarvis.market import indicators as ta


@dataclass
class StrategySpec:
    name: str
    title: str
    style: str
    description: str
    params: dict[str, float]


@dataclass
class Signals:
    entry: np.ndarray
    exit_long: np.ndarray
    exit_short: np.ndarray
    bias: np.ndarray
    stop_dist: np.ndarray
    tp_dist: np.ndarray
    strength: np.ndarray
    features: dict[str, np.ndarray] = field(default_factory=dict)


SPECS: dict[str, StrategySpec] = {
    "ema_trend": StrategySpec(
        "ema_trend", "EMA Trend Following", "trend",
        "Enter on a fast/slow EMA crossover in the direction of the long EMA when ADX confirms a trending market. "
        "Exit when the EMAs cross back.",
        {"fast": 12, "slow": 26, "trend": 100, "adx_min": 20, "stop_atr": 2.0, "tp_atr": 3.0}),
    "rsi_reversion": StrategySpec(
        "rsi_reversion", "RSI Mean Reversion", "mean_reversion",
        "In ranging markets (low ADX), buy when RSI recovers from oversold after price pierced the lower Bollinger "
        "band (mirror for shorts). Target the band middle; exit when RSI normalises.",
        {"rsi_n": 14, "lower": 30, "upper": 70, "bb_n": 20, "bb_k": 2.0, "adx_max": 25, "stop_atr": 1.5,
         "exit_long_rsi": 55, "exit_short_rsi": 45}),
    "donchian_breakout": StrategySpec(
        "donchian_breakout", "Donchian Breakout", "breakout",
        "Enter when price closes beyond the prior N-bar high/low on above-average volume. Exit on a close through the "
        "shorter opposite channel.",
        {"n": 20, "exit_n": 10, "vol_mult": 1.5, "stop_atr": 2.0, "tp_atr": 4.0}),
    "macd_momentum": StrategySpec(
        "macd_momentum", "MACD Momentum", "momentum",
        "Enter on a MACD/signal crossover with an expanding histogram, price on the right side of EMA50 and RSI not "
        "stretched. Exit on the opposite crossover.",
        {"fast": 12, "slow": 26, "signal": 9, "ema_filter": 50, "stop_atr": 2.0, "tp_atr": 3.0}),
}

WARMUP = 210   # bars needed before any strategy is trusted (EMA100 + ADX + slack)


def _p(name: str, overrides: dict | None) -> dict:
    p = dict(SPECS[name].params)
    for k, v in (overrides or {}).items():
        if k in p:
            p[k] = float(v)
    return p


def _cross_up(a, b):
    pa, pb = ta.shift(a), ta.shift(b)
    with np.errstate(invalid="ignore"):
        return (a > b) & (pa <= pb)


def _cross_dn(a, b):
    pa, pb = ta.shift(a), ta.shift(b)
    with np.errstate(invalid="ignore"):
        return (a < b) & (pa >= pb)


def _nz(x, fill=0.0):
    return np.where(np.isfinite(x), x, fill)


def ema_trend(o, h, l, c, v, p) -> Signals:
    ef, es, et = ta.ema(c, int(p["fast"])), ta.ema(c, int(p["slow"])), ta.ema(c, int(p["trend"]))
    a = ta.atr(h, l, c, 14)
    adx, _, _ = ta.adx(h, l, c, 14)
    with np.errstate(invalid="ignore"):
        trending = adx > p["adx_min"]
        long_ = _cross_up(ef, es) & (c > et) & trending
        short_ = _cross_dn(ef, es) & (c < et) & trending
        spread = _nz((ef - es) / a)
        aligned = np.where(np.sign(spread) == np.sign(_nz(c - et)), 1.0, 0.5)
        bias = np.clip(spread, -1, 1) * aligned
        strength = np.clip(0.5 + _nz((adx - p["adx_min"]) / 40), 0, 1)
        exit_long, exit_short = ef < es, ef > es
    entry = np.where(long_, 1, np.where(short_, -1, 0))
    return Signals(entry, _nz(exit_long, 0).astype(bool), _nz(exit_short, 0).astype(bool), bias,
                   p["stop_atr"] * a, p["tp_atr"] * a, strength, {"ema_fast": ef, "ema_slow": es, "ema_trend": et,
                                                                   "adx": adx, "atr": a})


def rsi_reversion(o, h, l, c, v, p) -> Signals:
    r = ta.rsi(c, int(p["rsi_n"]))
    up, mid, lo = ta.bollinger(c, int(p["bb_n"]), p["bb_k"])
    a = ta.atr(h, l, c, 14)
    adx, _, _ = ta.adx(h, l, c, 14)
    pr = ta.shift(r)
    with np.errstate(invalid="ignore"):
        ranging = adx < p["adx_max"]
        pierced_lo = (l < lo) | (ta.shift(l) < ta.shift(lo))
        pierced_up = (h > up) | (ta.shift(h) > ta.shift(up))
        long_ = (pr < p["lower"]) & (r >= p["lower"]) & pierced_lo & ranging
        short_ = (pr > p["upper"]) & (r <= p["upper"]) & pierced_up & ranging
        tp = np.maximum(np.abs(mid - c), a)
        bias = np.clip(_nz((50 - r) / 30), -1, 1) * np.where(ranging, 1.0, 0.3)
        strength = np.clip(_nz(np.abs(50 - r) / 30), 0, 1)
        exit_long = (r > p["exit_long_rsi"]) | (c >= mid)
        exit_short = (r < p["exit_short_rsi"]) | (c <= mid)
    entry = np.where(long_, 1, np.where(short_, -1, 0))
    return Signals(entry, _nz(exit_long, 0).astype(bool), _nz(exit_short, 0).astype(bool), bias,
                   p["stop_atr"] * a, tp, strength, {"rsi": r, "bb_upper": up, "bb_mid": mid, "bb_lower": lo,
                                                     "adx": adx, "atr": a})


def donchian_breakout(o, h, l, c, v, p) -> Signals:
    n, xn = int(p["n"]), int(p["exit_n"])
    hi, lo = ta.donchian(h, l, n)
    xhi, xlo = ta.donchian(h, l, xn)
    vavg = ta.shift(ta.sma(v, n))
    a = ta.atr(h, l, c, 14)
    with np.errstate(invalid="ignore", divide="ignore"):
        vol_ok = v > p["vol_mult"] * vavg
        long_ = (c > hi) & vol_ok
        short_ = (c < lo) & vol_ok
        width = hi - lo
        bias = np.clip(_nz((c - (hi + lo) / 2) / (width / 2)), -1, 1)
        strength = np.clip(_nz(v / (vavg * 3)), 0, 1)
        exit_long, exit_short = c < xlo, c > xhi
    entry = np.where(long_, 1, np.where(short_, -1, 0))
    return Signals(entry, _nz(exit_long, 0).astype(bool), _nz(exit_short, 0).astype(bool), bias,
                   p["stop_atr"] * a, p["tp_atr"] * a, strength, {"donchian_high": hi, "donchian_low": lo, "atr": a})


def macd_momentum(o, h, l, c, v, p) -> Signals:
    line, sig, hist = ta.macd(c, int(p["fast"]), int(p["slow"]), int(p["signal"]))
    ef = ta.ema(c, int(p["ema_filter"]))
    r = ta.rsi(c, 14)
    a = ta.atr(h, l, c, 14)
    with np.errstate(invalid="ignore", divide="ignore"):
        expanding = np.abs(hist) > np.abs(ta.shift(hist))
        long_ = _cross_up(line, sig) & expanding & (c > ef) & (r >= 45) & (r <= 70)
        short_ = _cross_dn(line, sig) & expanding & (c < ef) & (r >= 30) & (r <= 55)
        bias = np.clip(_nz(hist / (0.5 * a)), -1, 1)
        strength = np.clip(_nz(np.abs(hist) / (0.25 * a)), 0, 1)
        exit_long, exit_short = line < sig, line > sig
    entry = np.where(long_, 1, np.where(short_, -1, 0))
    return Signals(entry, _nz(exit_long, 0).astype(bool), _nz(exit_short, 0).astype(bool), bias,
                   p["stop_atr"] * a, p["tp_atr"] * a, strength, {"macd": line, "macd_signal": sig, "macd_hist": hist,
                                                                   "ema_filter": ef, "rsi": r, "atr": a})


FUNCS = {"ema_trend": ema_trend, "rsi_reversion": rsi_reversion, "donchian_breakout": donchian_breakout,
         "macd_momentum": macd_momentum}


def compute(name: str, ohlcv: np.ndarray | list, params: dict | None = None) -> Signals:
    """``ohlcv``: rows of [ts, open, high, low, close, volume]."""
    if name not in FUNCS:
        raise ValueError(f"unknown strategy '{name}' (available: {', '.join(FUNCS)})")
    arr = np.asarray(ohlcv, dtype=float)
    o, h, l, c, v = arr[:, 1], arr[:, 2], arr[:, 3], arr[:, 4], arr[:, 5]
    return FUNCS[name](o, h, l, c, v, _p(name, params))


def ensemble(signals: dict[str, Signals], weights: dict[str, float]) -> Signals:
    """Weighted vote of strategies: entry fires when the weighted fresh-entry vote reaches 0.5 of total weight
    of strategies voting that bar; distances come from the highest-weighted strategy that fired."""
    names = [n for n in signals if weights.get(n, 0) > 0]
    if not names:
        names = list(signals)
        weights = {n: 1.0 for n in names}
    n = len(next(iter(signals.values())).entry)
    total = sum(weights[k] for k in names)
    vote = np.zeros(n)
    bias = np.zeros(n)
    for k in names:
        vote += weights[k] * signals[k].entry
        bias += weights[k] * signals[k].bias
    vote /= total
    bias /= total
    entry = np.where(vote >= 0.25, 1, np.where(vote <= -0.25, -1, 0))
    order = sorted(names, key=lambda k: -weights[k])
    stop = np.full(n, np.nan)
    tp = np.full(n, np.nan)
    for k in reversed(order):     # highest weight written last wins
        fired = signals[k].entry != 0
        stop = np.where(fired, signals[k].stop_dist, stop)
        tp = np.where(fired, signals[k].tp_dist, tp)
    first = signals[order[0]]
    stop = np.where(np.isnan(stop), first.stop_dist, stop)
    tp = np.where(np.isnan(tp), first.tp_dist, tp)
    exit_long = np.zeros(n, bool)
    exit_short = np.zeros(n, bool)
    for k in names:
        exit_long |= signals[k].exit_long & (signals[k].bias < 0)
        exit_short |= signals[k].exit_short & (signals[k].bias > 0)
    # exit only when the weighted bias has turned against the position
    exit_long &= bias < -0.1
    exit_short &= bias > 0.1
    strength = np.clip(np.abs(vote), 0, 1)
    return Signals(entry, exit_long, exit_short, bias, stop, tp, strength)


def describe(name: str) -> dict:
    s = SPECS[name]
    return {"name": s.name, "title": s.title, "style": s.style, "description": s.description, "params": s.params}
