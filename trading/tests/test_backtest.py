"""Backtester and strategy invariants on real recorded BTC/ETH hourly data."""
import numpy as np
import pytest

from jarvis.trading import metrics as M
from jarvis.trading import strategies as S
from jarvis.trading.backtest import BacktestConfig, run_backtest, walk_forward
from tests.conftest import load_candles

BTC = np.array(load_candles("btc_usd_1h.json"), dtype=float)
ETH = np.array(load_candles("eth_usd_1h.json"), dtype=float)


@pytest.mark.parametrize("name", list(S.FUNCS))
def test_strategy_signals_are_causal(name):
    full = S.compute(name, BTC)
    cut = 1500
    part = S.compute(name, BTC[:cut])
    np.testing.assert_array_equal(part.entry, full.entry[:cut])
    np.testing.assert_array_equal(part.exit_long, full.exit_long[:cut])
    np.testing.assert_allclose(part.stop_dist, full.stop_dist[:cut], equal_nan=True)


@pytest.mark.parametrize("name", list(S.FUNCS) + ["ensemble"])
@pytest.mark.parametrize("short", [False, True])
def test_accounting_identity(name, short):
    """Final equity == initial capital + sum of trade P&L (every fee and slippage is inside trade P&L)."""
    cfg = BacktestConfig(allow_short=short)
    r = run_backtest(BTC, name, config=cfg)
    total = sum(t["pnl"] for t in r.trades)
    assert r.metrics["final_equity"] == pytest.approx(cfg.initial_capital + total, rel=1e-9, abs=1e-6)
    if not short:
        assert all(t["direction"] == 1 for t in r.trades)
    for t in r.trades:
        assert t["entry_ts"] <= t["exit_ts"]
        assert t["fees"] > 0


def test_costs_reduce_performance():
    free = run_backtest(BTC, "donchian_breakout", config=BacktestConfig(fee_bps=0, slippage_bps=0))
    costly = run_backtest(BTC, "donchian_breakout", config=BacktestConfig(fee_bps=25, slippage_bps=10))
    assert costly.metrics["final_equity"] < free.metrics["final_equity"]


def test_risk_per_trade_respected_at_entry():
    cfg = BacktestConfig(risk_per_trade=0.01, max_position_pct=10.0)
    r = run_backtest(ETH, "ema_trend", config=cfg)
    assert r.trades
    eq = cfg.initial_capital
    for t in r.trades:
        stop_risk = (t["pnl"] if t["exit_reason"] == "stop_loss" else None)
        if stop_risk is not None:   # a stop-out (with slippage/fees/gaps) should lose roughly 1% of equity at entry
            assert -t["pnl_pct"] < 3.0
        eq += t["pnl"]


def test_oracle_control_is_profitable_and_random_control_loses():
    """Sanity controls: a look-ahead oracle must make money; random entries must lose to costs."""
    orig = S.FUNCS["ema_trend"]

    def oracle(o, h, l, c, v, p):
        s = orig(o, h, l, c, v, p)
        fut = np.roll(c, -6) - np.roll(o, -1)
        e = np.zeros(len(c), int)
        e[::12] = np.sign(fut[::12]).astype(int)
        e[-7:] = 0
        s.entry, s.exit_long[:], s.exit_short[:] = e, False, False
        return s

    rng = np.random.default_rng(3)

    def rnd(o, h, l, c, v, p):
        s = orig(o, h, l, c, v, p)
        e = np.zeros(len(c), int)
        idx = rng.choice(len(c), 150, replace=False)
        e[idx] = rng.choice([-1, 1], 150)
        s.entry = e
        return s
    try:
        S.FUNCS["ema_trend"] = oracle
        assert run_backtest(BTC, "ema_trend", config=BacktestConfig(allow_short=True)).metrics["total_return_pct"] > 20
        S.FUNCS["ema_trend"] = rnd
        assert run_backtest(BTC, "ema_trend", config=BacktestConfig(allow_short=True)).metrics["profit_factor"] < 1.0
    finally:
        S.FUNCS["ema_trend"] = orig


def test_stop_is_assumed_before_target_in_the_same_bar():
    # handcrafted 3-bar sequence appended to real history: entry at open, then a bar that spans both levels
    rows = BTC[:400].copy()
    orig = S.FUNCS["ema_trend"]

    def at_end(o, h, l, c, v, p):
        s = orig(o, h, l, c, v, p)
        s.entry[:] = 0
        s.entry[-3] = 1
        s.stop_dist[:] = 10.0
        s.tp_dist[:] = 10.0
        s.exit_long[:] = False
        return s
    rows[-2, 1] = 1000.0          # entry bar open
    rows[-2, 2], rows[-2, 3], rows[-2, 4] = 1030.0, 970.0, 1000.0   # touches both 990 stop and 1010 target
    try:
        S.FUNCS["ema_trend"] = at_end
        r = run_backtest(rows, "ema_trend", config=BacktestConfig(fee_bps=0, slippage_bps=0, warmup=210))
    finally:
        S.FUNCS["ema_trend"] = orig
    assert r.trades[0]["exit_reason"] == "stop_loss"
    assert r.trades[0]["exit"] == pytest.approx(990.0)


def test_walk_forward_returns_both_segments():
    wf = walk_forward(BTC, "macd_momentum")
    assert "trades" in wf["in_sample"] and "trades" in wf["out_of_sample"]


def test_metrics_known_values():
    eq = [100, 110, 99, 120, 108]
    mdd, length = M.max_drawdown(eq)
    assert mdd == pytest.approx(0.1)          # 110 -> 99
    ts = M.trade_stats([{"pnl": 10}, {"pnl": -5}, {"pnl": 20}, {"pnl": -5}])
    assert ts["win_rate"] == 0.5 and ts["profit_factor"] == pytest.approx(3.0) and ts["expectancy"] == pytest.approx(5.0)
    r = M.returns_from_equity([100, 101, 99.99])
    assert r[0] == pytest.approx(0.01) and r[1] == pytest.approx(-0.01)
    v, cv = M.var_cvar(np.linspace(-0.05, 0.05, 101))
    assert v == pytest.approx(0.045, abs=1e-3) and cv >= v
    mc = M.monte_carlo([10, -5, 20, -5, 7, 3], 1000)
    assert mc["final_return_pct"]["p5"] <= mc["final_return_pct"]["p50"] <= mc["final_return_pct"]["p95"]
    corr = M.correlation_matrix({"a": list(BTC[-200:, 4]), "b": list(BTC[-200:, 4] * 2)})
    assert corr["a"]["b"] == pytest.approx(1.0)
