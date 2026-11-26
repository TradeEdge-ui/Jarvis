from datetime import timedelta

import pytest

from jarvis.core.settings_store import RiskSettings, TradingSettings
from jarvis.market.instruments import InstrumentRegistry
from jarvis.timeutil import utcnow
from jarvis.trading.risk import PositionView, RiskContext, RiskEngine, TradeProposal
from jarvis.trading.sizing import kelly_fraction, size_position

REG = InstrumentRegistry()
BTC = REG.get("BTC-USD")


def ctx(**kw):
    base = dict(now=utcnow(), instrument=BTC, equity=100_000, buying_power=100_000, positions=[], quote_age=1.0,
                market_open=True, market_reason="24/7", blackout_event=None, trades_today=0, day_pnl_pct=0.0,
                drawdown_pct=0.0, halted_today=False, emergency=False, last_loss_at=None, correlations={}, atr_pct=1.0)
    base.update(kw)
    return RiskContext(**base)


def prop(**kw):
    base = dict(symbol="BTC-USD", direction=1, entry=60_000, stop_loss=59_000, take_profit=61_500, qty=0.3,
                strategy="ema_trend", confidence=0.7, atr=500)
    base.update(kw)
    return TradeProposal(**base)


def failed(v):
    return {c.name for c in v.checks if not c.passed}


E, R, T = RiskEngine(), RiskSettings(), TradingSettings()


def test_clean_proposal_is_approved():
    v = E.evaluate_entry(prop(), ctx(), R, T)
    assert v.approved, v.summary


@pytest.mark.parametrize("change,check", [
    ({"emergency": True}, "emergency_stop"),
    ({"halted_today": True}, "daily_halt"),
    ({"market_open": False, "market_reason": "closed: weekend"}, "market_open"),
    ({"quote_age": 120.0}, "data_fresh"),
    ({"quote_age": None}, "data_fresh"),
    ({"blackout_event": {"currency": "USD", "title": "CPI m/m", "time": "x"}}, "news_blackout"),
    ({"trades_today": 20}, "max_trades_per_day"),
    ({"atr_pct": 12.0}, "volatility"),
    ({"last_loss_at": utcnow() - timedelta(minutes=5)}, "loss_cooldown"),
    ({"positions": [PositionView("BTC-USD", 0.1, 60_000, 60_000, "crypto")]}, "no_existing_position"),
    ({"positions": [PositionView(f"X{i}", 1, 10, 10, "crypto") for i in range(5)]}, "max_open_positions"),
    ({"day_pnl_pct": -2.8}, "daily_loss_room"),      # 0.2 % room left < 0.3 % stop-out risk
])
def test_context_rejections(change, check):
    v = E.evaluate_entry(prop(), ctx(**change), R, T)
    assert not v.approved and check in failed(v)


@pytest.mark.parametrize("change,check", [
    ({"stop_loss": None}, "stop_loss"),
    ({"stop_loss": 61_000}, "stop_loss"),                 # wrong side for a long
    ({"take_profit": 59_500}, "take_profit_side"),
    ({"take_profit": 60_500}, "reward_risk"),             # 0.5 R:R
    ({"stop_loss": 59_900, "take_profit": 60_200}, "stop_distance"),   # 0.2 ATR
    ({"qty": 1.0, "stop_loss": 58_000, "take_profit": 63_000}, "risk_per_trade"),   # 2 % risk
    ({"qty": 0.3, "entry": 60_000, "stop_loss": 59_000, "take_profit": 61_500}, None),
    ({"direction": -1, "stop_loss": 61_000, "take_profit": 58_500}, "short_allowed"),
])
def test_proposal_rejections(change, check):
    v = E.evaluate_entry(prop(**change), ctx(), R, T)
    if check is None:
        assert v.approved, v.summary
    else:
        assert check in failed(v)


def test_position_and_exposure_caps():
    v = E.evaluate_entry(prop(qty=0.5, stop_loss=59_800, take_profit=60_400, atr=300), ctx(), R, T)   # $30k = 30 % > 20 %
    assert "position_size" in failed(v)
    many = [PositionView(f"S{i}", 1, 22_000, 22_000, "crypto") for i in range(4)]   # 88 % gross + 18 % new
    v = E.evaluate_entry(prop(qty=0.3), ctx(positions=many), R, T)
    assert "gross_exposure" in failed(v)


def test_correlation_limit():
    held = [PositionView("ETH-USD", 1, 1700, 1700, "crypto"), PositionView("SOL-USD", 10, 70, 70, "crypto")]
    v = E.evaluate_entry(prop(qty=0.1), ctx(positions=held, correlations={"ETH-USD": 0.93, "SOL-USD": 0.9}), R, T)
    assert "correlation" in failed(v)


def test_protections():
    b = E.protections(96_900, 100_000, 100_000, R)
    assert {x.kind for x in b} == {"daily_loss"}
    b = E.protections(89_000, 100_000, 95_000, R)
    kinds = {x.kind: x for x in b}
    assert kinds["max_drawdown"].action == "emergency_flatten"
    assert E.protections(99_000, 100_000, 99_500, R) == []


def test_fixed_fractional_sizing_and_rounding():
    a = size_position(BTC, 60_000, 54_000, 100_000, 100_000, R, confidence=1.0)   # wide stop: no cap binds
    assert a.risk_amount == pytest.approx(1_000, rel=1e-6) and not a.capped_by     # exactly 1 % of equity
    assert a.qty == pytest.approx(1_000 / 6_000, abs=1e-8)
    assert a.qty == BTC.round_qty(a.qty)
    a = size_position(BTC, 60_000, 54_000, 100_000, 100_000, R, confidence=0.0)
    assert a.risk_amount == pytest.approx(500.0, rel=1e-6)                         # confidence 0 → half risk
    a = size_position(BTC, 60_000, 59_000, 100_000, 100_000, R, confidence=1.0)    # 1 % risk would be 60 % notional
    assert a.notional == pytest.approx(20_000, rel=1e-6) and a.capped_by           # capped at max position 20 %


def test_sizing_caps():
    a = size_position(BTC, 60_000, 59_990, 100_000, 100_000, R, confidence=1.0)   # tiny stop → huge size
    assert a.notional <= 20_000 + 1e-6 and a.capped_by
    a = size_position(BTC, 60_000, 59_000, 100_000, 3_000, R, confidence=1.0)    # little buying power
    assert a.notional == 0 or a.notional <= 3_000
    a = size_position(BTC, 60_000, 59_000, 100_000, 100_000, R, gross_exposure=99_500)
    assert a.qty == 0 or a.notional <= 500.0 + 1e-6


def test_volatility_and_kelly_only_scale_down():
    rv = RiskSettings(sizing_method="volatility")
    calm = size_position(BTC, 60_000, 59_000, 100_000, 100_000, rv, atr_pct=1.0)
    wild = size_position(BTC, 60_000, 59_000, 100_000, 100_000, rv, atr_pct=8.0)
    assert wild.risk_amount < calm.risk_amount <= 1_000 + 1e-6
    rk = RiskSettings(sizing_method="kelly")
    k = size_position(BTC, 60_000, 59_000, 100_000, 100_000, rk,
                      strategy_stats={"trades": 50, "win_rate": 0.6, "payoff_ratio": 2.0})
    assert k.risk_amount <= 1_000 + 1e-6
    assert kelly_fraction(0.6, 2.0) == pytest.approx(0.4)
    assert kelly_fraction(0.3, 1.0) < 0
