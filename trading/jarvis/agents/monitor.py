from __future__ import annotations

import asyncio
import os
import shutil
import time
from datetime import timedelta

import psutil
from sqlalchemy import delete, text

from jarvis.agents.base import Agent
from jarvis.db.models import AgentLog, AgentMessage, CandleRow, Decision, EquitySnapshot, Notification
from jarvis.timeutil import utcnow


class SystemMonitoringAgent(Agent):
    name = "monitor"
    title = "System Monitoring Agent"
    role = "Watches the whole platform, heals what it can and raises the alarm for what it can't."
    responsibilities = [
        "Check every agent's heartbeat and error rate; restart hung or crash-looping agents automatically",
        "Watch market-data feeds and price staleness; report fallback-provider use",
        "Measure database latency, event-loop lag, CPU, memory and disk",
        "Track broker sandbox connectivity, push delivery, the language-model link and the runner lease",
        "Housekeeping: prune old logs, messages, hold decisions and fine-grained candles",
    ]
    inputs = ["agent heartbeats", "feed status", "process metrics", "database"]
    outputs = ["system.health", "recovery actions", "alerts"]
    interval = 10.0
    initial_delay = 15.0
    color = "#94a3b8"
    icon = "activity"

    def __init__(self, app):
        super().__init__(app)
        self._proc = psutil.Process(os.getpid())
        self._proc.cpu_percent(None)
        self._last_housekeeping = 0.0
        self._last_status = "ok"
        self._restart_times: dict[str, list[float]] = {}

    async def _loop_lag(self) -> float:
        t0 = time.perf_counter()
        await asyncio.sleep(0)
        return (time.perf_counter() - t0) * 1000

    async def run_cycle(self) -> None:
        app = self.app
        now = time.time()
        issues: list[dict] = []
        # ---- agents
        agents = []
        for a in app.supervisor.agents.values():
            if a is self:
                continue
            st = a.status_dict()
            limit = max(90.0, (a.interval or 0) * 3 + 60) if a.interval else 90.0
            stale = a.last_heartbeat is not None and now - a.last_heartbeat > limit and not a.paused
            looping = a.consecutive_errors >= 5
            if stale or looping:
                recent = [t for t in self._restart_times.get(a.name, []) if now - t < 3600]
                if len(recent) < 5:
                    recent.append(now)
                    self._restart_times[a.name] = recent
                    why = f"heartbeat {now - a.last_heartbeat:.0f}s old" if stale else f"{a.consecutive_errors} consecutive errors"
                    self.log(f"auto-recovery: restarting {a.title} ({why})", level="decision")
                    await app.supervisor.restart(a.name, reason=f"monitor: {why}")
                    await app.audit.record("agent", self.name, "agent.auto_restart", target=a.name, details={"why": why})
                    issues.append({"severity": "warning", "component": a.name, "message": f"restarted: {why}"})
                else:
                    issues.append({"severity": "critical", "component": a.name,
                                   "message": "keeps failing after 5 restarts in an hour — needs attention"})
            elif a.status == "error":
                issues.append({"severity": "warning", "component": a.name, "message": a.last_error or "errors"})
            agents.append({"name": a.name, "status": st["status"], "heartbeat_age": st["heartbeat_age"],
                           "errors": a.error_count})
        # ---- market data
        feeds = app.market.feed_status()
        ages = {s: app.market.quote_age(s) for s in app.market.symbols}
        stale_syms = [s for s, ag in ages.items() if ag is None or ag > app.settings.risk.stale_data_seconds]
        if app.market.live and app.market.symbols and len(stale_syms) == len(app.market.symbols) and \
                now - (app.started_at or now) > 60:
            issues.append({"severity": "critical", "component": "market-data", "message": "all prices are stale"})
        elif stale_syms and now - (app.started_at or now) > 60:
            issues.append({"severity": "warning", "component": "market-data",
                           "message": f"stale prices: {', '.join(stale_syms[:6])}"})
        for sym, why in app.market.degraded.items():
            issues.append({"severity": "warning", "component": "market-data", "message": f"{sym}: {why}"})
        # ---- database
        t0 = time.perf_counter()
        try:
            async with app.sm() as s:
                await s.execute(text("SELECT 1"))
            db_ms = (time.perf_counter() - t0) * 1000
            if db_ms > 500:
                issues.append({"severity": "warning", "component": "database", "message": f"slow: {db_ms:.0f} ms"})
        except Exception as e:
            db_ms = None
            issues.append({"severity": "critical", "component": "database", "message": str(e)[:200]})
        if app.recorder.last_error:
            issues.append({"severity": "warning", "component": "recorder", "message": app.recorder.last_error})
        # ---- process
        lag = await self._loop_lag()
        mem = self._proc.memory_info().rss / 1e6
        cpu = self._proc.cpu_percent(None)
        try:
            disk = shutil.disk_usage(app.config.data_dir)
            disk_free_pct = disk.free / disk.total * 100
        except OSError:
            disk_free_pct = None
        if disk_free_pct is not None and disk_free_pct < 5:
            issues.append({"severity": "critical", "component": "disk", "message": f"{disk_free_pct:.1f}% free"})
        # ---- venues & integrations
        summary = app.portfolio.last_summary or {}
        venues = {a["broker"]: {"connected": a["connected"], "error": a.get("error")} for a in summary.get("accounts", [])}
        for name, v in venues.items():
            if not v["connected"]:
                issues.append({"severity": "warning", "component": f"broker:{name}", "message": v["error"] or "unreachable"})
        lease = await app.lease.holder()
        status = "critical" if any(i["severity"] == "critical" for i in issues) else \
            "degraded" if issues else "ok"
        health = {
            "status": status, "issues": issues, "ts": utcnow().isoformat(), "uptime_s": round(now - (app.started_at or now)),
            "agents": agents, "feeds": {k: {"mode": v["mode"], "errors": v["errors"], "reconnects": v["reconnects"],
                                            "last_error": v["last_error"]} for k, v in feeds.items()},
            "stale_quotes": stale_syms, "db_latency_ms": round(db_ms, 1) if db_ms is not None else None,
            "event_loop_lag_ms": round(lag, 2), "rss_mb": round(mem, 1), "cpu_pct": cpu,
            "disk_free_pct": round(disk_free_pct, 1) if disk_free_pct is not None else None,
            "bus": app.bus.stats, "inboxes": app.bus.inbox_depths(), "recorder": {"written": app.recorder.written,
                                                                                   "dropped": app.recorder.dropped},
            "push": app.notifier.push_stats, "llm": app.llm.status() if app.llm else {"available": False},
            "venues": venues, "lease": lease, "ws_clients": len(app.hub.clients),
            "emergency": app.settings.emergency.engaged,
        }
        if status != self._last_status or int(now) % 60 < 10:     # persist roughly once a minute or on change
            await self.memory.set("health", health)
        self.metrics.update(status=status, issues=len(issues), rss_mb=round(mem, 1), db_ms=health["db_latency_ms"])
        app.hub.broadcast("system.health", health, key="health")
        app.last_health = health
        if status != self._last_status:
            sev = {"ok": "info", "degraded": "warning", "critical": "critical"}[status]
            text_ = "; ".join(f"{i['component']}: {i['message']}" for i in issues[:4]) or "all systems nominal"
            self.log(f"system status {self._last_status} → {status}: {text_}", level="decision" if status != "ok" else "info",
                     data={"issues": issues})
            await app.notifier.notify(f"System {status}", text_, severity=sev, category="system",
                                      dedup_key=f"health:{status}", dedup_seconds=900, push=status != "ok" or
                                      self._last_status == "critical", data={"url": "/system"})
            self._last_status = status
        if now - self._last_housekeeping > 3600:
            self._last_housekeeping = now
            await self.housekeeping()

    async def housekeeping(self) -> dict:
        now = utcnow()
        removed = {}
        async with self.app.sm() as s:
            for model, col, age, extra in (
                    (AgentLog, AgentLog.ts, timedelta(days=14), None),
                    (AgentMessage, AgentMessage.ts, timedelta(days=7), None),
                    (Notification, Notification.ts, timedelta(days=60), None),
                    (EquitySnapshot, EquitySnapshot.ts, timedelta(days=400), None),
                    (Decision, Decision.ts, timedelta(days=7), Decision.status == "hold")):
                q = delete(model).where(col < now - age)
                if extra is not None:
                    q = q.where(extra)
                r = await s.execute(q)
                removed[model.__tablename__] = r.rowcount or 0
            cutoff = int((now - timedelta(days=10)).timestamp())
            r = await s.execute(delete(CandleRow).where(CandleRow.timeframe.in_(["1m", "5m"]), CandleRow.ts < cutoff))
            removed["candles_fine"] = r.rowcount or 0
            await s.commit()
        if any(removed.values()):
            self.log(f"housekeeping removed {sum(removed.values())} old records", data=removed)
        return removed

    async def on_health(self, payload: dict, msg) -> dict:
        return self.app.last_health or self.memory.get("health") or {}

    async def on_housekeeping(self, payload: dict, msg) -> dict:
        return await self.housekeeping()
