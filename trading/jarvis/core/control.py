"""Emergency stop and the approval queue — shared by the API, the voice assistant and the agents."""
from __future__ import annotations

import asyncio
from datetime import timedelta

from sqlalchemy import select

from jarvis.db.models import Approval, Decision
from jarvis.timeutil import utcnow


def approval_to_dict(a: Approval, d: Decision | None = None) -> dict:
    out = {"id": a.id, "decision_id": a.decision_id, "created_at": a.created_at.isoformat(),
           "expires_at": a.expires_at.isoformat(), "status": a.status, "decided_by": a.decided_by,
           "decided_at": a.decided_at.isoformat() if a.decided_at else None, "channel": a.channel, "note": a.note,
           "summary": a.summary or {}}
    if d is not None:
        out["decision"] = {"symbol": d.symbol, "action": d.action, "direction": d.direction, "strategy": d.strategy,
                           "confidence": d.confidence, "entry_price": d.entry_price, "stop_loss": d.stop_loss,
                           "take_profit": d.take_profit, "quantity": d.quantity, "notional": d.notional,
                           "risk_amount": d.risk_amount, "rationale": d.rationale, "status": d.status}
    return out


class EmergencyService:
    def __init__(self, app):
        self.app = app
        self._lock = asyncio.Lock()

    @property
    def state(self):
        return self.app.settings.emergency

    async def engage(self, actor: str, reason: str, flatten: bool = False, ip: str | None = None) -> dict:
        app = self.app
        async with self._lock:
            already = app.settings.emergency.engaged
            if not already or (flatten and not app.settings.emergency.flatten):
                await app.settings.update("emergency", {"engaged": True, "reason": reason, "engaged_by": actor,
                                                        "engaged_at": utcnow().isoformat(), "flatten": flatten,
                                                        "released_by": None, "released_at": None}, actor)
            cancelled = await app.router.cancel_all()
            cancelled_approvals = await app.approvals.cancel_pending("emergency stop")
            closed = []
            if flatten:
                for p in await app.router.positions():
                    r = await app.router.close_position(p.symbol, "flatten")
                    closed.append({"symbol": p.symbol, "ok": bool(r and r.ok), "message": r.message if r else "no position"})
        details = {"reason": reason, "flatten": flatten, "cancelled_orders": cancelled,
                   "cancelled_approvals": cancelled_approvals, "closed": closed, "already_engaged": already}
        await app.audit.record("user" if not actor.startswith("agent:") else "agent", actor, "emergency.engage",
                               details=details, ip=ip)
        await app.bus.publish("system.emergency", {"engaged": True, **details}, sender=actor)
        app.hub.broadcast("emergency", app.settings.emergency.model_dump(), key="emergency")
        await app.notifier.notify("EMERGENCY STOP ENGAGED" + (" — positions flattened" if flatten else ""),
                                  f"{reason} (by {actor}). All new trading is halted until the owner releases it.",
                                  severity="critical", category="risk", data={"url": "/"})
        return {**app.settings.emergency.model_dump(), **details}

    async def release(self, actor: str, note: str | None = None, ip: str | None = None) -> dict:
        app = self.app
        async with self._lock:
            if not app.settings.emergency.engaged:
                return app.settings.emergency.model_dump()
            await app.settings.update("emergency", {"engaged": False, "released_by": actor,
                                                    "released_at": utcnow().isoformat()}, actor)
            summary = await app.portfolio.summary()
            # acknowledge the drawdown: start a new high-water mark, otherwise protection re-triggers instantly
            await app.portfolio.reset_peak(summary["equity"])
        await app.audit.record("user", actor, "emergency.release", details={"note": note, "equity": summary["equity"]}, ip=ip)
        await app.bus.publish("system.emergency", {"engaged": False, "released_by": actor}, sender=actor)
        app.hub.broadcast("emergency", app.settings.emergency.model_dump(), key="emergency")
        await app.notifier.notify("Emergency stop released", f"Trading re-enabled by {actor}. High-water mark reset to "
                                  f"{summary['equity']:,.2f}.", severity="warning", category="risk")
        return app.settings.emergency.model_dump()


class ApprovalError(Exception):
    pass


