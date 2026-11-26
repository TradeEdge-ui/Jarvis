from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update

from jarvis import __version__
from jarvis.api.deps import admin, client_ip, get_app, trader, viewer
from jarvis.core.audit import entry_to_dict
from jarvis.core.notifications import notification_to_dict
from jarvis.db.models import AgentLog, AgentMessage, AuditEntry, Notification, PushSubscription
from jarvis.security.auth import AuthContext
from jarvis.timeutil import utcnow

router = APIRouter(prefix="/api", tags=["system"])


class EmergencyBody(BaseModel):
    reason: str = Field("manual emergency stop", max_length=300)
    flatten: bool = False


class ReleaseBody(BaseModel):
    password: str = Field(max_length=256)
    totp_code: str | None = Field(None, max_length=12)
    note: str | None = Field(None, max_length=300)


class PaperResetBody(BaseModel):
    password: str = Field(max_length=256)
    starting_balance: float = Field(100_000.0, gt=0, le=1e9)


class ReadBody(BaseModel):
    ids: list[int] | None = None
    all: bool = False


class PushSubscribeBody(BaseModel):
    endpoint: str = Field(max_length=2000)
    keys: dict[str, str]


class PushUnsubscribeBody(BaseModel):
    endpoint: str = Field(max_length=2000)


