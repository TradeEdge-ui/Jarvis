from __future__ import annotations

import asyncio
import time
import uuid

from jarvis.agents.base import Agent
from jarvis.db.models import Decision
from jarvis.timeutil import utcnow
from jarvis.trading import strategies as S

ANALYSTS = ("technical", "fundamental", "news", "sentiment")


def _compact_report(r: dict) -> dict:
    keep = ("agent", "score", "confidence", "summary", "stance", "signals", "components", "quality", "coverage",
            "factors", "headlines", "items", "direct_items", "details", "levels", "source", "error")
    out = {k: r.get(k) for k in keep if k in r}
    if "headlines" in out:
        out["headlines"] = [{k: h.get(k) for k in ("title", "source", "sentiment", "url", "published_at")}
                            for h in (out["headlines"] or [])[:5]]
    return out


def decision_to_dict(d: Decision) -> dict:
    return {"id": d.id, "ts": d.ts.isoformat(), "cycle_id": d.cycle_id, "symbol": d.symbol, "timeframe": d.timeframe,
            "action": d.action, "status": d.status, "strategy": d.strategy, "direction": d.direction,
            "confidence": d.confidence, "score": d.score, "entry_price": d.entry_price, "stop_loss": d.stop_loss,
            "take_profit": d.take_profit, "quantity": d.quantity, "notional": d.notional, "risk_amount": d.risk_amount,
            "reports": d.reports, "risk": d.risk, "allocation": d.allocation, "verification": d.verification,
            "signal": d.signal, "rationale": d.rationale, "narrative": d.narrative, "order_id": d.order_id,
            "approval_id": d.approval_id, "mode": d.mode, "updated_at": d.updated_at.isoformat()}


def build_rationale(sym: str, signal: dict, reports: dict, alloc: dict | None = None, verdict: dict | None = None,
                    verification: dict | None = None, route: str | None = None) -> str:
    act = signal.get("action", "hold")
    lines = []
    if act == "hold":
        lines.append(f"HOLD {sym}: " + "; ".join(signal.get("reasons", [])[:2]))
    elif act == "close":
        lines.append(f"CLOSE {sym}: " + "; ".join(signal.get("reasons", [])))
    else:
        lead = signal.get("strategy")
        lines.append(f"{act.upper()} {sym} — composite {signal.get('composite', 0):+.2f}, confidence "
                     f"{signal.get('confidence', 0):.2f}, led by {S.SPECS[lead].title if lead in S.SPECS else lead}.")
        lines.append(f"Entry ≈ {signal.get('entry_ref')}, stop {signal.get('stop_loss')}, target {signal.get('take_profit')}.")
    for name in ANALYSTS:
        r = reports.get(name)
        if r:
            lines.append(f"{name.capitalize()}: {r.get('summary', 'n/a')}"[:260])
    ev = signal.get("evidence")
    if ev:
        lines.append("Evidence: " + "; ".join(f"{k}: {v}" for k, v in ev.items())[:400])
    if alloc:
        lines.append(f"Size: {alloc.get('qty')} (${alloc.get('notional', 0):,.2f}), risk ${alloc.get('risk_amount', 0):,.2f} = "
                     f"{alloc.get('risk_pct', 0):.3f}% of equity via {alloc.get('method')}.")
    if verdict:
        lines.append(f"Risk: {verdict.get('summary')}")
    if verification:
        lines.append("Verification: " + ("all checks passed" if verification.get("ok") else "FAILED — " + "; ".join(
            c["name"] for c in verification.get("checks", []) if not c["passed"])))
    if route:
        lines.append(f"Route: {route}")
    return "\n".join(lines)