class ApprovalService:
    def __init__(self, app):
        self.app = app
        self._locks: dict[int, asyncio.Lock] = {}

    async def create(self, decision_id: int) -> dict:
        app = self.app
        ttl = app.settings.trading.approval_ttl_minutes
        async with app.sm() as s:
            d = await s.get(Decision, decision_id)
            side = {"buy": "BUY", "sell": "SELL", "close": "CLOSE"}[d.action]
            summary = {"title": f"{side} {d.quantity or ''} {d.symbol}".replace("  ", " ").strip(),
                       "symbol": d.symbol, "action": d.action, "confidence": d.confidence, "entry": d.entry_price,
                       "stop_loss": d.stop_loss, "take_profit": d.take_profit, "risk_amount": d.risk_amount,
                       "notional": d.notional, "strategy": d.strategy}
            a = Approval(decision_id=decision_id, expires_at=utcnow() + timedelta(minutes=ttl), summary=summary)
            s.add(a)
            await s.commit()
            await s.refresh(a)
            out = approval_to_dict(a, d)
        app.hub.broadcast("approval", out)
        risk_txt = f", risk ${d.risk_amount:,.2f}" if d.risk_amount else ""
        await app.notifier.notify(f"Approval needed: {summary['title']}",
                                  f"Confidence {d.confidence:.2f}{risk_txt}. Expires in {ttl} min.",
                                  severity="warning", category="approval",
                                  data={"url": f"/approvals?id={a.id}", "approval_id": a.id})
        await app.audit.record("agent", "orchestrator", "approval.request", target=d.symbol,
                               details={"approval_id": a.id, "decision_id": decision_id})
        return out

    async def list(self, status: str | None = None, limit: int = 100) -> list[dict]:
        async with self.app.sm() as s:
            q = select(Approval, Decision).join(Decision, Decision.id == Approval.decision_id) \
                .order_by(Approval.created_at.desc()).limit(limit)
            if status:
                q = q.where(Approval.status == status)
            return [approval_to_dict(a, d) for a, d in (await s.execute(q)).all()]

    async def get(self, approval_id: int) -> dict | None:
        async with self.app.sm() as s:
            a = await s.get(Approval, approval_id)
            if a is None:
                return None
            return approval_to_dict(a, await s.get(Decision, a.decision_id))

    async def decide(self, approval_id: int, approve: bool, actor: str, channel: str = "web",
                     note: str | None = None, ip: str | None = None) -> dict:
        app = self.app
        lock = self._locks.setdefault(approval_id, asyncio.Lock())
        async with lock:
            async with app.sm() as s:
                a = await s.get(Approval, approval_id)
                if a is None:
                    raise ApprovalError("approval not found")
                if a.status != "pending":
                    raise ApprovalError(f"approval already {a.status}")
                if a.expires_at < utcnow():
                    a.status = "expired"
                    d = await s.get(Decision, a.decision_id)
                    d.status = "expired"
                    await s.commit()
                    raise ApprovalError("approval expired")
                a.status = "approved" if approve else "rejected"
                a.decided_by, a.decided_at, a.channel, a.note = actor, utcnow(), channel, note
                decision_id = a.decision_id
                if not approve:
                    d = await s.get(Decision, decision_id)
                    d.status = "rejected_by_user"
                    d.updated_at = utcnow()
                await s.commit()
            await app.audit.record("user", actor, "approval.approve" if approve else "approval.reject",
                                   target=str(approval_id), details={"decision_id": decision_id, "channel": channel,
                                                                     "note": note}, ip=ip)
            result: dict = {"ok": True, "message": "rejected"}
            if approve:
                try:
                    result = await app.bus.request("orchestrator", "execute_approved",
                                                   {"decision_id": decision_id, "approval_id": approval_id,
                                                    "actor": actor}, sender=f"user:{actor}", timeout=90)
                except Exception as e:
                    result = {"ok": False, "message": f"execution request failed: {e}"}
                async with app.sm() as s:
                    a = await s.get(Approval, approval_id)
                    a.status = "executed" if result.get("ok") else "failed"
                    if not result.get("ok"):
                        a.note = ((a.note or "") + f" | {result.get('message')}").strip(" |")
                    await s.commit()
        out = await self.get(approval_id)
        app.hub.broadcast("approval", out)
        return {"approval": out, "result": result}

    async def expire_due(self) -> int:
        n = 0
        async with self.app.sm() as s:
            rows = (await s.execute(select(Approval).where(Approval.status == "pending",
                                                           Approval.expires_at < utcnow()))).scalars().all()
            for a in rows:
                a.status = "expired"
                d = await s.get(Decision, a.decision_id)
                if d:
                    d.status = "expired"
                n += 1
            await s.commit()
        for a in rows:
            self.app.hub.broadcast("approval", {"id": a.id, "status": "expired"})
        return n

    async def cancel_pending(self, reason: str) -> int:
        n = 0
        async with self.app.sm() as s:
            rows = (await s.execute(select(Approval).where(Approval.status == "pending"))).scalars().all()
            for a in rows:
                a.status = "cancelled"
                a.note = reason
                d = await s.get(Decision, a.decision_id)
                if d:
                    d.status = "cancelled"
                n += 1
            await s.commit()
        return n
