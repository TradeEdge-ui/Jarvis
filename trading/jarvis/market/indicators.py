"""Technical indicators (numpy). Conventions follow the standard definitions:

* EMA is seeded with the SMA of the first ``n`` values (TA-Lib convention), alpha = 2/(n+1).
* RSI / ATR / ADX use Wilder's smoothing (alpha = 1/n), seeded with a simple average.
* Leading values that cannot be computed are NaN. Every function is causal: value ``i`` uses data ``<= i`` only.
"""
from __future__ import annotations

import numpy as np

NaN = np.nan


def _arr(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


def sma(x, n: int) -> np.ndarray:
    x = _arr(x)
    out = np.full_like(x, NaN)
    if len(x) < n:
        return out
    c = np.cumsum(np.insert(x, 0, 0.0))
    out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def _seeded_recursive(x: np.ndarray, n: int, alpha: float) -> np.ndarray:
    out = np.full_like(x, NaN)
    valid = np.where(~np.isnan(x))[0]
    if len(valid) < n:
        return out
    start = valid[0]
    if len(x) - start < n:
        return out
    seed_end = start + n
    prev = float(np.mean(x[start:seed_end]))
    out[seed_end - 1] = prev
    for i in range(seed_end, len(x)):
        v = x[i]
        if np.isnan(v):
            out[i] = prev
            continue
        prev = prev + alpha * (v - prev)
        out[i] = prev
    return out


def ema(x, n: int) -> np.ndarray:
    return _seeded_recursive(_arr(x), n, 2.0 / (n + 1))


def rma(x, n: int) -> np.ndarray:
    """Wilder's moving average."""
    return _seeded_recursive(_arr(x), n, 1.0 / n)


def rsi(close, n: int = 14) -> np.ndarray:
    c = _arr(close)
    out = np.full_like(c, NaN)
    if len(c) <= n:
        return out
    d = np.diff(c)
    gains = np.where(d > 0, d, 0.0)
    losses = np.where(d < 0, -d, 0.0)
    avg_g = float(np.mean(gains[:n]))
    avg_l = float(np.mean(losses[:n]))

    def val(g, l):
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / l)

    out[n] = val(avg_g, avg_l)
    for i in range(n, len(d)):
        avg_g = (avg_g * (n - 1) + gains[i]) / n
        avg_l = (avg_l * (n - 1) + losses[i]) / n
        out[i + 1] = val(avg_g, avg_l)
    return out


def macd(close, fast: int = 12, slow: int = 26, signal: int = 9):
    c = _arr(close)
    line = ema(c, fast) - ema(c, slow)
    sig = ema(line, signal)
    return line, sig, line - sig


def rolling_std(x, n: int) -> np.ndarray:
    x = _arr(x)
    out = np.full_like(x, NaN)
    if len(x) < n:
        return out
    w = np.lib.stride_tricks.sliding_window_view(x, n)
    out[n - 1:] = w.std(axis=1)
    return out


def bollinger(close, n: int = 20, k: float = 2.0):
    mid = sma(close, n)
    sd = rolling_std(close, n)
    return mid + k * sd, mid, mid - k * sd


def true_range(high, low, close) -> np.ndarray:
    h, l, c = _arr(high), _arr(low), _arr(close)
    prev = np.concatenate(([c[0]], c[:-1]))
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev), np.abs(l - prev)))
    tr[0] = h[0] - l[0]
    return tr


def atr(high, low, close, n: int = 14) -> np.ndarray:
    return rma(true_range(high, low, close), n)


def adx(high, low, close, n: int = 14):
    """Returns (adx, plus_di, minus_di)."""
    h, l, c = _arr(high), _arr(low), _arr(close)
    size = len(c)
    nan = np.full(size, NaN)
    if size < 2 * n + 1:
        return nan, nan.copy(), nan.copy()
    up = h[1:] - h[:-1]
    down = l[:-1] - l[1:]
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = true_range(h, l, c)[1:]
    # Wilder smoothing in "sum" form (TA-Lib): first value is the sum of the first n
    def wilder_sum(x):
        out = np.full(len(x), NaN)
        s = float(np.sum(x[:n]))
        out[n - 1] = s
        for i in range(n, len(x)):
            s = s - s / n + x[i]
            out[i] = s
        return out
    str_, spdm, smdm = wilder_sum(tr), wilder_sum(plus_dm), wilder_sum(minus_dm)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100 * spdm / str_
        mdi = 100 * smdm / str_
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    dx = np.where(np.isfinite(dx), dx, 0.0)
    adx_v = np.full(len(dx), NaN)
    first = n - 1
    if len(dx) >= first + n:
        a = float(np.mean(dx[first:first + n]))
        adx_v[first + n - 1] = a
        for i in range(first + n, len(dx)):
            a = (a * (n - 1) + dx[i]) / n
            adx_v[i] = a
    pad = lambda v: np.concatenate(([NaN], v))
    pdi = np.where(np.arange(len(pdi)) >= n - 1, pdi, NaN)
    mdi = np.where(np.arange(len(mdi)) >= n - 1, mdi, NaN)
    return pad(adx_v), pad(pdi), pad(mdi)


