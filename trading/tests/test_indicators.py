"""Indicators checked against independent, straightforward reference implementations on REAL recorded BTC data,
plus the property every live/backtest computation relies on: causality (no value depends on future bars)."""
import math

import numpy as np
import pytest

from jarvis.market import indicators as ta
from tests.conftest import load_candles

DATA = np.array(load_candles("btc_usd_1h.json"), dtype=float)
O, H, L, C, V = DATA[:, 1], DATA[:, 2], DATA[:, 3], DATA[:, 4], DATA[:, 5]


def ref_ema(x, n):
    out = [math.nan] * len(x)
    seed = sum(x[:n]) / n
    out[n - 1] = seed
    k = 2 / (n + 1)
    for i in range(n, len(x)):
        out[i] = out[i - 1] + k * (x[i] - out[i - 1])
    return out


def ref_rsi(c, n=14):
    gains, losses = [], []
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    out = [math.nan] * len(c)
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    out[n] = 100 - 100 / (1 + ag / al) if al else 100.0
    for i in range(n, len(gains)):
        ag = (ag * (n - 1) + gains[i]) / n
        al = (al * (n - 1) + losses[i]) / n
        out[i + 1] = 100 - 100 / (1 + ag / al) if al else 100.0
    return out


def ref_atr(h, l, c, n=14):
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    out = [math.nan] * len(c)
    a = sum(tr[:n]) / n
    out[n - 1] = a
    for i in range(n, len(c)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def close(a, b, tol=1e-9):
    a, b = np.asarray(a, float), np.asarray(b, float)
    mask = ~np.isnan(b)
    assert np.array_equal(np.isnan(a), np.isnan(b)), "NaN warm-up regions differ"
    np.testing.assert_allclose(a[mask], b[mask], rtol=tol, atol=tol)


def test_sma_matches_mean_of_window():
    s = ta.sma(C, 20)
    for i in (19, 100, len(C) - 1):
        assert s[i] == pytest.approx(C[i - 19:i + 1].mean(), rel=1e-12)
    assert np.isnan(s[:19]).all()


def test_ema_matches_reference():
    close(ta.ema(C, 12), ref_ema(list(C), 12))
    close(ta.ema(C, 200), ref_ema(list(C), 200))


def test_rsi_matches_wilder_reference_and_is_bounded():
    r = ta.rsi(C, 14)
    close(r, ref_rsi(list(C), 14))
    valid = r[~np.isnan(r)]
    assert valid.min() >= 0 and valid.max() <= 100


def test_atr_matches_wilder_reference():
    close(ta.atr(H, L, C, 14), ref_atr(list(H), list(L), list(C), 14))


def test_macd_is_difference_of_emas():
    line, sig, hist = ta.macd(C)
    e12, e26 = np.array(ref_ema(list(C), 12)), np.array(ref_ema(list(C), 26))
    close(line, e12 - e26)
    np.testing.assert_allclose(hist[~np.isnan(hist)], (line - sig)[~np.isnan(hist)])


def test_bollinger_uses_population_std():
    up, mid, lo = ta.bollinger(C, 20, 2)
    i = 500
    w = C[i - 19:i + 1]
    assert mid[i] == pytest.approx(w.mean())
    assert up[i] == pytest.approx(w.mean() + 2 * w.std(ddof=0))
    assert lo[i] == pytest.approx(w.mean() - 2 * w.std(ddof=0))


def test_adx_range_and_direction():
    adx, pdi, mdi = ta.adx(H, L, C, 14)
    v = adx[~np.isnan(adx)]
    assert len(v) > 1000 and v.min() >= 0 and v.max() <= 100
    assert np.isnan(adx[:2 * 14 - 1]).all()        # first ADX value needs 2n-1 bars (TA-Lib convention)
    assert not np.isnan(adx[2 * 14 - 1])


def test_stochastic_bounds_and_donchian_excludes_current_bar():
    k, d = ta.stochastic(H, L, C)
    kv = k[~np.isnan(k)]
    assert kv.min() >= 0 and kv.max() <= 100
    hi, lo = ta.donchian(H, L, 20)
    i = 300
    assert hi[i] == pytest.approx(H[i - 20:i].max())      # previous 20 bars only
    assert lo[i] == pytest.approx(L[i - 20:i].min())


@pytest.mark.parametrize("fn", [
    lambda o, h, l, c, v: ta.ema(c, 50), lambda o, h, l, c, v: ta.rsi(c, 14),
    lambda o, h, l, c, v: ta.atr(h, l, c, 14), lambda o, h, l, c, v: ta.adx(h, l, c, 14)[0],
    lambda o, h, l, c, v: ta.macd(c)[2], lambda o, h, l, c, v: ta.bollinger(c)[0],
    lambda o, h, l, c, v: ta.stochastic(h, l, c)[1], lambda o, h, l, c, v: ta.obv(c, v),
])
def test_causality_no_lookahead(fn):
    """Values up to bar i are identical whether or not later bars exist."""
    full = fn(O, H, L, C, V)
    cut = 1200
    part = fn(O[:cut], H[:cut], L[:cut], C[:cut], V[:cut])
    np.testing.assert_allclose(part, full[:cut], equal_nan=True, rtol=1e-12)


def test_swing_levels_bracket_price():
    lv = ta.swing_levels(H[-400:], L[-400:], C[-400:])
    last = C[-1]
    assert all(s["price"] < last for s in lv["support"])
    assert all(r["price"] > last for r in lv["resistance"])