class MasterOrchestratorAgent(Agent):
    name = "orchestrator"
    title = "Master Orchestrator Agent"
    role = "Runs the decision pipeline end to end and keeps every agent working towards one plan."
    responsibilities = [
        "Each minute: pick candidates (Research) + open positions, and evaluate each on every new closed bar",
        "Collect technical, fundamental, news and sentiment reports in parallel, then ask Strategy for a proposal",
        "Route proposals through Capital (size) → Risk (approve) → Math (verify) → mode policy → Execution or the approval queue",
        "Write a complete, human-readable decision record for every evaluation, including holds and rejections",
        "Execute owner-approved trades after re-validating them against current prices",
        "Produce briefings (deterministic, or narrated by the language model when configured)",
    ]
    inputs = ["research candidates", "analyst reports", "strategy proposals", "risk/capital/math verdicts", "approvals"]
    outputs = ["decisions", "execution requests", "approval requests", "briefings"]
    interval = 60.0
    initial_delay = 25.0
    concurrency = 2
    color = "#e879f9"
    icon = "brain"

    def __init__(self, app):
        super().__init__(app)
        self._sem = asyncio.Semaphore(3)
        self._last_briefing = 0.0

    async def run_cycle(self) -> None:
        expired = await self.app.approvals.expire_due()
        if expired:
            self.log(f"{expired} approval request(s) expired unanswered", level="warning")
        if self.app.settings.emergency.engaged:
            self.metrics["state"] = "halted by emergency stop"
            return
        ts = self.app.settings.trading
        try:
            cand = (await self.ask("research", "candidates", {}, timeout=10)).get("candidates") or []
        except Exception:
            cand = []
        if not cand:
            cand = ts.watchlist[:ts.analysis_symbols_per_cycle]
        held = {p.symbol: p for p in await self.app.router.positions()}
        symbols = list(dict.fromkeys([*held, *cand]))
        last_bar = dict(self.memory.get("last_bar") or {})
        now = utcnow()
        jobs = []
        for sym in symbols:
            inst = self.app.registry.maybe(sym)
            if inst is None:
                continue
            if not self.app.market_calendar.status(inst.calendar, now).is_open:
                continue
            try:
                bars = await self.app.market.candles(sym, ts.timeframe, 3, closed_only=True)
            except Exception:
                continue
            if not bars:
                continue
            key = f"{sym}:{ts.timeframe}"
            if last_bar.get(key) == bars[-1].ts:
                continue
            last_bar[key] = bars[-1].ts
            jobs.append(self._guarded(sym, held.get(sym)))
        if jobs:
            results = await asyncio.gather(*jobs)
            await self.memory.set("last_bar", last_bar)
            acted = [r for r in results if r and r.get("action") != "hold"]
            self.metrics.update(last_evaluated=len(results), last_actionable=len(acted), state=f"mode {ts.mode}")
            self.log(f"cycle: evaluated {len(results)} instrument(s) on new {ts.timeframe} bars — "
                     f"{len(acted)} actionable", level="decision" if acted else "info",
                     data={"results": [{k: r.get(k) for k in ("symbol", "action", "status", "id")} for r in results if r]})
        if time.time() - self._last_briefing > 3600:
            self._last_briefing = time.time()
            try:
                b = await self.briefing()
                await self.memory.set("briefing", b)
                self.app.hub.broadcast("briefing", b, key="briefing")
            except Exception as e:
                self.record_error(e, "briefing")

    async def _guarded(self, sym, position):
        async with self._sem:
            try:
                return await self.evaluate(sym, position)
            except Exception as e:
                self.record_error(e, f"evaluating {sym}")
                return None

    async def _report(self, agent: str, payload: dict, cid: str) -> dict:
        try:
            return await self.ask(agent, "analyze", payload, timeout=30, correlation_id=cid)
        except Exception as e:
            return {"agent": agent, "score": 0.0, "confidence": 0.0, "summary": f"unavailable: {e}"[:200]}

    async def evaluate(self, sym: str, position=None, forced: bool = False) -> dict:
        ts = self.app.settings.trading
        cid = uuid.uuid4().hex[:16]
        tf = ts.timeframe
        self.log(f"evaluating {sym} on {tf}" + (" (forced)" if forced else ""), correlation_id=cid)
        rep = await asyncio.gather(
            self._report("technical", {"symbol": sym, "timeframe": tf, "trend_timeframe": ts.trend_timeframe}, cid),
            self._report("fundamental", {"symbol": sym}, cid), self._report("news", {"symbol": sym}, cid),
            self._report("sentiment", {"symbol": sym}, cid))
        reports = dict(zip(ANALYSTS, rep))
        pos = {"qty": position.qty, "strategy": position.strategy, "avg_price": position.avg_price,
               "broker": position.broker} if position is not None else None
        signal = await self.ask("strategy", "propose", {"symbol": sym, "timeframe": tf, "reports": reports,
                                                        "position": pos}, timeout=30, correlation_id=cid)
        dec = Decision(cycle_id=cid, symbol=sym, timeframe=tf, action=signal["action"], status="evaluating",
                       strategy=signal.get("strategy"), direction=int(signal.get("direction") or 0),
                       confidence=float(signal.get("confidence") or 0), score=float(signal.get("composite") or 0),
                       entry_price=signal.get("entry_ref"), stop_loss=signal.get("stop_loss"),
                       take_profit=signal.get("take_profit"), reports={k: _compact_report(v) for k, v in reports.items()},
                       signal={k: v for k, v in signal.items() if k != "reasons"} | {"reasons": signal.get("reasons", [])[:12]},
                       mode=ts.mode)
        if signal["action"] == "hold":
            dec.status = "hold"
            dec.rationale = build_rationale(sym, signal, reports)
            return await self._save(dec, level="info")
        if signal["action"] == "close":
            return await self._close_flow(dec, signal, reports, cid)
        return await self._entry_flow(dec, signal, reports, cid)

    async def _entry_flow(self, dec: Decision, signal: dict, reports: dict, cid: str) -> dict:
        ts = self.app.settings.trading
        sym = dec.symbol
        alloc = await self.ask("capital", "size", {"symbol": sym, "direction": dec.direction, "entry": dec.entry_price,
                                                   "stop": dec.stop_loss, "confidence": dec.confidence,
                                                   "strategy": dec.strategy, "atr_pct": signal.get("atr_pct")},
                               correlation_id=cid)
        dec.allocation = alloc
        if alloc["qty"] <= 0:
            dec.status = "rejected_capital"
            dec.rationale = build_rationale(sym, signal, reports, alloc) + "\nCapital: " + "; ".join(alloc.get("notes", [])[-2:])
            return await self._save(dec)
        proposal = {"symbol": sym, "direction": dec.direction, "entry": dec.entry_price, "stop_loss": dec.stop_loss,
                    "take_profit": dec.take_profit, "qty": alloc["qty"], "strategy": dec.strategy,
                    "confidence": dec.confidence, "atr": signal.get("atr"), "atr_pct": signal.get("atr_pct")}
        verdict = await self.ask("risk", "evaluate", {"proposal": proposal}, correlation_id=cid)
        dec.risk = verdict
        if not verdict["approved"]:
            dec.status = "rejected_risk"
            dec.rationale = build_rationale(sym, signal, reports, alloc, verdict)
            return await self._save(dec)
        verification = await self.ask("math", "verify", {"proposal": proposal, "allocation": alloc}, correlation_id=cid)
        dec.verification = verification
        dec.quantity, dec.notional, dec.risk_amount = alloc["qty"], alloc["notional"], alloc["risk_amount"]
        if not verification["ok"]:
            dec.status = "rejected_verification"
            dec.rationale = build_rationale(sym, signal, reports, alloc, verdict, verification)
            await self.app.notifier.notify(f"Trade on {sym} blocked: verification failed",
                                           "The Mathematical Calculation agent's independent re-computation disagreed.",
                                           severity="warning", category="risk")
            return await self._save(dec)
        route, execute = self._route(dec, alloc)
        dec.rationale = build_rationale(sym, signal, reports, alloc, verdict, verification, route)
        if not ts.trading_enabled or ts.mode == "observe":
            dec.status = "signal_only"
            return await self._save(dec)
        if execute:
            saved = await self._save(dec, level="decision", final=False)
            return await self._execute(saved["id"], cid)
        saved = await self._save(dec, level="decision", final=False)
        approval = await self.app.approvals.create(saved["id"])
        return await self._update(saved["id"], status="awaiting_approval", approval_id=approval["id"])

    def _route(self, dec: Decision, alloc: dict) -> tuple[str, bool]:
        ts = self.app.settings.trading
        if not ts.trading_enabled:
            return "automated trading is switched off → signal only", False
        if ts.mode == "observe":
            return "observe mode → signal only", False
        if ts.mode == "supervised":
            return "supervised mode → owner approval required", False
        if ts.mode == "autonomous":
            return "autonomous mode → executed automatically (paper/sandbox)", True
        ok = dec.confidence >= ts.hybrid_auto_confidence and alloc["risk_pct"] <= ts.hybrid_auto_max_risk_pct
        if ok:
            return (f"hybrid mode: confidence {dec.confidence:.2f} ≥ {ts.hybrid_auto_confidence} and risk "
                    f"{alloc['risk_pct']:.2f}% ≤ {ts.hybrid_auto_max_risk_pct}% → executed automatically"), True
        return (f"hybrid mode: confidence {dec.confidence:.2f} / risk {alloc['risk_pct']:.2f}% outside the auto-execute "
                f"band (≥ {ts.hybrid_auto_confidence} and ≤ {ts.hybrid_auto_max_risk_pct}%) → owner approval required"), False

    async def _close_flow(self, dec: Decision, signal: dict, reports: dict, cid: str) -> dict:
        ts = self.app.settings.trading
        if ts.mode == "observe" or not ts.trading_enabled:
            dec.status = "signal_only"
            dec.rationale = build_rationale(dec.symbol, signal, reports, route="observe/disabled → signal only")
            return await self._save(dec)
        if ts.mode == "supervised":
            dec.rationale = build_rationale(dec.symbol, signal, reports, route="supervised mode → owner approval required")
            saved = await self._save(dec, level="decision", final=False)
            approval = await self.app.approvals.create(saved["id"])
            return await self._update(saved["id"], status="awaiting_approval", approval_id=approval["id"])
        dec.rationale = build_rationale(dec.symbol, signal, reports, route=f"{ts.mode} mode → risk-reducing exit executed")
        saved = await self._save(dec, level="decision", final=False)
        return await self._execute(saved["id"], cid)

    async def _execute(self, decision_id: int, cid: str, actor: str | None = None) -> dict:
        async with self.app.sm() as s:
            d = await s.get(Decision, decision_id)
            sym, action, qty = d.symbol, d.action, d.quantity
            payload = {"symbol": sym, "side": "buy" if d.direction > 0 else "sell", "qty": qty,
                       "stop_loss": d.stop_loss, "take_profit": d.take_profit, "decision_id": d.id,
                       "strategy": d.strategy, "source": "approval" if actor else "agent"}
        risk = self.app.settings.risk
        if action == "close":
            res = await self.ask("execution", "close", {"symbol": sym, "reason": "exit", "decision_id": decision_id},
                                 timeout=60, correlation_id=cid)
        else:
            if risk.use_trailing_stop and payload["stop_loss"] is not None:
                atr = (d.signal or {}).get("atr")
                if atr:
                    payload["trailing_distance"] = atr * risk.trailing_atr_multiple
            res = await self.ask("execution", "execute", payload, timeout=60, correlation_id=cid)
        status = "executed" if res.get("ok") and res.get("status") == "filled" else \
            "submitted" if res.get("ok") else "execution_failed"
        out = await self._update(decision_id, status=status, order_id=res.get("order_id"))
        if status == "execution_failed":
            await self.app.notifier.notify(f"Order for {sym} failed", res.get("message", ""), severity="warning",
                                           category="trade", data={"url": f"/decisions/{decision_id}"})
        if self.app.llm and status in ("executed", "submitted"):
            asyncio.create_task(self._narrate(decision_id))
        return out

    async def _save(self, dec: Decision, level: str = "decision", final: bool = True) -> dict:
        dec.updated_at = utcnow()
        async with self.app.sm() as s:
            s.add(dec)
            await s.commit()
            await s.refresh(dec)
        d = decision_to_dict(dec)
        if dec.status != "hold" or level == "decision":
            self.log(f"decision #{dec.id} {dec.symbol}: {dec.action.upper()} → {dec.status}",
                     level=level if dec.status != "hold" else "info",
                     data={"id": dec.id, "rationale": dec.rationale}, correlation_id=dec.cycle_id)
        self._broadcast(d)
        if final and dec.status != "hold":
            await self.app.audit.record("agent", self.name, f"decision.{dec.status}", target=dec.symbol,
                                        details={"decision_id": dec.id, "action": dec.action,
                                                 "confidence": dec.confidence})
        return d

    async def _update(self, decision_id: int, **fields) -> dict:
        async with self.app.sm() as s:
            d = await s.get(Decision, decision_id)
            for k, v in fields.items():
                setattr(d, k, v)
            d.updated_at = utcnow()
            await s.commit()
            await s.refresh(d)
        out = decision_to_dict(d)
        self._broadcast(out)
        await self.app.audit.record("agent", self.name, f"decision.{d.status}", target=d.symbol,
                                    details={"decision_id": d.id, "action": d.action, **{k: v for k, v in fields.items()
                                                                                          if k != "status"}})
        self.log(f"decision #{d.id} {d.symbol} → {d.status}", level="decision", data={"id": d.id},
                 correlation_id=d.cycle_id)
        return out

    def _broadcast(self, d: dict) -> None:
        self.app.hub.broadcast("decision", {k: d[k] for k in ("id", "ts", "symbol", "action", "status", "strategy",
                                                              "confidence", "score", "entry_price", "stop_loss",
                                                              "take_profit", "quantity", "approval_id", "mode")})

    async def _narrate(self, decision_id: int) -> None:
        try:
            async with self.app.sm() as s:
                d = await s.get(Decision, decision_id)
                data = decision_to_dict(d)
            text = await self.app.llm.narrate_decision(data)
            if text:
                async with self.app.sm() as s:
                    d = await s.get(Decision, decision_id)
                    d.narrative = text
                    await s.commit()
        except Exception as e:
            self.log(f"narrative for decision #{decision_id} unavailable: {e}", level="warning")

    # ------------------------------------------------------------------ requests
    async def on_execute_approved(self, payload: dict, msg) -> dict:
        """Re-validate an owner-approved decision against current conditions, then execute it."""
        decision_id = int(payload["decision_id"])
        async with self.app.sm() as s:
            d = await s.get(Decision, decision_id)
            if d is None:
                return {"ok": False, "message": "decision not found"}
            snapshot = decision_to_dict(d)
        cid = snapshot["cycle_id"]
        if self.app.settings.emergency.engaged:
            await self._update(decision_id, status="approval_invalidated")
            return {"ok": False, "message": "emergency stop engaged — not executed"}
        if snapshot["action"] == "close":
            out = await self._execute(decision_id, cid, actor=payload.get("actor"))
            return {"ok": out["status"] in ("executed", "submitted"), "decision": out, "message": out["status"]}
        sym = snapshot["symbol"]
        price = self.app.market.price(sym)
        if price is None:
            await self._update(decision_id, status="approval_invalidated")
            return {"ok": False, "message": "no live price"}
        sig = snapshot["signal"] or {}
        alloc = await self.ask("capital", "size", {"symbol": sym, "direction": snapshot["direction"], "entry": price,
                                                   "stop": snapshot["stop_loss"], "confidence": snapshot["confidence"],
                                                   "strategy": snapshot["strategy"], "atr_pct": sig.get("atr_pct")},
                               correlation_id=cid)
        proposal = {"symbol": sym, "direction": snapshot["direction"], "entry": price, "stop_loss": snapshot["stop_loss"],
                    "take_profit": snapshot["take_profit"], "qty": alloc["qty"], "strategy": snapshot["strategy"],
                    "confidence": snapshot["confidence"], "atr": sig.get("atr"), "atr_pct": sig.get("atr_pct")}
        problems = []
        if alloc["qty"] <= 0:
            problems.append("capital: size rounds to zero at the current price")
        verdict = await self.ask("risk", "evaluate", {"proposal": proposal}, correlation_id=cid) if not problems else None
        if verdict and not verdict["approved"]:
            problems.append(verdict["summary"])
        verification = None
        if not problems:
            verification = await self.ask("math", "verify", {"proposal": proposal, "allocation": alloc},
                                          correlation_id=cid)
            if not verification["ok"]:
                problems.append("verification failed")
        if problems:
            await self._update(decision_id, status="approval_invalidated", risk=verdict or {}, allocation=alloc)
            self.log(f"approved decision #{decision_id} no longer valid: {'; '.join(problems)}", level="warning",
                     correlation_id=cid)
            return {"ok": False, "message": "; ".join(problems)}
        await self._update(decision_id, entry_price=price, quantity=alloc["qty"], notional=alloc["notional"],
                           risk_amount=alloc["risk_amount"], allocation=alloc, risk=verdict, verification=verification)
        out = await self._execute(decision_id, cid, actor=payload.get("actor"))
        return {"ok": out["status"] in ("executed", "submitted"), "decision": out, "message": out["status"]}

    async def on_evaluate_now(self, payload: dict, msg) -> dict:
        syms = [payload["symbol"]] if payload.get("symbol") else self.app.settings.trading.watchlist[
            :self.app.settings.trading.analysis_symbols_per_cycle]
        held = {p.symbol: p for p in await self.app.router.positions()}
        out = []
        for sym in syms:
            if self.app.registry.maybe(sym) is None:
                continue
            r = await self.evaluate(sym, held.get(sym), forced=True)
            out.append({k: r.get(k) for k in ("id", "symbol", "action", "status", "confidence", "rationale")})
        return {"decisions": out}

    async def briefing(self) -> dict:
        app = self.app
        s = app.portfolio.last_summary or await app.portfolio.summary()
        scan = app.supervisor.get("research").memory.get("scan") or {}
        mood = app.supervisor.get("sentiment").memory.get("market_mood") or {}
        events = [e.to_dict() for e in app.econ.upcoming(hours=24, min_impact="High")]
        from sqlalchemy import func, select
        since = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        async with app.sm() as ses:
            counts = dict((await ses.execute(select(Decision.status, func.count(Decision.id))
                                             .where(Decision.ts >= since).group_by(Decision.status))).all())
        ov = scan.get("overview", {})
        fg = mood.get("fear_greed") or {}
        lines = [
            f"Equity {s['equity']:,.2f} {app.config.base_currency} ({s['day_pnl']:+,.2f} today, {s['day_pnl_pct']:+.2f}%); "
            f"drawdown {s['drawdown_pct']:.2f}% from peak; {s['open_positions']} open position(s); "
            f"gross exposure {s['gross_exposure_pct']:.1f}%.",
            f"Market: {ov.get('advancers', '?')} of {ov.get('instruments', '?')} instruments up over 24h; regimes "
            f"{ov.get('regimes', {})}; leaders {', '.join(ov.get('leaders', []))}, laggards {', '.join(ov.get('laggards', []))}.",
            f"Sentiment: Fear & Greed {fg.get('value', 'n/a')} ({fg.get('label', 'n/a')}); news mood "
            f"{mood.get('news_mood_24h') if mood.get('news_mood_24h') is None else round(mood['news_mood_24h'], 2)}.",
            f"Decisions today: {counts or 'none yet'}. Mode: {app.settings.trading.mode}"
            + (" — EMERGENCY STOP ENGAGED" if app.settings.emergency.engaged else "") + ".",
            ("High-impact events next 24h: " + "; ".join(f"{e['currency']} {e['title']} at {e['time'][11:16]} UTC"
                                                         for e in events[:5])) if events else "No high-impact events in the next 24h.",
        ]
        text = "\n".join(lines)
        narrated = None
        if app.llm:
            try:
                narrated = await app.llm.briefing(text)
            except Exception as e:
                self.log(f"LLM briefing unavailable: {e}", level="warning")
        b = {"text": text, "narrated": narrated, "ts": utcnow().isoformat()}
        self.log("briefing prepared", data=b)
        return b

    async def on_briefing(self, payload: dict, msg) -> dict:
        b = await self.briefing()
        await self.memory.set("briefing", b)
        return b
