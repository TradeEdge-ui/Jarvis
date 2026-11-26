"""Real-time stream: one authenticated WebSocket per device, snapshot on connect, then live events."""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select

from jarvis.api.deps import SESSION_COOKIE, origin_ok
from jarvis.db.models import AgentLog, Approval, Notification
from jarvis.market.instruments import TIMEFRAMES

router = APIRouter()


async def snapshot(app) -> dict:
    sup = app.supervisor
    async with app.sm() as s:
        pending = (await s.execute(select(func.count(Approval.id)).where(Approval.status == "pending"))).scalar()
        unread = (await s.execute(select(func.count(Notification.id)).where(Notification.read_at.is_(None)))).scalar()
        recent = (await s.execute(select(AgentLog).where(AgentLog.level != "debug").order_by(AgentLog.id.desc())
                                  .limit(80))).scalars().all()
    summary = app.portfolio.last_summary or await app.portfolio.summary()
    return {
        "account": {k: v for k, v in summary.items() if k != "positions"},
        "positions": summary.get("positions", []),
        "agents": [{**a.profile(), **a.status_dict()} for a in sup.agents.values()],
        "quotes": {k: v.to_dict() for k, v in app.market.quotes.items()},
        "health": app.last_health, "emergency": app.settings.emergency.model_dump(),
        "trading": {k: v for k, v in app.settings.trading.model_dump().items() if k in
                    ("mode", "trading_enabled", "watchlist", "timeframe", "trend_timeframe", "execution_venue")},
        "clock": app.hub.latest("clock")[0] if app.hub.latest("clock") else None,
        "research": sup.get("research").memory.get("scan"),
        "technical": sup.get("technical").memory.get("latest"),
        "mood": sup.get("sentiment").memory.get("market_mood"),
        "briefing": sup.get("orchestrator").memory.get("briefing"),
        "pending_approvals": pending, "unread_notifications": unread,
        "logs": [{"agent": lg.agent, "level": lg.level, "message": lg.message[:600], "ts": lg.ts.timestamp(),
                  "correlation_id": lg.correlation_id} for lg in recent],
        "llm": bool(app.llm), "runtime_active": app.runtime_active, "server_time": time.time(),
    }


@router.websocket("/api/ws")
async def stream(ws: WebSocket):
    app = ws.app.state.jarvis
    if not origin_ok(ws):
        await ws.close(code=4403)
        return
    ctx = await app.auth.resolve(ws.cookies.get(SESSION_COOKIE))
    if ctx is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    client = app.hub.connect(ctx.username, ctx.role)

    async def sender():
        while True:
            msg = await client.queue.get()
            await ws.send_text(msg)

    async def receiver():
        while True:
            raw = await ws.receive_text()
            try:
                m = json.loads(raw)
            except ValueError:
                continue
            t = m.get("type")
            if t == "ping":
                await ws.send_text(json.dumps({"topic": "pong", "data": {"ts": time.time()}}))
            elif t == "subscribe_candles":
                sym, tf = str(m.get("symbol", "")).upper(), m.get("timeframe")
                if app.registry.maybe(sym) and tf in TIMEFRAMES and len(client.candle_subs) < 12:
                    client.candle_subs.add((sym, tf))
                    try:
                        await app.market.candles(sym, tf, 5)    # make sure the series is live
                    except Exception:
                        pass
            elif t == "unsubscribe_candles":
                client.candle_subs.discard((str(m.get("symbol", "")).upper(), m.get("timeframe")))
            # re-check the session periodically: a revoked session must stop receiving data
            if await app.auth.resolve(ws.cookies.get(SESSION_COOKIE)) is None:
                await ws.close(code=4401)
                return

    async def session_watch():
        while True:
            await asyncio.sleep(30)
            if await app.auth.resolve(ws.cookies.get(SESSION_COOKIE)) is None:
                await ws.close(code=4401)
                return

    try:
        await ws.send_text(json.dumps({"topic": "snapshot", "data": await snapshot(app)}, default=str))
        tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver()), asyncio.create_task(session_watch())]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)   # consume WebSocketDisconnect etc.
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        app.hub.disconnect(client)
