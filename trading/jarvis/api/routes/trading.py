from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from jarvis.agents.orchestrator import decision_to_dict
from jarvis.api.deps import client_ip, get_app, trader, viewer
from jarvis.assistant.engine import create_backtest
from jarvis.core.control import ApprovalError
from jarvis.db.models import Backtest, Decision, Fill, Order
from jarvis.intel.news import news_to_dict
from jarvis.market.calendar import fx_sessions
from jarvis.market.instruments import TIMEFRAMES
from jarvis.security.auth import AuthContext
from jarvis.timeutil import utcnow
from jarvis.trading import strategies as S
from jarvis.trading.brokers.base import OrderRequest
from jarvis.trading.portfolio import trade_to_dict
from jarvis.trading.risk import TradeProposal

router = APIRouter(prefix="/api", tags=["trading"])


class OrderBody(BaseModel):
    symbol: str = Field(max_length=24)
    side: str = Field(pattern="^(buy|sell)$")
    qty: float = Field(gt=0)
    type: str = Field("market", pattern="^(market|limit|stop)$")
    limit_price: float | None = Field(None, gt=0)
    stop_price: float | None = Field(None, gt=0)
    stop_loss: float | None = Field(None, gt=0)
    take_profit: float | None = Field(None, gt=0)
    reduce_only: bool = False


class ProtectionBody(BaseModel):
    stop_loss: float | None = Field(None, gt=0)
    take_profit: float | None = Field(None, gt=0)


class DecideBody(BaseModel):
    note: str | None = Field(None, max_length=300)


class EvaluateBody(BaseModel):
    symbol: str | None = Field(None, max_length=24)


class BacktestBody(BaseModel):
    symbol: str = Field(max_length=24)
    strategy: str = Field(max_length=32)
    timeframe: str | None = None
    days: int = Field(90, ge=7, le=730)
    params: dict[str, float] = Field(default_factory=dict)
    initial_capital: float | None = Field(None, gt=0, le=1e9)


def _inst(app, symbol: str):
    inst = app.registry.maybe(symbol)
    if inst is None:
        raise HTTPException(404, f"unknown instrument '{symbol}'")
    return inst


