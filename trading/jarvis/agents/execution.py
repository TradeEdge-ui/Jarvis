from __future__ import annotations

from jarvis.agents.base import Agent
from jarvis.db.models import Decision
from jarvis.market.instruments import fmt_price
from jarvis.timeutil import utcnow
from jarvis.trading.brokers.base import FillEvent, OrderRequest

REASON_TEXT = {"entry": "opened", "stop_loss": "stopped out", "take_profit": "took profit", "close": "closed",
               "flatten": "flattened (emergency)", "exit": "exited on signal", "limit": "limit filled", "stop": "stop filled"}


class SimulatedExecutionAgent(Agent):
    name = "execution"
    title = "Simulated Execution Agent"
    role = "Places paper / sandbox orders and watches them until they are filled, stopped or closed."
    responsibilities = [
        "Execute approved orders on the internal paper broker (live bid/ask, slippage, fees) or a broker sandbox",
        "Attach stop-loss, take-profit and optional trailing stops to every entry",
        "Close positions on strategy exits, approvals or emergency flatten",
        "Report every fill and keep decision records in sync; reconcile sandbox venues every 10 s",
        "Refuse anything that is not paper/sandbox — live-money endpoints are blocked in code",
    ]
    inputs = ["execution requests", "broker fills"]
    outputs = ["execution.order", "execution.fill"]
    interval = 10.0
    initial_delay = 5.0
    color = "#4ade80"
    icon = "zap"

    async def setup(self) -> None:
        for b in self.app.router.brokers:
            b.on_fill(self._on_fill)

    async def _on_fill(self, ev: FillEvent) -> None:
        d = ev.to_dict()
        verb = REASON_TEXT.get(ev.reason, ev.reason)
        pnl = f" · P&L {ev.realized_pnl:+,.2f}" if ev.reason != "entry" else ""
        text = f"{ev.symbol} {verb}: {ev.side} {ev.qty:g} @ {fmt_price(ev.price)} on {ev.broker}{pnl}"
        self.log(text, level="decision", data=d)
        await self.publish("execution.fill", d)
        self.app.hub.broadcast("fill", d)
        if ev.decision_id and ev.reason != "entry":
            async with self.app.sm() as s:
                dec = await s.get(Decision, ev.decision_id)
                if dec is not None:
                    dec.status = "closed"
                    dec.updated_at = utcnow()
                    await s.commit()
        sev = "info" if ev.reason in ("entry", "take_profit") else "warning"
        await self.app.notifier.notify(text, f"Fee {ev.fee:,.4f}. Paper/sandbox execution — no real money.",
                                       category="trade", severity=sev, data={"url": "/portfolio", **d})
        await self.app.audit.record("agent", self.name, f"fill.{ev.reason}", target=ev.symbol, details=d)

    async def on_execute(self, payload: dict, msg) -> dict:
        if self.app.settings.emergency.engaged:
            return {"ok": False, "status": "rejected", "message": "emergency stop engaged"}
        req = OrderRequest(symbol=payload["symbol"], side=payload["side"], qty=float(payload["qty"]),
                           type=payload.get("type", "market"), limit_price=payload.get("limit_price"),
                           stop_price=payload.get("stop_price"), stop_loss=payload.get("stop_loss"),
                           take_profit=payload.get("take_profit"), trailing_distance=payload.get("trailing_distance"),
                           decision_id=payload.get("decision_id"), strategy=payload.get("strategy"),
                           source=payload.get("source", "agent"), reason=payload.get("reason"))
        res = await self.app.router.place_order(req)
        d = res.to_dict()
        self.log(f"order {req.side} {req.qty:g} {req.symbol} → {res.status}: {res.message}",
                 level="decision" if res.ok else "warning", data={"request": req.__dict__, "result": d},
                 correlation_id=msg.correlation_id)
        await self.publish("execution.order", {"request": {k: v for k, v in req.__dict__.items()}, "result": d},
                           correlation_id=msg.correlation_id)
        self.app.hub.broadcast("order", d)
        await self.app.audit.record("agent", self.name, "order.place", target=req.symbol,
                                    details={"request": req.__dict__, "result": d})
        return d

    async def on_close(self, payload: dict, msg) -> dict:
        res = await self.app.router.close_position(payload["symbol"], payload.get("reason", "close"),
                                                   payload.get("decision_id"))
        if res is None:
            return {"ok": False, "status": "rejected", "message": f"no open position in {payload['symbol']}"}
        d = res.to_dict()
        self.log(f"close {payload['symbol']} → {res.status}: {res.message}", level="decision", data=d,
                 correlation_id=msg.correlation_id)
        await self.app.audit.record("agent", self.name, "position.close", target=payload["symbol"],
                                    details={"reason": payload.get("reason"), "result": d})
        return d

    async def on_flatten(self, payload: dict, msg) -> dict:
        cancelled = await self.app.router.cancel_all()
        results = []
        for p in await self.app.router.positions():
            r = await self.app.router.close_position(p.symbol, "flatten")
            results.append({"symbol": p.symbol, "result": r.to_dict() if r else None})
        self.log(f"flatten: cancelled {cancelled} resting orders, closed {len(results)} positions", level="decision",
                 data={"results": results, "reason": payload.get("reason")})
        return {"ok": True, "cancelled": cancelled, "closed": results}

    async def run_cycle(self) -> None:
        await self.app.router.sync_external()
        open_orders = len(self.app.paper._resting)
        self.metrics.update(resting_orders=open_orders,
                            venues={b.name: getattr(b, "connected", True) for b in self.app.router.brokers})
