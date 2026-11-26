"""JARVIS voice/text assistant.

Two layers:
1. A deterministic intent engine (always available) that answers from live platform data and executes commands.
2. When a language model is configured, free-form questions go to Claude with READ-ONLY tools plus one
   ``propose_action`` tool. Proposed actions are never executed by the model: the owner must confirm by voice
   ("confirm") or by tapping Confirm — the same deterministic code path, role checks and audit log as the UI.

Releasing the emergency stop is deliberately impossible from the assistant (password re-entry in the UI only).
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select

from jarvis.agents.orchestrator import decision_to_dict
from jarvis.core.control import ApprovalError
from jarvis.db.models import Backtest, Decision, VoiceMessage
from jarvis.intel.news import news_to_dict
from jarvis.market.instruments import fmt_price
from jarvis.security.auth import AuthContext, role_at_least
from jarvis.timeutil import utcnow
from jarvis.trading import strategies as S

AGENT_WORDS = {"orchestrator": "orchestrator", "master": "orchestrator", "research": "research",
               "technical": "technical", "fundamental": "fundamental", "news": "news", "sentiment": "sentiment",
               "strategy": "strategy", "execution": "execution", "risk": "risk", "capital": "capital",
               "pnl": "pnl", "profit": "pnl", "math": "math", "mathematical": "math", "maths": "math",
               "clock": "clock", "backtest": "backtest", "backtesting": "backtest", "testing": "backtest",
               "monitor": "monitor", "monitoring": "monitor"}
STRATEGY_WORDS = {"ema": "ema_trend", "trend": "ema_trend", "rsi": "rsi_reversion", "reversion": "rsi_reversion",
                  "mean": "rsi_reversion", "donchian": "donchian_breakout", "breakout": "donchian_breakout",
                  "macd": "macd_momentum", "momentum": "macd_momentum", "ensemble": "ensemble"}
MODES = ("observe", "supervised", "hybrid", "autonomous")
YES = re.compile(r"^\s*(yes|yeah|yep|confirm(ed)?|do it|go ahead|proceed|affirmative|correct|ok(ay)?)\b", re.I)
NO = re.compile(r"^\s*(no|nope|cancel|never ?mind|abort|don'?t|stop that)\b", re.I)

HELP = ("You can ask me for a status report, your portfolio or P&L, open positions, performance, the price or analysis "
        "of an instrument, the latest news, the economic calendar, market hours, what any agent is doing, or why a "
        "decision was made. Commands: emergency stop, flatten all, approve or reject a trade, switch to "
        "observe / supervised / hybrid / autonomous mode, pause or resume an agent, scan the market, or backtest a "
        "strategy. Anything that changes the system asks you to confirm first.")


@dataclass
class PendingAction:
    action: str
    args: dict
    description: str
    min_role: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    expires: float = field(default_factory=lambda: time.time() + 120)


def _money(x) -> str:
    return "n/a" if x is None else f"${x:,.2f}"


class Assistant:
    def __init__(self, app):
        self.app = app
        self._pending: dict[int, PendingAction] = {}

    # ------------------------------------------------------------------ entry point
    async def handle(self, ctx: AuthContext, text: str, channel: str = "voice") -> dict:
        text = (text or "").strip()[:1000]
        if not text:
            return self._reply("I didn't catch that.", intent="empty")
        await self._store(ctx.user_id, "user", text, None, {"channel": channel})
        reply = await self._route(ctx, text, channel)
        await self._store(ctx.user_id, "assistant", reply["text"], reply.get("intent"),
                          {k: v for k, v in reply.items() if k in ("confirm", "data_kind", "source")})
        return reply

    async def confirm(self, ctx: AuthContext, pending_id: str | None, accept: bool, channel: str = "voice") -> dict:
        p = self._pending.get(ctx.user_id)
        if p is None or (pending_id and p.id != pending_id) or p.expires < time.time():
            self._pending.pop(ctx.user_id, None)
            return self._reply("There's nothing waiting for confirmation.", intent="confirm")
        self._pending.pop(ctx.user_id, None)
        if not accept:
            return self._reply("Cancelled.", intent="cancel")
        return await self._execute(ctx, p, channel)

    async def _route(self, ctx: AuthContext, text: str, channel: str) -> dict:
        t = text.lower().strip().rstrip("?.!")
        t = re.sub(r"^(hey |ok |okay )?jarvis[, ]*", "", t).strip()
        pending = self._pending.get(ctx.user_id)
        if pending and pending.expires > time.time():
            if YES.match(t):
                return await self.confirm(ctx, pending.id, True, channel)
            if NO.match(t):
                return await self.confirm(ctx, pending.id, False, channel)
        handlers = [
            (r"^(help|what can you do|commands)\b", self.i_help),
            (r"\b(release|resume|restart|re-?enable|unlock|turn off) (the )?(emergency|kill|trading)|\bresume trading\b", self.i_resume),
            (r"\b(emergency stop|kill switch|halt( all)? trading|stop( all)? trading|panic)\b", self.i_emergency),
            (r"\b(flatten|close (all|everything)|liquidate)\b", self.i_flatten),
            (r"\bapprove\b", self.i_approve),
            (r"\b(reject|decline|deny)\b", self.i_reject),
            (r"\b(pending|approvals?|waiting for)\b", self.i_pending),
            (r"\b(observe|supervised|hybrid|autonomous)\b.*\bmode\b|\b(switch|set|change|go) to (observe|supervised|hybrid|autonomous)\b", self.i_mode),
            (r"\b(pause|suspend)\b.*\bagent\b|\bpause the\b", self.i_pause_agent),
            (r"\b(resume|unpause|wake)\b.*\bagent\b", self.i_resume_agent),
            (r"\bbacktest\b", self.i_backtest),
            (r"\b(close|exit|sell (my|the))\b.*\b(position|trade|holding)\b|\bclose (my )?\w+\b", self.i_close_position),
            (r"\b(explain|why did|why is|why are|reason(ing)? for|justify)\b", self.i_explain),
            (r"\b(scan|run (the |an )?analysis|evaluate|look for (trades|opportunities)|analyse now|analyze now)\b", self.i_run_analysis),
            (r"\bagents?\b", self.i_agents),
            (r"\b(positions?|holdings?|holding|open trades)\b", self.i_positions),
            (r"\b(performance|how am i doing|win rate|sharpe|statistics|stats|profit factor)\b", self.i_performance),
            (r"\b(p ?(and|&|n) ?l|pnl|profit|loss|made|lost)\b", self.i_pnl),
            (r"\b(portfolio|balance|equity|account|buying power|cash|money)\b", self.i_portfolio),
            (r"\b(price|quote|trading at|how much is|worth)\b", self.i_price),
            (r"\b(analy[sz]e|analysis|outlook|think (about|of)|view on|technicals?|forecast)\b", self.i_analyze),
            (r"\b(news|headlines?|stories)\b", self.i_news),
            (r"\b(calendar|economic|events?|cpi|fomc|nfp|payrolls|data release)\b", self.i_calendar),
            (r"\b(market hours|market open|markets open|is the .*open|when does|sessions?|open now|closed)\b", self.i_hours),
            (r"\b(risk|exposure|limits?|drawdown)\b", self.i_risk),
            (r"\b(health|system|uptime|errors?|feeds?)\b", self.i_health),
            (r"\b(status|report|briefing|update me|going on|happening|summary|how are things)\b", self.i_status),
            (r"^(hi|hello|hey|good (morning|afternoon|evening)|yo)\b", self.i_greeting),
        ]
        for pattern, fn in handlers:
            if re.search(pattern, t):
                return await fn(ctx, t)
        if self.app.llm:
            return await self.llm_answer(ctx, text)
        return self._reply("I'm not sure how to help with that in offline mode. " + HELP, intent="unknown",
                           speak="I'm not sure about that one. Say help to hear what I can do.")

    # ------------------------------------------------------------------ utilities
    @staticmethod
    def _reply(text: str, intent: str, speak: str | None = None, data: dict | None = None,
               confirm: PendingAction | None = None, source: str = "deterministic") -> dict:
        out = {"text": text, "speak": speak or text, "intent": intent, "data": data or {}, "source": source}
        if confirm:
            out["confirm"] = {"id": confirm.id, "action": confirm.action, "description": confirm.description,
                              "expires_in": int(confirm.expires - time.time())}
        return out

    async def _store(self, user_id: int, role: str, text: str, intent: str | None, data: dict) -> None:
        async with self.app.sm() as s:
            s.add(VoiceMessage(user_id=user_id, role=role, text=text[:4000], intent=intent, data=data))
            await s.commit()

    async def history(self, user_id: int, limit: int = 50) -> list[dict]:
        async with self.app.sm() as s:
            rows = (await s.execute(select(VoiceMessage).where(VoiceMessage.user_id == user_id)
                                    .order_by(VoiceMessage.id.desc()).limit(limit))).scalars().all()
        return [{"id": r.id, "ts": r.ts.isoformat(), "role": r.role, "text": r.text, "intent": r.intent}
                for r in reversed(rows)]

    def _symbol(self, t: str):
        words = re.findall(r"[a-z0-9$/_\-]+", t.lower())
        for n in (3, 2, 1):
            for i in range(len(words) - n + 1):
                inst = self.app.registry.resolve(" ".join(words[i:i + n]).strip("$"))
                if inst:
                    return inst
        return None

    def _agent(self, t: str) -> str | None:
        for w in re.findall(r"[a-z&]+", t):
            if w in AGENT_WORDS:
                return AGENT_WORDS[w]
        if "p&l" in t or "p and l" in t:
            return "pnl"
        return None

    def _ask_confirm(self, ctx: AuthContext, action: str, args: dict, description: str, min_role: str) -> dict:
        if not role_at_least(ctx.role, min_role):
            return self._reply(f"Your role ({ctx.role}) can't {description.lower()}. A {min_role} must do that.",
                               intent=action)
        p = PendingAction(action=action, args=args, description=description, min_role=min_role)
        self._pending[ctx.user_id] = p
        return self._reply(f"{description}. Say “confirm” or tap Confirm within two minutes.", intent=action,
                           speak=f"{description}. Please confirm.", confirm=p)

    # ------------------------------------------------------------------ execution of confirmed actions
    async def _execute(self, ctx: AuthContext, p: PendingAction, channel: str) -> dict:
        app = self.app
        if not role_at_least(ctx.role, p.min_role):
            return self._reply("Not permitted for your role.", intent=p.action)
        actor = ctx.username
        a = p.args
        try:
            if p.action == "emergency_stop":
                r = await app.emergency.engage(actor, a.get("reason") or "voice command", flatten=bool(a.get("flatten")))
                return self._reply(f"Emergency stop engaged. {r['cancelled_orders']} resting orders cancelled"
                                   + (f", {len(r['closed'])} positions closed" if r.get("closed") else "") +
                                   ". Release it from the Command Center with your password.", intent=p.action)
            if p.action == "flatten_all":
                r = await app.bus.request("execution", "flatten", {"reason": f"voice: {actor}"}, sender=f"user:{actor}",
                                          timeout=120)
                await app.audit.record("user", actor, "positions.flatten", details={"channel": channel})
                return self._reply(f"Closed {len(r.get('closed', []))} positions and cancelled {r.get('cancelled', 0)} orders.",
                                   intent=p.action)
            if p.action in ("approve", "reject"):
                r = await app.approvals.decide(int(a["approval_id"]), p.action == "approve", actor, channel=channel)
                res = r["result"]
                if p.action == "reject":
                    return self._reply(f"Rejected approval #{a['approval_id']}.", intent=p.action)
                return self._reply(f"Approval #{a['approval_id']}: {'executed' if res.get('ok') else 'not executed'} — "
                                   f"{res.get('message', '')}", intent=p.action)
            if p.action == "set_mode":
                await app.settings.update("trading", {"mode": a["mode"]}, actor)
                await app.audit.record("user", actor, "settings.update", target="trading",
                                       details={"mode": a["mode"], "channel": channel})
                return self._reply(f"Trading mode is now {a['mode']}.", intent=p.action)
            if p.action in ("pause_agent", "resume_agent"):
                await app.supervisor.set_paused(a["agent"], p.action == "pause_agent")
                await app.audit.record("user", actor, f"agent.{'pause' if p.action == 'pause_agent' else 'resume'}",
                                       target=a["agent"], details={"channel": channel})
                return self._reply(f"{app.supervisor.get(a['agent']).title} {'paused' if p.action == 'pause_agent' else 'resumed'}.",
                                   intent=p.action)
            if p.action == "close_position":
                r = await app.bus.request("execution", "close", {"symbol": a["symbol"], "reason": "close"},
                                          sender=f"user:{actor}", timeout=60)
                await app.audit.record("user", actor, "position.close", target=a["symbol"], details={"channel": channel})
                return self._reply(f"Close {a['symbol']}: {r.get('status')} {r.get('message', '')}".strip(), intent=p.action)
            if p.action == "run_analysis":
                r = await app.bus.request("orchestrator", "evaluate_now", {"symbol": a.get("symbol")},
                                          sender=f"user:{actor}", timeout=180)
                ds = r.get("decisions", [])
                txt = "; ".join(f"{d['symbol']}: {d['action']} ({d['status']})" for d in ds) or "nothing evaluated"
                return self._reply(f"Analysis complete — {txt}.", intent=p.action, data={"decisions": ds})
            if p.action == "run_backtest":
                bid = await create_backtest(app, actor, a["symbol"], a["strategy"], a.get("timeframe"), a.get("days", 90))
                return self._reply(f"Backtest #{bid} queued: {a['strategy']} on {a['symbol']}. I'll notify you when it's done.",
                                   intent=p.action, data={"backtest_id": bid})
        except ApprovalError as e:
            return self._reply(f"Couldn't do that: {e}.", intent=p.action)
        except Exception as e:
            return self._reply(f"That failed: {type(e).__name__}: {e}", intent=p.action)
        return self._reply("Unknown action.", intent=p.action)

    # ------------------------------------------------------------------ intents
    async def i_greeting(self, ctx, t):
        s = await self.app.portfolio.summary()
        return self._reply(f"Hello {ctx.username}. Equity is {_money(s['equity'])}, {s['open_positions']} open positions, "
                           f"mode {self.app.settings.trading.mode}. How can I help?", intent="greeting")

    async def i_help(self, ctx, t):
        return self._reply(HELP, intent="help")

    async def i_status(self, ctx, t):
        b = await self.app.bus.request("orchestrator", "briefing", {}, sender=f"user:{ctx.username}", timeout=60)
        text = b.get("narrated") or b["text"]
        return self._reply(text, intent="status", data=b, source="llm" if b.get("narrated") else "deterministic")

    async def i_portfolio(self, ctx, t):
        s = await self.app.portfolio.summary()
        txt = (f"Equity {_money(s['equity'])}, cash {_money(s['cash'])}, buying power {_money(s['buying_power'])}. "
               f"Unrealised {_money(s['unrealized_pnl'])}, realised {_money(s['realized_pnl'])}. "
               f"Gross exposure {s['gross_exposure_pct']:.1f}% across {s['open_positions']} positions.")
        return self._reply(txt, intent="portfolio", data={k: v for k, v in s.items() if k != "accounts"})

    async def i_pnl(self, ctx, t):
        s = await self.app.portfolio.summary()
        total = s.get("total_pnl")
        txt = (f"Today {_money(s['day_pnl'])} ({s['day_pnl_pct']:+.2f}%). "
               + (f"Since inception {_money(total)} ({s['total_return_pct']:+.2f}%). " if total is not None else "")
               + f"Open positions are {_money(s['unrealized_pnl'])} unrealised; drawdown {s['drawdown_pct']:.2f}% from peak.")
        return self._reply(txt, intent="pnl")

    async def i_positions(self, ctx, t):
        ps = await self.app.router.positions()
        if not ps:
            return self._reply("No open positions.", intent="positions")
        parts = [f"{'long' if p.qty > 0 else 'short'} {abs(p.qty):g} {p.symbol} from {fmt_price(p.avg_price)}, "
                 f"{'up' if (p.unrealized_pnl or 0) >= 0 else 'down'} {_money(abs(p.unrealized_pnl or 0))}" for p in ps]
        return self._reply(f"{len(ps)} open: " + "; ".join(parts) + ".", intent="positions",
                           data={"positions": [p.to_dict() for p in ps]})

    async def i_performance(self, ctx, t):
        days = 30 if "month" in t else 7 if "week" in t else None
        perf = await self.app.portfolio.performance(days)
        ts = perf["trade_stats"]
        if not ts.get("trades"):
            return self._reply("No closed trades yet, so there are no performance statistics to report.", intent="performance")
        eq = perf.get("equity_stats", {})
        txt = (f"{ts['trades']} closed trades{' in the last ' + str(days) + ' days' if days else ''}: win rate "
               f"{ts['win_rate'] * 100:.0f}%, profit factor {ts['profit_factor'] if ts['profit_factor'] is None else round(ts['profit_factor'], 2)}, "
               f"expectancy {_money(ts['expectancy'])} per trade. ")
        if eq.get("max_drawdown_pct") is not None:
            txt += f"Max drawdown {eq['max_drawdown_pct']:.2f}%" + (f", Sharpe {eq['sharpe']:.2f}" if eq.get("sharpe") else "") + "."
        if ts["trades"] < 30:
            txt += f" With only {ts['trades']} trades these figures are not statistically reliable yet."
        return self._reply(txt, intent="performance", data=perf)

    async def i_price(self, ctx, t):
        inst = self._symbol(t)
        if inst is None:
            return self._reply("Which instrument? For example: price of bitcoin.", intent="price")
        q = self.app.market.quote(inst.symbol)
        if q is None:
            return self._reply(f"I don't have a live price for {inst.name} right now.", intent="price")
        row = next((r for r in (self.app.supervisor.get("research").memory.get("scan") or {}).get("rows", [])
                    if r["symbol"] == inst.symbol), None)
        ch = f", {row['change_24h']:+.2f}% over 24 hours" if row and row.get("change_24h") is not None else ""
        return self._reply(f"{inst.name} is {fmt_price(q.mid)} (bid {fmt_price(q.bid)}, ask {fmt_price(q.ask)}) on {q.source}{ch}.",
                           intent="price", data={"quote": q.to_dict()})

    async def i_analyze(self, ctx, t):
        inst = self._symbol(t)
        if inst is None:
            return self._reply("Which instrument should I analyse?", intent="analyze")
        r = await self.app.bus.request("technical", "analyze", {"symbol": inst.symbol}, sender=f"user:{ctx.username}",
                                       timeout=30)
        n = await self.app.bus.request("news", "analyze", {"symbol": inst.symbol}, sender=f"user:{ctx.username}", timeout=30)
        s = await self.app.bus.request("sentiment", "analyze", {"symbol": inst.symbol}, sender=f"user:{ctx.username}",
                                       timeout=30)
        f = await self.app.bus.request("fundamental", "analyze", {"symbol": inst.symbol}, sender=f"user:{ctx.username}",
                                       timeout=30)
        txt = (f"{inst.name}. Technical: {r.get('summary')}. News: {n.get('summary')}. Sentiment: {s.get('summary')}. "
               f"Fundamentals: {f.get('summary', 'n/a')}.")
        return self._reply(txt, intent="analyze", speak=f"{inst.name}: technical picture {r.get('stance', 'unclear')}, "
                           f"score {r.get('score', 0):+.2f}. News {n.get('summary')}.",
                           data={"technical": r, "news": n, "sentiment": s, "fundamental": f})

    async def i_news(self, ctx, t):
        inst = self._symbol(t)
        items = await self.app.news.recent(inst.symbol if inst else None, hours=24, limit=5)
        if not items:
            return self._reply("No news in the last 24 hours" + (f" for {inst.name}." if inst else "."), intent="news")
        txt = " | ".join(f"{i.title} ({i.source}, tone {i.sentiment:+.2f})" for i in items)
        return self._reply(("Latest on " + inst.name + ": " if inst else "Latest headlines: ") + txt, intent="news",
                           speak="Here are the latest headlines. " + ". ".join(i.title for i in items[:3]),
                           data={"items": [news_to_dict(i) for i in items]})

    async def i_calendar(self, ctx, t):
        ev = self.app.econ.upcoming(hours=72, min_impact="Medium")
        if not ev:
            return self._reply("No medium or high impact economic events in the next three days on this week's calendar.",
                               intent="calendar")
        txt = "; ".join(f"{e.impact} {e.currency} {e.title} at {e.time.strftime('%a %H:%M')} UTC" for e in ev[:6])
        return self._reply("Upcoming: " + txt + ".", intent="calendar", data={"events": [e.to_dict() for e in ev]})

    async def i_hours(self, ctx, t):
        now = utcnow()
        cal = self.app.market_calendar
        parts = []
        for c, name in (("nyse", "NYSE"), ("fx", "FX"), ("metal", "Gold and silver"), ("crypto", "Crypto")):
            st = cal.status(c, now)
            when = f", next open {st.opens_at.strftime('%a %H:%M')} UTC" if (not st.is_open and st.opens_at) else \
                f", closes {st.closes_at.strftime('%a %H:%M')} UTC" if st.closes_at else ""
            parts.append(f"{name} {'open' if st.is_open else 'closed'} ({st.reason}{when})")
        return self._reply("; ".join(parts) + ".", intent="hours")

    async def i_agents(self, ctx, t):
        name = self._agent(t)
        if name:
            a = self.app.supervisor.get(name)
            st = a.status_dict()
            txt = (f"{a.title} is {st['status']}. Last activity: {a.last_activity or 'none yet'}. "
                   f"{st['run_count']} cycles, {st['handled']} messages handled, {st['error_count']} errors.")
            return self._reply(txt, intent="agent_status", data=st)
        sts = self.app.supervisor.statuses()
        bad = [s for s in sts if s["status"] in ("error", "paused")]
        txt = f"All {len(sts)} agents report in. " + (
            "Attention: " + ", ".join(f"{self.app.supervisor.get(s['name']).title} {s['status']}" for s in bad)
            if bad else "None are in error or paused.")
        return self._reply(txt, intent="agents", data={"agents": sts})

    async def i_risk(self, ctx, t):
        r = await self.app.bus.request("risk", "status", {}, sender=f"user:{ctx.username}", timeout=20)
        txt = (f"Drawdown {r['drawdown_pct']:.2f}% of a {r['max_drawdown_pct']}% limit; today {r['day_pnl_pct']:+.2f}% "
               f"against a {r['daily_loss_limit_pct']}% daily loss limit; exposure {r['gross_exposure_pct']:.1f}% of "
               f"{r['max_gross_exposure_pct']}%; {r['open_positions']} of {r['max_open_positions']} positions; risk per "
               f"trade {r['risk_per_trade_pct']}%." + (" Emergency stop is ENGAGED." if r["emergency"]["engaged"] else "")
               + (" New entries are halted for today." if r["halted_today"] else ""))
        return self._reply(txt, intent="risk", data=r)

    async def i_health(self, ctx, t):
        h = self.app.last_health or {}
        if not h:
            return self._reply("The monitor hasn't completed its first health check yet.", intent="health")
        issues = h.get("issues", [])
        txt = f"System {h['status']}." + (" " + "; ".join(f"{i['component']}: {i['message']}" for i in issues[:4])
                                          if issues else " All components healthy.")
        return self._reply(txt, intent="health", data=h)

    async def i_pending(self, ctx, t):
        items = await self.app.approvals.list("pending")
        if not items:
            return self._reply("Nothing is waiting for your approval.", intent="pending")
        txt = "; ".join(f"#{a['id']} {a['summary'].get('title')} (confidence {a['summary'].get('confidence', 0):.2f}, "
                        f"risk {_money(a['summary'].get('risk_amount'))})" for a in items[:5])
        return self._reply(f"{len(items)} pending: {txt}. Say approve or reject followed by the number.",
                           intent="pending", data={"approvals": items})

    async def _approval_target(self, t: str) -> int | None:
        m = re.search(r"#?\b(\d+)\b", t)
        if m:
            return int(m.group(1))
        items = await self.app.approvals.list("pending")
        return items[0]["id"] if len(items) == 1 else None

    async def i_approve(self, ctx, t):
        aid = await self._approval_target(t)
        if aid is None:
            return await self.i_pending(ctx, t)
        a = await self.app.approvals.get(aid)
        if a is None or a["status"] != "pending":
            return self._reply(f"Approval #{aid} isn't pending.", intent="approve")
        return self._ask_confirm(ctx, "approve", {"approval_id": aid},
                                 f"Approve #{aid}: {a['summary'].get('title')} with risk {_money(a['summary'].get('risk_amount'))}",
                                 "trader")

    async def i_reject(self, ctx, t):
        aid = await self._approval_target(t)
        if aid is None:
            return await self.i_pending(ctx, t)
        return self._ask_confirm(ctx, "reject", {"approval_id": aid}, f"Reject approval #{aid}", "trader")

    async def i_emergency(self, ctx, t):
        flatten = bool(re.search(r"\b(flatten|close|liquidate|everything)\b", t))
        return self._ask_confirm(ctx, "emergency_stop", {"flatten": flatten, "reason": f"voice command: {t[:80]}"},
                                 "Engage the emergency stop" + (" and close all positions" if flatten else ""), "trader")

    async def i_resume(self, ctx, t):
        return self._reply("For safety, the emergency stop can only be released in the Command Center after re-entering "
                           "your password.", intent="resume_trading")

    async def i_flatten(self, ctx, t):
        return self._ask_confirm(ctx, "flatten_all", {}, "Close every open position at market", "trader")

    async def i_mode(self, ctx, t):
        mode = next((m for m in MODES if m in t), None)
        if mode is None:
            return self._reply(f"Current mode is {self.app.settings.trading.mode}. Options: {', '.join(MODES)}.",
                               intent="mode")
        return self._ask_confirm(ctx, "set_mode", {"mode": mode}, f"Switch trading mode to {mode}", "admin")

    async def i_pause_agent(self, ctx, t):
        name = self._agent(t)
        if not name:
            return self._reply("Which agent should I pause?", intent="pause_agent")
        return self._ask_confirm(ctx, "pause_agent", {"agent": name}, f"Pause the {self.app.supervisor.get(name).title}",
                                 "admin")

    async def i_resume_agent(self, ctx, t):
        name = self._agent(t)
        if not name:
            return self._reply("Which agent should I resume?", intent="resume_agent")
        return self._ask_confirm(ctx, "resume_agent", {"agent": name}, f"Resume the {self.app.supervisor.get(name).title}",
                                 "admin")

    async def i_close_position(self, ctx, t):
        inst = self._symbol(t)
        if inst is None:
            return self._reply("Which position should I close?", intent="close_position")
        held = {p.symbol: p for p in await self.app.router.positions()}
        if inst.symbol not in held:
            return self._reply(f"There's no open {inst.name} position.", intent="close_position")
        p = held[inst.symbol]
        return self._ask_confirm(ctx, "close_position", {"symbol": inst.symbol},
                                 f"Close the {'long' if p.qty > 0 else 'short'} {abs(p.qty):g} {inst.symbol} position "
                                 f"(unrealised {_money(p.unrealized_pnl)})", "trader")

    async def i_run_analysis(self, ctx, t):
        inst = self._symbol(t)
        return self._ask_confirm(ctx, "run_analysis", {"symbol": inst.symbol if inst else None},
                                 f"Run a full agent evaluation {'of ' + inst.symbol if inst else 'of the top candidates'} now",
                                 "trader")

    async def i_backtest(self, ctx, t):
        inst = self._symbol(t)
        strat = next((STRATEGY_WORDS[w] for w in re.findall(r"[a-z]+", t) if w in STRATEGY_WORDS), None)
        if inst is None or strat is None:
            return self._reply("Tell me the strategy and instrument, for example: backtest EMA trend on bitcoin. "
                               "Strategies: EMA trend, RSI reversion, Donchian breakout, MACD momentum, ensemble.",
                               intent="backtest")
        m = re.search(r"(\d+)\s*(day|d\b)", t)
        days = int(m.group(1)) if m else 90
        return self._ask_confirm(ctx, "run_backtest", {"symbol": inst.symbol, "strategy": strat, "days": days},
                                 f"Backtest {strat.replace('_', ' ')} on {inst.symbol} over {days} days", "trader")

    async def i_explain(self, ctx, t):
        m = re.search(r"\b(decision|trade|order)\s*#?\s*(\d+)", t)
        inst = self._symbol(t)
        async with self.app.sm() as s:
            q = select(Decision).order_by(Decision.id.desc()).limit(1)
            if m:
                q = select(Decision).where(Decision.id == int(m.group(2)))
            else:
                q = q.where(Decision.status != "hold")
                if inst:
                    q = q.where(Decision.symbol == inst.symbol)
            d = (await s.execute(q)).scalar()
        if d is None:
            if inst:
                async with self.app.sm() as s:
                    d = (await s.execute(select(Decision).where(Decision.symbol == inst.symbol)
                                         .order_by(Decision.id.desc()).limit(1))).scalar()
            if d is None:
                return self._reply("I couldn't find a matching decision yet.", intent="explain")
        dd = decision_to_dict(d)
        if d.narrative:
            return self._reply(d.narrative, intent="explain", data={"decision": dd}, source="llm")
        if self.app.llm:
            try:
                text = await self.app.llm.narrate_decision(dd)
                if text:
                    return self._reply(text, intent="explain", data={"decision": dd}, source="llm")
            except Exception:
                pass
        first = d.rationale.split("\n")[0] if d.rationale else f"{d.action} {d.symbol} → {d.status}"
        return self._reply(f"Decision #{d.id} ({d.status}): " + d.rationale.replace("\n", " "), intent="explain",
                           speak=f"Decision {d.id}: {first}", data={"decision": dd})

    # ------------------------------------------------------------------ LLM conversation
    TOOLS = [
        {"name": "get_portfolio", "description": "Account equity, cash, P&L, drawdown, exposure and open positions.",
         "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {"name": "get_agents", "description": "Status and latest activity of the 15 agents, or one agent by name.",
         "input_schema": {"type": "object", "properties": {"agent": {"type": "string", "description": "agent id, e.g. risk"}},
                          "additionalProperties": False}},
        {"name": "get_decisions", "description": "Recent decision records (most recent first), optionally for one symbol.",
         "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}, "limit": {"type": "integer"},
                                                           "include_holds": {"type": "boolean"}},
                          "additionalProperties": False}},
        {"name": "get_decision", "description": "Full decision record with every agent report, risk checks and rationale.",
         "input_schema": {"type": "object", "properties": {"decision_id": {"type": "integer"}},
                          "required": ["decision_id"], "additionalProperties": False}},
        {"name": "get_market", "description": "Live quote, technical snapshot and research row for one instrument.",
         "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"],
                          "additionalProperties": False}},
        {"name": "get_news", "description": "Recent news items with sentiment/impact, optionally for one symbol.",
         "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}, "limit": {"type": "integer"}},
                          "additionalProperties": False}},
        {"name": "get_calendar", "description": "Upcoming economic events and market session status.",
         "input_schema": {"type": "object", "properties": {"hours": {"type": "integer"}}, "additionalProperties": False}},
        {"name": "get_performance", "description": "Trade statistics, equity statistics, attribution, Monte Carlo.",
         "input_schema": {"type": "object", "properties": {"days": {"type": "integer"}}, "additionalProperties": False}},
        {"name": "get_risk", "description": "Risk limits, their current usage and emergency-stop state.",
         "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {"name": "get_approvals", "description": "Pending approval requests.",
         "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {"name": "get_health", "description": "System health from the monitoring agent.",
         "input_schema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {"name": "propose_action",
         "description": "Propose an action for the OWNER to confirm. Nothing happens until they say confirm. Use only "
                        "when the user explicitly asks for the action.",
         "input_schema": {"type": "object", "properties": {
             "action": {"type": "string", "enum": ["emergency_stop", "flatten_all", "approve", "reject", "set_mode",
                                                   "pause_agent", "resume_agent", "close_position", "run_analysis",
                                                   "run_backtest"]},
             "approval_id": {"type": "integer"}, "mode": {"type": "string", "enum": list(MODES)},
             "agent": {"type": "string"}, "symbol": {"type": "string"}, "strategy": {"type": "string"},
             "days": {"type": "integer"}, "flatten": {"type": "boolean"}},
             "required": ["action"], "additionalProperties": False}},
    ]

    def _system_prompt(self, ctx: AuthContext) -> str:
        return (
            "You are JARVIS, the voice of a multi-agent PAPER-TRADING command centre (no real money; broker sandboxes "
            "only). You speak with the owner on their phone or desktop. Answer concisely (usually 1-4 sentences, "
            "suitable for text-to-speech), using the tools to look up live facts — never invent prices, positions or "
            "results. When numbers matter, quote them from tool output. Trading decisions are made by deterministic "
            "agents and a rule-based risk engine; you explain them, you do not override them. If the owner asks you to "
            "do something that changes the system, call propose_action; it will be shown to them for confirmation. "
            "You cannot release the emergency stop — that requires their password in the Command Center. "
            f"The user is '{ctx.username}' with role '{ctx.role}'. Current UTC time {utcnow().isoformat(timespec='minutes')}.")

    async def _tool(self, ctx: AuthContext, name: str, args: dict) -> dict:
        app = self.app
        if name == "get_portfolio":
            s = await app.portfolio.summary()
            return {k: v for k, v in s.items() if k != "accounts"}
        if name == "get_agents":
            if args.get("agent"):
                a = app.supervisor.get(AGENT_WORDS.get(args["agent"].lower(), args["agent"].lower()))
                return {**a.profile(), **a.status_dict()}
            return {"agents": app.supervisor.statuses()}
        if name == "get_decisions":
            async with app.sm() as s:
                q = select(Decision).order_by(Decision.id.desc()).limit(min(int(args.get("limit") or 10), 30))
                if args.get("symbol"):
                    inst = app.registry.resolve(args["symbol"])
                    q = q.where(Decision.symbol == (inst.symbol if inst else args["symbol"].upper()))
                if not args.get("include_holds"):
                    q = q.where(Decision.status != "hold")
                rows = (await s.execute(q)).scalars().all()
            return {"decisions": [{k: v for k, v in decision_to_dict(d).items() if k not in ("reports", "signal")}
                                  for d in rows]}
        if name == "get_decision":
            async with app.sm() as s:
                d = await s.get(Decision, int(args["decision_id"]))
            return decision_to_dict(d) if d else {"error": "no such decision"}
        if name == "get_market":
            inst = app.registry.resolve(args["symbol"])
            if inst is None:
                return {"error": f"unknown instrument {args['symbol']}"}
            q = app.market.quote(inst.symbol)
            tech = (app.supervisor.get("technical").memory.get("latest") or {}).get(inst.symbol)
            row = next((r for r in (app.supervisor.get("research").memory.get("scan") or {}).get("rows", [])
                        if r["symbol"] == inst.symbol), None)
            return {"instrument": inst.to_dict(), "quote": q.to_dict() if q else None, "technical": tech, "research": row}
        if name == "get_news":
            inst = app.registry.resolve(args["symbol"]) if args.get("symbol") else None
            items = await app.news.recent(inst.symbol if inst else None, hours=48, limit=min(int(args.get("limit") or 8), 20))
            return {"items": [news_to_dict(i) for i in items]}
        if name == "get_calendar":
            return await app.bus.request("clock", "schedule", {"hours": args.get("hours") or 48, "min_impact": "Medium"},
                                         sender="assistant", timeout=20)
        if name == "get_performance":
            return await app.portfolio.performance(args.get("days"))
        if name == "get_risk":
            return await app.bus.request("risk", "status", {}, sender="assistant", timeout=20)
        if name == "get_approvals":
            return {"approvals": await app.approvals.list("pending")}
        if name == "get_health":
            return app.last_health or {}
        if name == "propose_action":
            return self._proposal_from_tool(ctx, args)
        return {"error": f"unknown tool {name}"}

    def _proposal_from_tool(self, ctx: AuthContext, a: dict) -> dict:
        act = a.get("action")
        roles = {"emergency_stop": "trader", "flatten_all": "trader", "approve": "trader", "reject": "trader",
                 "set_mode": "admin", "pause_agent": "admin", "resume_agent": "admin", "close_position": "trader",
                 "run_analysis": "trader", "run_backtest": "trader"}
        if act not in roles:
            return {"error": "unsupported action"}
        args: dict = {}
        if act in ("approve", "reject"):
            if not a.get("approval_id"):
                return {"error": "approval_id required"}
            args["approval_id"] = int(a["approval_id"])
            desc = f"{act.capitalize()} approval #{args['approval_id']}"
        elif act == "set_mode":
            if a.get("mode") not in MODES:
                return {"error": "mode required"}
            args["mode"], desc = a["mode"], f"Switch trading mode to {a['mode']}"
        elif act in ("pause_agent", "resume_agent"):
            name = AGENT_WORDS.get((a.get("agent") or "").lower(), (a.get("agent") or "").lower())
            if name not in self.app.supervisor.agents:
                return {"error": "unknown agent"}
            args["agent"], desc = name, f"{'Pause' if act == 'pause_agent' else 'Resume'} the {self.app.supervisor.get(name).title}"
        elif act in ("close_position", "run_backtest", "run_analysis"):
            inst = self.app.registry.resolve(a.get("symbol") or "") if a.get("symbol") else None
            if act != "run_analysis" and inst is None:
                return {"error": "symbol required"}
            args["symbol"] = inst.symbol if inst else None
            if act == "run_backtest":
                strat = STRATEGY_WORDS.get((a.get("strategy") or "").split("_")[0].lower(), a.get("strategy"))
                if strat not in S.FUNCS and strat != "ensemble":
                    return {"error": "unknown strategy"}
                args.update(strategy=strat, days=int(a.get("days") or 90))
                desc = f"Backtest {strat} on {args['symbol']} over {args['days']} days"
            elif act == "close_position":
                desc = f"Close the {args['symbol']} position"
            else:
                desc = f"Run a full agent evaluation{' of ' + args['symbol'] if args['symbol'] else ''} now"
        elif act == "emergency_stop":
            args = {"flatten": bool(a.get("flatten")), "reason": "voice assistant request"}
            desc = "Engage the emergency stop" + (" and close all positions" if args["flatten"] else "")
        else:
            desc = "Close every open position at market"
        if not role_at_least(ctx.role, roles[act]):
            return {"error": f"role {ctx.role} cannot perform {act}"}
        p = PendingAction(action=act, args=args, description=desc, min_role=roles[act])
        self._pending[ctx.user_id] = p
        return {"status": "awaiting owner confirmation", "description": desc, "confirmation_id": p.id}

    async def llm_answer(self, ctx: AuthContext, text: str) -> dict:
        hist = await self.history(ctx.user_id, limit=12)
        history = []
        for h in hist[:-1]:   # the current user message was already stored
            role = "assistant" if h["role"] == "assistant" else "user"
            if history and history[-1]["role"] == role:
                history[-1]["content"] += "\n" + h["text"]
            else:
                history.append({"role": role, "content": h["text"]})
        while history and history[0]["role"] != "user":
            history.pop(0)
        if history and history[-1]["role"] == "user":
            history.pop()
        try:
            out = await self.app.llm.converse(self._system_prompt(ctx), history, text, self.TOOLS,
                                              lambda n, a: self._tool(ctx, n, a))
        except Exception as e:
            return self._reply(f"The language model is unavailable ({e}). {HELP}", intent="llm_error")
        pending = self._pending.get(ctx.user_id)
        confirm = pending if pending and any(c["tool"] == "propose_action" and not c.get("error")
                                             for c in out["tool_calls"]) else None
        reply = self._reply(out["text"] or "Done.", intent="llm", source="llm", confirm=confirm,
                            data={"tool_calls": out["tool_calls"]})
        return reply


async def create_backtest(app, actor: str, symbol: str, strategy: str, timeframe: str | None, days: int,
                          params: dict | None = None, initial_capital: float | None = None) -> int:
    inst = app.registry.get(symbol)
    if strategy not in S.FUNCS and strategy != "ensemble":
        raise ValueError(f"unknown strategy {strategy}")
    tf = timeframe or app.settings.trading.timeframe
    days = max(7, min(int(days), 730))
    end = utcnow()
    start = end - timedelta(days=days)
    async with app.sm() as s:
        b = Backtest(requested_by=actor, symbol=inst.symbol, timeframe=tf, strategy=strategy,
                     params={"params": params or {}, "initial_capital": initial_capital, "days": days},
                     start_ts=int(start.timestamp()), end_ts=int(end.timestamp()), status="queued")
        s.add(b)
        await s.commit()
        await s.refresh(b)
    await app.bus.request("backtest", "run", {"backtest_id": b.id}, sender=f"user:{actor}", timeout=20)
    await app.audit.record("user", actor, "backtest.create", target=inst.symbol,
                           details={"id": b.id, "strategy": strategy, "timeframe": tf, "days": days})
    return b.id