class VoiceBody(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    channel: str = Field("voice", pattern="^(voice|text)$")


class ConfirmBody(BaseModel):
    id: str | None = Field(None, max_length=16)
    accept: bool = True


# ----------------------------------------------------------------------------- health & status
@router.get("/health")
async def health(request: Request):
    app = get_app(request)
    h = app.last_health or {}
    return {"status": "ok", "version": __version__, "runtime": app.runtime_active, "system": h.get("status", "starting")}


@router.get("/system/status")
async def status(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    c = app.config
    return {
        "version": __version__, "env": c.env, "uptime_s": round(time.time() - (app.started_at or time.time())),
        "runtime_active": app.runtime_active, "lease": await app.lease.holder(), "health": app.last_health,
        "emergency": app.settings.emergency.model_dump(), "timezone": c.timezone, "base_currency": c.base_currency,
        "integrations": {
            "market_data": list(app.market.providers), "fallbacks": app.market.fallbacks,
            "oanda_practice": c.oanda_configured, "alpaca_paper": c.alpaca_configured,
            "llm": app.llm.status() if app.llm else {"available": False,
                                                    "reason": "ANTHROPIC_API_KEY not set" if not c.anthropic_api_key else "disabled"},
            "sec_edgar": bool(c.sec_user_agent), "push": {"vapid_public_key": bool(app.notifier.public_key),
                                                          **app.notifier.push_stats},
            "news_feeds": app.news.feed_status, "economic_calendar": app.econ.status(),
            "fear_greed": {"latest": app.fng.latest, "error": app.fng.last_error},
        },
        "config_warnings": c.production_problems(),
        "execution": {"venue": app.settings.trading.execution_venue,
                      "sandboxes": {k: {"connected": getattr(b, "connected", None), "error": getattr(b, "last_error", None)}
                                    for k, b in app.router.sandboxes.items()}},
    }


# ----------------------------------------------------------------------------- emergency stop
@router.post("/system/emergency-stop")
async def emergency_stop(body: EmergencyBody, request: Request, user: AuthContext = Depends(trader)):
    app = get_app(request)
    return await app.emergency.engage(user.username, body.reason, body.flatten, ip=client_ip(request))


@router.post("/system/emergency-release")
async def emergency_release(body: ReleaseBody, request: Request, user: AuthContext = Depends(admin)):
    app = get_app(request)
    if not await app.auth.verify_password_for(user.user_id, body.password):
        await app.audit.record("user", user.username, "emergency.release_denied", details={"reason": "bad password"},
                               ip=client_ip(request))
        raise HTTPException(403, "password is incorrect")
    if user.totp_enabled and not (body.totp_code and await app.auth.verify_totp_for(user.user_id, body.totp_code)):
        raise HTTPException(403, "two-factor code required")
    return await app.emergency.release(user.username, body.note, ip=client_ip(request))


@router.post("/system/paper-reset")
async def paper_reset(body: PaperResetBody, request: Request, user: AuthContext = Depends(admin)):
    app = get_app(request)
    if not await app.auth.verify_password_for(user.user_id, body.password):
        raise HTTPException(403, "password is incorrect")
    await app.paper.reset(body.starting_balance)
    s = await app.portfolio.summary()
    await app.portfolio.reset_peak(s["equity"])
    await app.audit.record("user", user.username, "paper.reset", details={"starting_balance": body.starting_balance},
                           ip=client_ip(request))
    return {"ok": True, "equity": s["equity"]}


# ----------------------------------------------------------------------------- settings
@router.get("/settings")
async def get_settings(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    return {k: app.settings.get(k).model_dump() for k in ("trading", "risk", "notifications", "emergency")}


@router.put("/settings/{key}")
async def put_settings(key: str, patch: dict, request: Request, user: AuthContext = Depends(admin)):
    app = get_app(request)
    if key not in ("trading", "risk", "notifications"):
        raise HTTPException(404, "unknown settings group")
    try:
        value, changed = await app.settings.update(key, patch, user.username)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if changed:
        await app.audit.record("user", user.username, "settings.update", target=key, details={"changed": changed},
                               ip=client_ip(request))
    return {"value": value.model_dump(), "changed": list(changed)}


# ----------------------------------------------------------------------------- agents
@router.get("/agents")
async def agents(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    return {"agents": [{**a.profile(), **a.status_dict()} for a in app.supervisor.agents.values()]}


def _agent(app, name: str):
    try:
        return app.supervisor.get(name)
    except KeyError:
        raise HTTPException(404, f"unknown agent '{name}'")


@router.get("/agents/messages/recent")
async def recent_messages(request: Request, limit: int = 100, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    async with app.sm() as s:
        rows = (await s.execute(select(AgentMessage).order_by(AgentMessage.id.desc()).limit(min(limit, 500)))).scalars().all()
    return {"messages": [_msg(m) for m in rows]}


def _msg(m: AgentMessage) -> dict:
    return {"id": m.id, "msg_id": m.msg_id, "ts": m.ts.isoformat(), "sender": m.sender, "recipient": m.recipient,
            "topic": m.topic, "kind": m.kind, "payload": m.payload, "correlation_id": m.correlation_id,
            "reply_to": m.reply_to}


@router.get("/agents/{name}")
async def agent_detail(name: str, request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    a = _agent(app, name)
    async with app.sm() as s:
        logs = (await s.execute(select(AgentLog).where(AgentLog.agent == name).order_by(AgentLog.id.desc()).limit(80))
                ).scalars().all()
    return {**a.profile(), **a.status_dict(), "memory": a.memory.items(),
            "logs": [_log(lg) for lg in logs]}


def _log(lg: AgentLog) -> dict:
    return {"id": lg.id, "ts": lg.ts.isoformat(), "agent": lg.agent, "level": lg.level, "message": lg.message,
            "data": lg.data, "correlation_id": lg.correlation_id}


@router.get("/agents/{name}/logs")
async def agent_logs(name: str, request: Request, limit: int = 100, before: int | None = None,
                     level: str | None = None, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    _agent(app, name)
    q = select(AgentLog).where(AgentLog.agent == name).order_by(AgentLog.id.desc()).limit(min(limit, 500))
    if before:
        q = q.where(AgentLog.id < before)
    if level:
        q = q.where(AgentLog.level == level)
    async with app.sm() as s:
        rows = (await s.execute(q)).scalars().all()
    return {"logs": [_log(r) for r in rows]}


@router.get("/agents/{name}/messages")
async def agent_messages(name: str, request: Request, limit: int = 100, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    _agent(app, name)
    async with app.sm() as s:
        rows = (await s.execute(select(AgentMessage).where(or_(AgentMessage.sender == name, AgentMessage.recipient == name))
                                .order_by(AgentMessage.id.desc()).limit(min(limit, 500)))).scalars().all()
    return {"messages": [_msg(m) for m in rows]}


@router.get("/logs")
async def all_logs(request: Request, limit: int = 100, level: str | None = None, correlation_id: str | None = None,
                   _: AuthContext = Depends(viewer)):
    app = get_app(request)
    q = select(AgentLog).order_by(AgentLog.id.desc()).limit(min(limit, 500))
    if level:
        q = q.where(AgentLog.level == level)
    if correlation_id:
        q = q.where(AgentLog.correlation_id == correlation_id)
    async with app.sm() as s:
        rows = (await s.execute(q)).scalars().all()
    return {"logs": [_log(r) for r in rows]}


@router.post("/agents/{name}/{action}")
async def agent_action(name: str, action: str, request: Request, user: AuthContext = Depends(admin)):
    app = get_app(request)
    _agent(app, name)
    if action == "pause":
        await app.supervisor.set_paused(name, True)
    elif action == "resume":
        await app.supervisor.set_paused(name, False)
    elif action == "run":
        try:
            app.supervisor.run_now(name)
        except ValueError as e:
            raise HTTPException(409, str(e))
    elif action == "restart":
        await app.supervisor.restart(name, reason=f"operator {user.username}")
    else:
        raise HTTPException(404, "unknown action")
    await app.audit.record("user", user.username, f"agent.{action}", target=name, ip=client_ip(request))
    return {"ok": True, "agent": app.supervisor.get(name).status_dict()}


# ----------------------------------------------------------------------------- audit
@router.get("/audit")
async def audit(request: Request, limit: int = 100, before: int | None = None, action: str | None = None,
                actor: str | None = None, _: AuthContext = Depends(admin)):
    app = get_app(request)
    q = select(AuditEntry).order_by(AuditEntry.id.desc()).limit(min(limit, 500))
    if before:
        q = q.where(AuditEntry.id < before)
    if action:
        q = q.where(AuditEntry.action.like(f"{action}%"))
    if actor:
        q = q.where(AuditEntry.actor == actor)
    async with app.sm() as s:
        rows = (await s.execute(q)).scalars().all()
        total = (await s.execute(select(func.count(AuditEntry.id)))).scalar()
    return {"entries": [entry_to_dict(e) for e in rows], "total": total}


@router.get("/audit/verify")
async def audit_verify(request: Request, _: AuthContext = Depends(admin)):
    return await get_app(request).audit.verify()


# ----------------------------------------------------------------------------- notifications & push
@router.get("/notifications")
async def notifications(request: Request, limit: int = 100, unread: bool = False, category: str | None = None,
                        _: AuthContext = Depends(viewer)):
    app = get_app(request)
    q = select(Notification).order_by(Notification.id.desc()).limit(min(limit, 500))
    if unread:
        q = q.where(Notification.read_at.is_(None))
    if category:
        q = q.where(Notification.category == category)
    async with app.sm() as s:
        rows = (await s.execute(q)).scalars().all()
        n_unread = (await s.execute(select(func.count(Notification.id)).where(Notification.read_at.is_(None)))).scalar()
    return {"notifications": [notification_to_dict(n) for n in rows], "unread": n_unread}


@router.post("/notifications/read")
async def mark_read(body: ReadBody, request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    async with app.sm() as s:
        q = update(Notification).where(Notification.read_at.is_(None)).values(read_at=utcnow())
        if not body.all:
            q = q.where(Notification.id.in_(body.ids or []))
        await s.execute(q)
        await s.commit()
    return {"ok": True}


@router.get("/push/public-key")
async def push_key(request: Request, _: AuthContext = Depends(viewer)):
    return {"public_key": get_app(request).notifier.public_key}


@router.post("/push/subscribe")
async def push_subscribe(body: PushSubscribeBody, request: Request, user: AuthContext = Depends(viewer)):
    if not body.endpoint.startswith("https://") or not body.keys.get("p256dh") or not body.keys.get("auth"):
        raise HTTPException(422, "invalid push subscription")
    app = get_app(request)
    await app.notifier.subscribe(user.user_id, body.endpoint, body.keys["p256dh"], body.keys["auth"],
                                 request.headers.get("user-agent"))
    await app.audit.record("user", user.username, "push.subscribe", ip=client_ip(request))
    return {"ok": True}


@router.post("/push/unsubscribe")
async def push_unsubscribe(body: PushUnsubscribeBody, request: Request, user: AuthContext = Depends(viewer)):
    await get_app(request).notifier.unsubscribe(body.endpoint)
    return {"ok": True}


@router.get("/push/subscriptions")
async def push_subscriptions(request: Request, user: AuthContext = Depends(viewer)):
    async with get_app(request).sm() as s:
        rows = (await s.execute(select(PushSubscription).where(PushSubscription.user_id == user.user_id))).scalars().all()
    return {"subscriptions": [{"id": r.id, "endpoint": r.endpoint[:60] + "…", "user_agent": r.user_agent,
                               "created_at": r.created_at.isoformat(), "failures": r.failures,
                               "last_success_at": r.last_success_at.isoformat() if r.last_success_at else None}
                              for r in rows]}


@router.post("/push/test")
async def push_test(request: Request, user: AuthContext = Depends(viewer)):
    app = get_app(request)
    async with app.sm() as s:
        subs = (await s.execute(select(PushSubscription).where(PushSubscription.user_id == user.user_id))).scalars().all()
    if not subs:
        raise HTTPException(409, "this account has no push subscriptions yet — enable notifications on a device first")
    ok = 0
    for sub in subs:
        ok += await app.notifier.push_one(sub, {"title": "JARVIS test notification",
                                               "body": "Push notifications are working on this device.",
                                               "tag": "test", "url": "/approvals", "severity": "info"})
    return {"sent": ok, "devices": len(subs), "last_error": app.notifier.push_stats.get("last_error")}


# ----------------------------------------------------------------------------- voice assistant
@router.post("/voice/command")
async def voice_command(body: VoiceBody, request: Request, user: AuthContext = Depends(viewer)):
    app = get_app(request)
    return await app.assistant.handle(user, body.text, channel=body.channel)


@router.post("/voice/confirm")
async def voice_confirm(body: ConfirmBody, request: Request, user: AuthContext = Depends(viewer)):
    return await get_app(request).assistant.confirm(user, body.id, body.accept, channel="voice")


@router.get("/voice/history")
async def voice_history(request: Request, limit: int = 50, user: AuthContext = Depends(viewer)):
    return {"messages": await get_app(request).assistant.history(user.user_id, min(limit, 200)),
            "llm": bool(get_app(request).llm)}


@router.get("/briefing")
async def briefing(request: Request, _: AuthContext = Depends(viewer)):
    app = get_app(request)
    return app.supervisor.get("orchestrator").memory.get("briefing") or {}


@router.post("/briefing")
async def new_briefing(request: Request, user: AuthContext = Depends(viewer)):
    app = get_app(request)
    return await app.bus.request("orchestrator", "briefing", {}, sender=f"user:{user.username}", timeout=90)