def stochastic(high, low, close, k: int = 14, d: int = 3):
    h, l, c = _arr(high), _arr(low), _arr(close)
    out = np.full_like(c, NaN)
    if len(c) >= k:
        hh = np.lib.stride_tricks.sliding_window_view(h, k).max(axis=1)
        ll = np.lib.stride_tricks.sliding_window_view(l, k).min(axis=1)
        rng = hh - ll
        with np.errstate(divide="ignore", invalid="ignore"):
            out[k - 1:] = np.where(rng > 0, 100 * (c[k - 1:] - ll) / rng, 50.0)
    return out, sma_nan(out, d)


def sma_nan(x, n: int) -> np.ndarray:
    """SMA over a series with a NaN prefix."""
    x = _arr(x)
    out = np.full_like(x, NaN)
    valid = np.where(~np.isnan(x))[0]
    if len(valid) == 0:
        return out
    s = valid[0]
    out[s:] = sma(x[s:], n)
    return out


def obv(close, volume) -> np.ndarray:
    c, v = _arr(close), _arr(volume)
    direction = np.sign(np.diff(c, prepend=c[0]))
    return np.cumsum(direction * v)


def rolling_max(x, n: int) -> np.ndarray:
    x = _arr(x)
    out = np.full_like(x, NaN)
    if len(x) >= n:
        out[n - 1:] = np.lib.stride_tricks.sliding_window_view(x, n).max(axis=1)
    return out


def rolling_min(x, n: int) -> np.ndarray:
    x = _arr(x)
    out = np.full_like(x, NaN)
    if len(x) >= n:
        out[n - 1:] = np.lib.stride_tricks.sliding_window_view(x, n).min(axis=1)
    return out


def shift(x, k: int = 1) -> np.ndarray:
    x = _arr(x)
    out = np.full_like(x, NaN)
    if k < len(x):
        out[k:] = x[:-k]
    return out


def donchian(high, low, n: int = 20):
    """Channel of the PREVIOUS n bars (excludes the current bar) — suitable for breakout tests."""
    return shift(rolling_max(high, n)), shift(rolling_min(low, n))


def roc(close, n: int) -> np.ndarray:
    c = _arr(close)
    out = np.full_like(c, NaN)
    if len(c) > n:
        out[n:] = (c[n:] / c[:-n] - 1.0) * 100
    return out


def rolling_vwap(high, low, close, volume, n: int = 20) -> np.ndarray:
    tp = (_arr(high) + _arr(low) + _arr(close)) / 3
    v = _arr(volume)
    num, den = sma(tp * v, n), sma(v, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(den > 0, num / den, NaN)


def zscore(x, n: int = 20) -> np.ndarray:
    m, s = sma(x, n), rolling_std(x, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(s > 0, (_arr(x) - m) / s, 0.0)


def swing_levels(high, low, close, left: int = 3, right: int = 3, max_levels: int = 6,
                 tolerance_atr: float = 0.5) -> dict:
    """Support/resistance from confirmed swing pivots, clustered within ``tolerance_atr`` × ATR."""
    h, l, c = _arr(high), _arr(low), _arr(close)
    if len(c) < left + right + 15:
        return {"support": [], "resistance": []}
    a = atr(h, l, c, 14)
    tol = float(np.nanmean(a[-50:])) * tolerance_atr if np.any(~np.isnan(a)) else 0.0
    pivots: list[tuple[float, int]] = []
    for i in range(left, len(c) - right):
        if h[i] == h[i - left:i + right + 1].max():
            pivots.append((float(h[i]), i))
        if l[i] == l[i - left:i + right + 1].min():
            pivots.append((float(l[i]), i))
    clusters: list[list[float]] = []
    for price, _ in sorted(pivots):
        if clusters and abs(price - np.mean(clusters[-1])) <= tol:
            clusters[-1].append(price)
        else:
            clusters.append([price])
    levels = sorted(((float(np.mean(cl)), len(cl)) for cl in clusters), key=lambda t: -t[1])
    last = float(c[-1])
    support = sorted([lv for lv in levels if lv[0] < last], key=lambda t: last - t[0])[:max_levels // 2]
    resistance = sorted([lv for lv in levels if lv[0] > last], key=lambda t: t[0] - last)[:max_levels // 2]
    return {"support": [{"price": p, "touches": n} for p, n in support],
            "resistance": [{"price": p, "touches": n} for p, n in resistance]}


def last(x) -> float | None:
    x = _arr(x)
    if len(x) == 0 or np.isnan(x[-1]):
        return None
    return float(x[-1])