# ----------------------------------------------------------------------------- market
@router.get("/market/instruments")
async def instruments(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    wl = app.settings.trading.watchlist
    return {"instruments": [{**i.to_dict(), "watchlist": i.symbol in wl} for i in app.registry.all()],
            "watchlist": wl, "timeframes": list(TIMEFRAMES)}


@router.get("/market/quotes")
async def quotes(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    return app.market.snapshot()


@router.get("/market/candles")
async def candles(request: Request, symbol: str, tf: str = "1h", limit: int = 300, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    _inst(app, symbol)
    if tf not in TIMEFRAMES:
        raise HTTPException(422, f"timeframe must be one of {list(TIMEFRAMES)}")
    try:
        bars = await app.market.candles(symbol, tf, min(max(limit, 10), 1000))
    except Exception as e:
        raise HTTPException(503, f"market data unavailable: {e}")
    series = app.market.series.get((symbol, tf))
    return {"symbol": symbol, "timeframe": tf, "candles": [b.to_list() for b in bars],
            "source": series.source if series else None}


@router.get("/market/overview")
async def overview(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    sup = app.supervisor
    return {"scan": sup.get("research").memory.get("scan") or {},
            "technical": sup.get("technical").memory.get("latest") or {},
            "fundamental": sup.get("fundamental").memory.get("latest") or {},
            "mood": sup.get("sentiment").memory.get("market_mood") or {},
            "correlations": sup.get("research").memory.get("correlations") or {}}


@router.get("/market/analysis/{symbol}")
async def analysis(symbol: str, request: Request, user: AuthContext = Depends(viewer)):
    app = get_app(request)
    inst = _inst(app, symbol)
    out = {}
    for agent in ("technical", "fundamental", "news", "sentiment"):
        try:
            out[agent] = await app.bus.request(agent, "analyze", {"symbol": inst.symbol}, sender=f"user:{user.username}",
                                               timeout=30)
        except Exception as e:
            out[agent] = {"error": str(e)}
    q = app.market.quote(inst.symbol)
    return {"instrument": inst.to_dict(), "quote": q.to_dict() if q else None, **out}


@router.get("/market/clock")
async def clock(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    now = utcnow()
    return {"server_time": now.isoformat(), "timezone": app.config.timezone,
            "sessions": {c: app.market_calendar.status(c, now).to_dict() for c in ("crypto", "fx", "metal", "nyse")},
            "fx_sessions": fx_sessions(now),
            "next_events": [e.to_dict() for e in app.econ.upcoming(hours=72, min_impact="Medium")[:10]]}


# ----------------------------------------------------------------------------- portfolio
@router.get("/portfolio")
async def portfolio(request: Request, _: AuthContext = Depends(viewer)):
    return await get_app(request).portfolio.summary()


@router.get("/portfolio/equity")
async def equity(request: Request, days: int = 30, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    since = utcnow() - timedelta(days=max(1, min(days, 3650)))
    return {"points": await app.portfolio.equity_curve(since=since)}


@router.post("/portfolio/positions/{symbol}/close")
async def close_position(symbol: str, request: Request, user: AuthContext = Depends(trader)):
    app = get_app(request)
    _inst(app, symbol)
    res = await app.bus.request("execution", "close", {"symbol": symbol, "reason": "close"},
                                sender=f"user:{user.username}", timeout=60)
    await app.audit.record("user", user.username, "position.close", target=symbol, details=res, ip=client_ip(request))
    if not res.get("ok"):
        raise HTTPException(409, res.get("message") or "close failed")
    return res


@router.patch("/portfolio/positions/{symbol}/protection")
async def protection(symbol: str, body: ProtectionBody, request: Request, user: AuthContext = Depends(trader)):
    """Move the stop-loss and/or take-profit of an open position. Omitted fields stay as they are; the stop-loss can be
    moved but never removed; ``"take_profit": null`` removes the target."""
    app = get_app(request)
    _inst(app, symbol)
    pos = next((p for p in await app.router.positions() if p.symbol == symbol), None)
    if pos is None:
        raise HTTPException(404, "no open position")
    sent = body.model_fields_set
    if not sent:
        raise HTTPException(422, "send stop_loss and/or take_profit")
    if "stop_loss" in sent and body.stop_loss is None:
        raise HTTPException(422, "every position keeps a stop-loss: it can be moved but not removed")
    px = app.market.price(symbol) or pos.avg_price
    long_ = pos.qty > 0
    sl = body.stop_loss if "stop_loss" in sent else pos.stop_loss
    tp = body.take_profit if "take_profit" in sent else pos.take_profit
    if "stop_loss" in sent and ((long_ and sl >= px) or (not long_ and sl <= px)):
        raise HTTPException(422, f"stop-loss must be {'below' if long_ else 'above'} the current price {px}")
    if "take_profit" in sent and tp is not None and ((long_ and tp <= px) or (not long_ and tp >= px)):
        raise HTTPException(422, f"take-profit must be {'above' if long_ else 'below'} the current price {px}")
    if not await app.router.update_protection(symbol, sl, tp):
        raise HTTPException(409, f"{pos.broker} does not support changing the stops of an open position")
    await app.audit.record("user", user.username, "position.protection", target=symbol,
                           details={"stop_loss": [pos.stop_loss, sl], "take_profit": [pos.take_profit, tp]},
                           ip=client_ip(request))
    return {"ok": True, "stop_loss": sl, "take_profit": tp}


# ----------------------------------------------------------------------------- orders & trades
def _order(o: Order) -> dict:
    return {"id": o.id, "broker": o.broker, "symbol": o.symbol, "side": o.side, "type": o.type, "quantity": o.quantity,
            "limit_price": o.limit_price, "stop_price": o.stop_price, "stop_loss": o.stop_loss,
            "take_profit": o.take_profit, "status": o.status, "filled_qty": o.filled_qty,
            "avg_fill_price": o.avg_fill_price, "fees": o.fees, "reason": o.reason, "source": o.source,
            "strategy": o.strategy, "decision_id": o.decision_id, "reduce_only": o.reduce_only,
            "created_at": o.created_at.isoformat(), "updated_at": o.updated_at.isoformat()}


@router.get("/orders")
async def orders(request: Request, status: str | None = None, symbol: str | None = None, limit: int = 200,
                 _: AuthContext = Depends(viewer)):
    q = select(Order).order_by(Order.id.desc()).limit(min(limit, 1000))
    if status:
        q = q.where(Order.status == status)
    if symbol:
        q = q.where(Order.symbol == symbol)
    async with get_app(request).sm() as s:
        rows = (await s.execute(q)).scalars().all()
    return {"orders": [_order(o) for o in rows]}


@router.get("/fills")
async def fills(request: Request, limit: int = 200, _: AuthContext = Depends(viewer)):
    async with get_app(request).sm() as s:
        rows = (await s.execute(select(Fill).order_by(Fill.id.desc()).limit(min(limit, 1000)))).scalars().all()
    return {"fills": [{"id": f.id, "order_id": f.order_id, "ts": f.ts.isoformat(), "broker": f.broker,
                       "symbol": f.symbol, "side": f.side, "quantity": f.quantity, "price": f.price, "fee": f.fee,
                       "realized_pnl": f.realized_pnl, "reason": f.reason} for f in rows]}


@router.post("/orders")
async def place_order(body: OrderBody, request: Request, user: AuthContext = Depends(trader)):
    """Manual paper/sandbox order. Entries must carry a stop-loss and pass the same risk engine as agent orders."""
    app = get_app(request)
    inst = _inst(app, body.symbol)
    if app.settings.emergency.engaged and not body.reduce_only:
        raise HTTPException(409, "emergency stop engaged — only reduce-only orders are accepted")
    held = next((p for p in await app.router.positions() if p.symbol == inst.symbol), None)
    reducing = body.reduce_only or (held is not None and (held.qty > 0) != (body.side == "buy"))
    verdict = None
    if not reducing:
        ref = body.limit_price if body.type == "limit" else body.stop_price if body.type == "stop" else app.market.price(inst.symbol)
        if ref is None:
            raise HTTPException(503, "no live price")
        prop = TradeProposal(symbol=inst.symbol, direction=1 if body.side == "buy" else -1, entry=ref,
                             stop_loss=body.stop_loss, take_profit=body.take_profit, qty=body.qty, strategy="manual")
        risk_agent = app.supervisor.get("risk")
        ctx = await risk_agent.context(inst.symbol)
        v = risk_agent.engine.evaluate_entry(prop, ctx, app.settings.risk, app.settings.trading)
        verdict = v.to_dict()
        relaxed = {"reward_risk", "trading_enabled"} if body.take_profit is None else {"trading_enabled"}
        blocking = [c for c in v.failures if c.name not in relaxed]
        if blocking:
            await app.audit.record("user", user.username, "order.rejected_by_risk", target=inst.symbol,
                                   details={"order": body.model_dump(), "verdict": verdict}, ip=client_ip(request))
            raise HTTPException(422, "risk check failed: " + "; ".join(f"{c.name}: {c.detail}" for c in blocking))
    res = await app.bus.request("execution", "execute", {**body.model_dump(), "source": "manual",
                                                         "strategy": "manual"},
                                sender=f"user:{user.username}", timeout=60)
    await app.audit.record("user", user.username, "order.manual", target=inst.symbol,
                           details={"order": body.model_dump(), "result": res}, ip=client_ip(request))
    if not res.get("ok"):
        raise HTTPException(409, res.get("message") or "order rejected")
    return {**res, "risk": verdict}


@router.delete("/orders/{order_id}")
async def cancel_order(order_id: int, request: Request, user: AuthContext = Depends(trader)):
    app = get_app(request)
    ok = await app.paper.cancel_order(order_id)
    await app.audit.record("user", user.username, "order.cancel", target=str(order_id), details={"ok": ok},
                           ip=client_ip(request))
    if not ok:
        raise HTTPException(404, "no resting order with that id")
    return {"ok": True}


@router.get("/trades")
async def trades(request: Request, symbol: str | None = None, limit: int = 500, _: AuthContext = Depends(viewer)):
    rows = await get_app(request).portfolio.trades(symbol=symbol, limit=min(limit, 5000))
    return {"trades": [trade_to_dict(t) for t in rows]}


# ----------------------------------------------------------------------------- decisions & approvals
@router.get("/decisions")
async def decisions(request: Request, status: str | None = None, symbol: str | None = None, limit: int = 100,
                    include_holds: bool = False, before: int | None = None, _: AuthContext = Depends(viewer)):
    q = select(Decision).order_by(Decision.id.desc()).limit(min(limit, 500))
    if status:
        q = q.where(Decision.status == status)
    elif not include_holds:
        q = q.where(Decision.status != "hold")
    if symbol:
        q = q.where(Decision.symbol == symbol)
    if before:
        q = q.where(Decision.id < before)
    async with get_app(request).sm() as s:
        rows = (await s.execute(q)).scalars().all()
    return {"decisions": [{k: v for k, v in decision_to_dict(d).items() if k not in ("reports",)} for d in rows]}


@router.get("/decisions/{decision_id}")
async def decision(decision_id: int, request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    async with app.sm() as s:
        d = await s.get(Decision, decision_id)
        if d is None:
            raise HTTPException(404, "no such decision")
        order = await s.get(Order, d.order_id) if d.order_id else None
    from jarvis.db.models import AgentLog, AgentMessage
    async with app.sm() as s:
        logs = (await s.execute(select(AgentLog).where(AgentLog.correlation_id == d.cycle_id)
                                .order_by(AgentLog.id))).scalars().all()
        msgs = (await s.execute(select(AgentMessage).where(AgentMessage.correlation_id == d.cycle_id)
                                .order_by(AgentMessage.id))).scalars().all()
    return {**decision_to_dict(d), "order": _order(order) if order else None,
            "trail": [{"ts": lg.ts.isoformat(), "agent": lg.agent, "level": lg.level, "message": lg.message} for lg in logs],
            "messages": [{"ts": m.ts.isoformat(), "sender": m.sender, "recipient": m.recipient, "topic": m.topic,
                          "kind": m.kind} for m in msgs]}


@router.post("/decisions/evaluate")
async def evaluate(body: EvaluateBody, request: Request, user: AuthContext = Depends(trader)):
    app = get_app(request)
    if body.symbol:
        _inst(app, body.symbol)
    res = await app.bus.request("orchestrator", "evaluate_now", {"symbol": body.symbol}, sender=f"user:{user.username}",
                                timeout=240)
    await app.audit.record("user", user.username, "decision.evaluate_now", target=body.symbol, ip=client_ip(request))
    return res


@router.get("/approvals")
async def approvals(request: Request, status: str | None = None, _: AuthContext = Depends(viewer)):
    return {"approvals": await get_app(request).approvals.list(status)}


@router.post("/approvals/{approval_id}/{verdict}")
async def decide(approval_id: int, verdict: str, body: DecideBody, request: Request, user: AuthContext = Depends(trader)):
    if verdict not in ("approve", "reject"):
        raise HTTPException(404, "use /approve or /reject")
    app = get_app(request)
    try:
        return await app.approvals.decide(approval_id, verdict == "approve", user.username, "web", body.note,
                                          ip=client_ip(request))
    except ApprovalError as e:
        raise HTTPException(409, str(e))


# ----------------------------------------------------------------------------- analytics & strategies
@router.get("/analytics/performance")
async def performance(request: Request, days: int | None = None, _: AuthContext = Depends(viewer)):
    return await get_app(request).portfolio.performance(days)


@router.get("/analytics/stats")
async def stats(request: Request, user: AuthContext = Depends(viewer)):
    app = get_app(request)
    return app.supervisor.get("math").memory.get("portfolio_stats") or await app.bus.request(
        "math", "stats", {}, sender=f"user:{user.username}", timeout=60)


@router.get("/strategies")
async def strategies(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    strat = app.supervisor.get("strategy")
    ts = app.settings.trading
    return {"strategies": [{**S.describe(n), "enabled": ts.strategies.get(n).enabled if n in ts.strategies else False}
                           for n in S.FUNCS],
            "weights": strat.memory.get("weights") or {},
            "evaluation": app.supervisor.get("backtest").memory.get("evaluation") or {},
            "evidence_gate": {"profit_factor": ts.evidence_gate_pf, "min_trades": ts.evidence_min_trades,
                              "days": ts.evaluation_days, "timeframe": ts.timeframe}}


# ----------------------------------------------------------------------------- backtests
def _bt(b: Backtest, full: bool = False) -> dict:
    d = {"id": b.id, "created_at": b.created_at.isoformat(), "finished_at": b.finished_at.isoformat() if b.finished_at else None,
         "status": b.status, "requested_by": b.requested_by, "symbol": b.symbol, "timeframe": b.timeframe,
         "strategy": b.strategy, "params": b.params, "start_ts": b.start_ts, "end_ts": b.end_ts, "error": b.error,
         "metrics": {k: v for k, v in (b.metrics or {}).items() if k != "walk_forward"} if not full else b.metrics}
    if full:
        d.update(equity_curve=b.equity_curve, trades=b.trades)
    return d


@router.get("/backtests")
async def backtests(request: Request, limit: int = 50, _: AuthContext = Depends(viewer)):
    async with get_app(request).sm() as s:
        rows = (await s.execute(select(Backtest).order_by(Backtest.id.desc()).limit(min(limit, 200)))).scalars().all()
    return {"backtests": [_bt(b) for b in rows]}


@router.post("/backtests")
async def new_backtest(body: BacktestBody, request: Request, user: AuthContext = Depends(trader)):
    app = get_app(request)
    _inst(app, body.symbol)
    if body.timeframe and body.timeframe not in TIMEFRAMES:
        raise HTTPException(422, "bad timeframe")
    try:
        bid = await create_backtest(app, user.username, body.symbol, body.strategy, body.timeframe, body.days,
                                    body.params, body.initial_capital)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"id": bid}


@router.get("/backtests/{bid}")
async def backtest(bid: int, request: Request, _: AuthContext = Depends(viewer)):
    async with get_app(request).sm() as s:
        b = await s.get(Backtest, bid)
    if b is None:
        raise HTTPException(404, "no such backtest")
    return _bt(b, full=True)


# ----------------------------------------------------------------------------- news & calendar
@router.get("/news")
async def news(request: Request, symbol: str | None = None, hours: float = 48, limit: int = 100,
               _: AuthContext = Depends(viewer)):
    app = get_app(request)
    items = await app.news.recent(symbol, hours=min(hours, 24 * 30), limit=min(limit, 500))
    return {"items": [news_to_dict(n) for n in items], "feeds": app.news.feed_status}


@router.get("/calendar")
async def calendar(request: Request, hours: float = 168, min_impact: str = "Low", _: AuthContext = Depends(viewer)):
    app = get_app(request)
    now = utcnow()
    evs = [e for e in app.econ.events if e.time >= now - timedelta(hours=24)]
    from jarvis.intel.econ_calendar import IMPACT_RANK
    evs = [e for e in evs if IMPACT_RANK.get(e.impact, 0) >= IMPACT_RANK.get(min_impact, 1)
           and e.time <= now + timedelta(hours=hours)]
    return {"events": [e.to_dict() for e in evs], "status": app.econ.status(),
            "note": "Source: Forex Factory weekly export — covers the current week (Sunday–Saturday)."}
