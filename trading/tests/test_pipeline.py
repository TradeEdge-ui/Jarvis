"""End-to-end agent pipeline on REAL recorded BTC history.

The replay is stopped at a bar where a strategy genuinely fired on the live code path, so the 15 agents see exactly
what they would have seen at that moment: analysts → strategy → capital → risk → math → route → execution → P&L.
"""
import asyncio

import numpy as np
import pytest
from sqlalchemy import func, select

from jarvis.db.models import Approval, AuditEntry, Decision, Notification, Trade
from jarvis.trading import strategies as S
from tests.conftest import inject_price, load_candles, start_runtime

DATA = load_candles("btc_usd_1h.json")


def find_signal_bar(name: str = "ema_trend") -> int:
    """Latest bar index whose 600-bar window ends in a fresh long entry for `name`."""
    for k in range(len(DATA) - 1, 900, -1):
        window = np.array(DATA[k - 599:k + 1], dtype=float)
        s = S.compute(name, window)
        if s.entry[-1] == 1 and np.isfinite(s.stop_dist[-1]):
            return k
    raise AssertionError("no signal found in fixture")


K = find_signal_bar()


async def prepared(app, mode: str, **trading):
    app.market.providers["coinbase"].cursor["BTC-USD"] = K + 1
    await app.settings.update("trading", {"mode": mode, "evidence_gate_pf": 0.0, "min_score": 0.05,
                                          "timeframe": "1h", "trend_timeframe": "6h", **trading}, "test")
    await app.settings.update("risk", {"news_blackout_minutes": 0}, "test")
    await start_runtime(app)
    await inject_price(app, "BTC-USD", DATA[K][4])
    return app.supervisor.get("orchestrator")


async def test_autonomous_entry_then_stop_loss_exit(app):
    orch = await prepared(app, "autonomous")
    d = await orch.evaluate("BTC-USD")
    assert d["action"] == "buy", d["rationale"]
    assert d["status"] == "executed", d["rationale"]
    assert d["risk"]["approved"] and d["verification"]["ok"]
    assert {"technical", "fundamental", "news", "sentiment"} <= set(d["reports"])
    pos = (await app.router.positions())[0]
    assert pos.symbol == "BTC-USD" and pos.qty > 0 and pos.stop_loss < DATA[K][4] < pos.take_profit
    assert pos.decision_id == d["id"]
    summary = await app.portfolio.summary()
    risk_pct = pos.qty * (pos.avg_price - pos.stop_loss) / summary["equity"] * 100
    assert risk_pct <= app.settings.risk.risk_per_trade_pct + 0.05          # sized within the risk limit (+ slippage)

    await inject_price(app, "BTC-USD", pos.stop_loss * 0.999)                # price trades through the stop
    for _ in range(50):
        if not await app.router.positions():
            break
        await asyncio.sleep(0.05)
    assert not await app.router.positions()
    await asyncio.sleep(0.3)
    async with app.sm() as s:
        t = (await s.execute(select(Trade))).scalar()
        dec = await s.get(Decision, d["id"])
        n_notes = (await s.execute(select(func.count(Notification.id)).where(Notification.category == "trade"))).scalar()
        actions = set((await s.execute(select(AuditEntry.action))).scalars())
    assert t.exit_reason == "stop_loss" and t.pnl < 0 and t.decision_id == d["id"]
    assert t.r_multiple == pytest.approx(-1.0, abs=0.25)                     # a stop-out costs ~1R
    assert dec.status == "closed"
    assert n_notes >= 2                                                      # entry + exit notifications
    assert {"decision.executed", "order.place", "fill.entry", "fill.stop_loss"} <= actions
    assert (await app.audit.verify())["ok"]


async def test_supervised_mode_requires_and_honours_approval(app):
    orch = await prepared(app, "supervised")
    d = await orch.evaluate("BTC-USD")
    assert d["status"] == "awaiting_approval" and d["approval_id"]
    assert not await app.router.positions()
    pending = await app.approvals.list("pending")
    assert pending and pending[0]["decision"]["symbol"] == "BTC-USD"
    out = await app.approvals.decide(pending[0]["id"], True, "owner", channel="test")
    assert out["result"]["ok"], out
    assert out["approval"]["status"] == "executed"
    assert (await app.router.positions())[0].decision_id == d["id"]
    with pytest.raises(Exception):
        await app.approvals.decide(pending[0]["id"], True, "owner")         # single use


async def test_rejecting_an_approval(app):
    orch = await prepared(app, "supervised")
    d = await orch.evaluate("BTC-USD")
    out = await app.approvals.decide(d["approval_id"], False, "owner")
    assert out["approval"]["status"] == "rejected"
    async with app.sm() as s:
        assert (await s.get(Decision, d["id"])).status == "rejected_by_user"
    assert not await app.router.positions()


async def test_evidence_gate_holds_unproven_strategies(app):
    orch = await prepared(app, "autonomous", evidence_gate_pf=1.0)
    d = await orch.evaluate("BTC-USD")
    assert d["action"] == "hold" and "evidence gate" in d["rationale"]
    assert not await app.router.positions()


async def test_emergency_stop_blocks_entries_and_persists(app):
    orch = await prepared(app, "autonomous")
    r = await app.emergency.engage("owner", "test halt", flatten=False)
    assert r["engaged"]
    d = await orch.evaluate("BTC-USD")
    assert d["status"] == "rejected_risk"
    assert any(c["name"] == "emergency_stop" and not c["passed"] for c in d["risk"]["checks"])
    from jarvis.core.settings_store import SettingsStore
    fresh = SettingsStore(app.sm)
    await fresh.load()
    assert fresh.emergency.engaged                                           # survives a restart
    await app.emergency.release("owner")
    assert not app.settings.emergency.engaged


async def test_flatten_closes_everything(app):
    orch = await prepared(app, "autonomous")
    d = await orch.evaluate("BTC-USD")
    assert d["status"] == "executed"
    await app.emergency.engage("owner", "flatten test", flatten=True)
    assert not await app.router.positions()
    async with app.sm() as s:
        assert (await s.execute(select(Trade.exit_reason))).scalar() == "flatten"


async def test_hybrid_routes_by_confidence_and_risk(app):
    orch = await prepared(app, "hybrid", hybrid_auto_confidence=1.0)          # impossible to auto-execute
    d = await orch.evaluate("BTC-USD")
    assert d["status"] == "awaiting_approval"
    async with app.sm() as s:
        assert (await s.execute(select(func.count(Approval.id)))).scalar() == 1
