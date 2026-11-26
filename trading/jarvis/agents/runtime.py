"""Agent supervisor: runs every agent's cycle loop and inbox workers as independent tasks, restarts failed loops
with exponential backoff, persists agent state, and lets the System Monitor restart a hung agent."""
from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import select

from jarvis.agents.base import Agent
from jarvis.db.models import AgentState
from jarvis.timeutil import from_ts, utcnow

log = logging.getLogger("jarvis.supervisor")


class Supervisor:
    def __init__(self, app, agents: list[Agent]):
        self.app = app
        self.agents: dict[str, Agent] = {a.name: a for a in agents}
        self._tasks: dict[str, list[asyncio.Task]] = {}
        self._wake: dict[str, asyncio.Event] = {}
        self._persist_task: asyncio.Task | None = None
        self.running = False

    def get(self, name: str) -> Agent:
        if name not in self.agents:
            raise KeyError(f"unknown agent '{name}'")
        return self.agents[name]

    # ------------------------------------------------------------------ start/stop
    async def start(self) -> None:
        async with self.app.sm() as s:
            states = {r.agent: r for r in (await s.execute(select(AgentState))).scalars()}
        for a in self.agents.values():
            st = states.get(a.name)
            if st:
                a.paused, a.error_count, a.run_count, a.restarts = st.paused, st.error_count, st.run_count, st.restarts
            self.app.bus.register(a.name)
            if a.subscriptions:
                self.app.bus.subscribe(a.name, *a.subscriptions)
            await a.memory.load()
        for a in self.agents.values():
            try:
                await a.setup()
            except Exception as e:
                a.record_error(e, "setup")
            self._spawn(a)
        self.running = True
        self._persist_task = asyncio.create_task(self._persist_loop(), name="agent-state")

    def _spawn(self, a: Agent) -> None:
        a.status = "idle"
        a.started_at = time.time()
        a.heartbeat()
        self._wake[a.name] = asyncio.Event()
        tasks = []
        if a.interval:
            tasks.append(asyncio.create_task(self._guard(a, self._cycle_loop, "cycle"), name=f"{a.name}-cycle"))
        for i in range(max(1, a.concurrency)):
            tasks.append(asyncio.create_task(self._guard(a, self._inbox_loop, "inbox"), name=f"{a.name}-inbox{i}"))
        self._tasks[a.name] = tasks

    async def stop(self) -> None:
        self.running = False
        if self._persist_task:
            self._persist_task.cancel()
        all_tasks = [t for ts in self._tasks.values() for t in ts]
        for t in all_tasks:
            t.cancel()
        await asyncio.gather(*all_tasks, return_exceptions=True)
        for a in self.agents.values():
            a.status = "stopped"
        await self.persist()

    async def restart(self, name: str, reason: str = "manual") -> None:
        a = self.get(name)
        for t in self._tasks.get(name, []):
            t.cancel()
        await asyncio.gather(*self._tasks.get(name, []), return_exceptions=True)
        a.restarts += 1
        a.consecutive_errors = 0
        a.log(f"agent restarted ({reason})", level="warning")
        self._spawn(a)
        await self.persist()

    # ------------------------------------------------------------------ loops
    async def _guard(self, a: Agent, loop_fn, label: str) -> None:
        backoff = 1.0
        while True:
            try:
                await loop_fn(a)
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:   # the loop itself crashed: restart it after a backoff
                a.record_error(e, f"{label} loop")
                a.status = "error"
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60.0)

    async def _cycle_loop(self, a: Agent) -> None:
        if a.initial_delay:
            try:
                await asyncio.wait_for(self._wake[a.name].wait(), timeout=a.initial_delay)
            except asyncio.TimeoutError:
                pass
            self._wake[a.name].clear()
        while True:
            a.heartbeat()
            if not a.paused:
                a.status = "running"
                t0 = time.perf_counter()
                try:
                    await a.run_cycle()
                    a.run_count += 1
                    a.consecutive_errors = 0
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    a.record_error(e, "cycle")
                a.last_duration_ms = round((time.perf_counter() - t0) * 1000, 1)
                a.last_run_at = time.time()
                a.status = "error" if a.consecutive_errors >= 3 else "idle"
            a.heartbeat()
            delay = a.interval * (min(4, 1 + a.consecutive_errors) if a.consecutive_errors else 1)
            try:
                await asyncio.wait_for(self._wake[a.name].wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            self._wake[a.name].clear()

    async def _inbox_loop(self, a: Agent) -> None:
        q = self.app.bus.register(a.name)
        while True:
            try:
                msg = await asyncio.wait_for(q.get(), timeout=10)
            except asyncio.TimeoutError:
                a.heartbeat()
                continue
            a.heartbeat()
            prev = a.status
            if a.paused and msg.kind == "request" and not msg.topic.startswith(("status", "describe")):
                await self.app.bus.reply_error(msg, f"{a.title} is paused", a.name)
                continue
            a.status = "processing"
            try:
                result = await a.handle(msg)
                a.handled += 1
                if msg.kind == "request":
                    await self.app.bus.reply(msg, result if isinstance(result, dict) else {"result": result}, a.name)
            except asyncio.CancelledError:
                if msg.kind == "request":
                    await self.app.bus.reply_error(msg, "agent restarting", a.name)
                raise
            except Exception as e:
                a.record_error(e, f"handling '{msg.topic}' from {msg.sender}")
                if msg.kind == "request":
                    await self.app.bus.reply_error(msg, f"{type(e).__name__}: {e}", a.name)
            finally:
                a.heartbeat()
                if a.status == "processing":
                    a.status = prev if prev not in ("processing",) else "idle"

    # ------------------------------------------------------------------ control
    async def set_paused(self, name: str, paused: bool) -> None:
        a = self.get(name)
        a.paused = paused
        a.log("paused by operator" if paused else "resumed by operator", level="warning")
        await self.persist()

    def run_now(self, name: str) -> None:
        a = self.get(name)
        if not a.interval:
            raise ValueError(f"{a.title} has no autonomous cycle")
        self._wake[name].set()

    def statuses(self) -> list[dict]:
        return [a.status_dict() for a in self.agents.values()]

    async def persist(self) -> None:
        async with self.app.sm() as s:
            for a in self.agents.values():
                row = await s.get(AgentState, a.name)
                if row is None:
                    row = AgentState(agent=a.name)
                    s.add(row)
                row.paused, row.status = a.paused, ("paused" if a.paused else a.status)
                row.last_run_at = from_ts(a.last_run_at) if a.last_run_at else None
                row.last_error = a.last_error
                row.last_error_at = from_ts(a.last_error_at) if a.last_error_at else None
                row.error_count, row.run_count, row.restarts = a.error_count, a.run_count, a.restarts
                row.metrics = {k: v for k, v in a.metrics.items() if isinstance(v, (int, float, str, bool, type(None)))}
                row.updated_at = utcnow()
            await s.commit()

    async def _persist_loop(self) -> None:
        while True:
            await asyncio.sleep(15)
            try:
                await self.persist()
                self.app.hub.broadcast("agent.status", {"agents": self.statuses()}, key="all")
            except Exception:
                log.exception("persisting agent state failed")
