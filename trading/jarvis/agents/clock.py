from __future__ import annotations

from jarvis.agents.base import Agent
from jarvis.market.calendar import fx_sessions
from jarvis.timeutil import utcnow

CAL_NAMES = {"crypto": "Crypto", "fx": "FX market", "metal": "Metals market", "nyse": "NYSE"}


class MarketClockAgent(Agent):
    name = "clock"
    title = "Market Clock Agent"
    role = "Keeps time for every market: sessions, holidays, early closes and the economic calendar."
    responsibilities = [
        "Compute open/closed status for crypto (24/7), FX (24/5), metals (with daily break) and NYSE (holidays, early closes)",
        "Announce session opens/closes and track the four FX trading centres",
        "Refresh the economic calendar hourly and warn 30 minutes before high-impact releases",
        "Answer 'is this instrument tradable now?' including news-blackout windows for the Risk agent",
    ]
    inputs = ["exchange calendars (rule-based)", "Forex Factory weekly calendar"]
    outputs = ["clock.session_change", "calendar.alert", "tradable verdicts"]
    interval = 15.0
    color = "#f59e0b"
    icon = "clock"

    async def setup(self) -> None:
        await self.app.econ.load_cached()

    async def run_cycle(self) -> None:
        now = utcnow()
        cal = self.app.market_calendar
        statuses = {c: cal.status(c, now).to_dict() for c in CAL_NAMES}
        prev = self.memory.get("sessions") or {}
        changed = False
        for c, st in statuses.items():
            old = prev.get(c)
            if old is None or old.get("is_open") != st["is_open"] or old.get("reason") != st["reason"]:
                changed = True
                if old is not None and old.get("is_open") != st["is_open"]:
                    msg = f"{CAL_NAMES[c]} {'opened' if st['is_open'] else 'closed'} — {st['reason']}"
                    self.log(msg, level="decision", data=st)
                    await self.publish("clock.session_change", {"calendar": c, **st})
                    await self.app.notifier.notify(msg, "Session change detected by the Market Clock agent.",
                                                   category="market", severity="info",
                                                   dedup_key=f"session:{c}:{st['is_open']}", dedup_seconds=600)
        if changed:
            await self.memory.set("sessions", statuses)
        if await self.app.econ.refresh():
            self.log(f"economic calendar refreshed: {len(self.app.econ.events)} events this week")
        elif self.app.econ.last_error:
            self.metrics["calendar_error"] = self.app.econ.last_error
        alerted = set(self.memory.get("alerted", []))
        new_alert = False
        for e in self.app.econ.upcoming(hours=1, min_impact="High", now=now):
            mins = (e.time - now).total_seconds() / 60
            key = f"{e.currency}|{e.title}|{e.time.isoformat()}"
            if 0 <= mins <= 30 and key not in alerted:
                alerted.add(key)
                new_alert = True
                text = f"High-impact {e.currency} release in {int(mins)} min: {e.title}"
                self.log(text, level="warning", data=e.to_dict())
                await self.publish("calendar.alert", e.to_dict())
                await self.app.notifier.notify(text, f"Forecast {e.forecast or 'n/a'}, previous {e.previous or 'n/a'}. "
                                               f"New entries on affected instruments are blocked ±"
                                               f"{self.app.settings.risk.news_blackout_minutes} min.",
                                               category="market", severity="warning", data={"url": "/news"})
        if new_alert:
            await self.memory.set("alerted", sorted(alerted)[-200:])
        upcoming = [e.to_dict() for e in self.app.econ.upcoming(hours=72, min_impact="Medium", now=now)[:8]]
        self.metrics.update(events=len(self.app.econ.events), nyse_open=statuses["nyse"]["is_open"])
        self.app.hub.broadcast("clock", {"sessions": statuses, "fx_sessions": fx_sessions(now), "next_events": upcoming,
                                         "server_time": now.isoformat()}, key="clock")

    async def on_tradable(self, payload: dict, msg) -> dict:
        inst = self.app.registry.get(payload["symbol"])
        now = utcnow()
        st = self.app.market_calendar.status(inst.calendar, now)
        ev = self.app.econ.blackout(inst, self.app.settings.risk.news_blackout_minutes, now)
        return {"symbol": inst.symbol, "open": st.is_open, "reason": st.reason, "session": st.to_dict(),
                "blackout": ev.to_dict() if ev else None}

    async def on_schedule(self, payload: dict, msg) -> dict:
        now = utcnow()
        return {"sessions": {c: self.app.market_calendar.status(c, now).to_dict() for c in CAL_NAMES},
                "fx_sessions": fx_sessions(now),
                "events": [e.to_dict() for e in self.app.econ.upcoming(hours=float(payload.get("hours", 48)),
                                                                        min_impact=payload.get("min_impact", "Low"),
                                                                        now=now)]}
