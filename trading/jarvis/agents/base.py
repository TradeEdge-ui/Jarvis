"""Agent base class: identity/profile, persistent memory, transparent activity log, messaging helpers, metrics."""
from __future__ import annotations

import logging
import time
import traceback
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from jarvis.core.bus import Message
from jarvis.db.models import AgentMemory
from jarvis.timeutil import utcnow

if TYPE_CHECKING:
    from jarvis.app_state import AppState

LEVELS = ("debug", "info", "warning", "error", "decision")


class AgentMemoryStore:
    """Persistent key/value working memory. Reads are served from cache; writes go straight to the database."""

    def __init__(self, agent: str, sessionmaker):
        self.agent = agent
        self._sm = sessionmaker
        self._cache: dict[str, Any] = {}
        self._updated: dict[str, float] = {}

    async def load(self) -> None:
        async with self._sm() as s:
            rows = (await s.execute(select(AgentMemory).where(AgentMemory.agent == self.agent))).scalars().all()
        self._cache = {r.key: (r.value or {}).get("v") for r in rows}
        self._updated = {r.key: r.updated_at.timestamp() for r in rows}

    def get(self, key: str, default=None):
        return self._cache.get(key, default)

    async def set(self, key: str, value) -> None:
        self._cache[key] = value
        self._updated[key] = time.time()
        async with self._sm() as s:
            row = (await s.execute(select(AgentMemory).where(AgentMemory.agent == self.agent,
                                                             AgentMemory.key == key))).scalar()
            if row is None:
                s.add(AgentMemory(agent=self.agent, key=key, value={"v": value}, updated_at=utcnow()))
            else:
                row.value = {"v": value}
                row.updated_at = utcnow()
            await s.commit()

    async def delete(self, key: str) -> None:
        self._cache.pop(key, None)
        async with self._sm() as s:
            row = (await s.execute(select(AgentMemory).where(AgentMemory.agent == self.agent,
                                                             AgentMemory.key == key))).scalar()
            if row:
                await s.delete(row)
                await s.commit()

    def items(self) -> list[dict]:
        return [{"key": k, "value": v, "updated_at": self._updated.get(k)} for k, v in sorted(self._cache.items())]


class Agent:
    name: str = "agent"
    title: str = "Agent"
    role: str = ""
    responsibilities: list[str] = []
    inputs: list[str] = []
    outputs: list[str] = []
    interval: float | None = None          # seconds between autonomous cycles (None = message-driven only)
    initial_delay: float = 0.0
    subscriptions: tuple[str, ...] = ()
    concurrency: int = 1
    color: str = "#22d3ee"
    icon: str = "cpu"

    def __init__(self, app: "AppState"):
        self.app = app
        self.bus = app.bus
        self.memory = AgentMemoryStore(self.name, app.sm)
        self.log_ = logging.getLogger(f"jarvis.agent.{self.name}")
        self.status = "stopped"
        self.paused = False
        self.started_at: float | None = None
        self.last_heartbeat: float | None = None
        self.last_run_at: float | None = None
        self.last_duration_ms: float | None = None
        self.last_error: str | None = None
        self.last_error_at: float | None = None
        self.error_count = 0
        self.consecutive_errors = 0
        self.run_count = 0
        self.handled = 0
        self.restarts = 0
        self.metrics: dict[str, Any] = {}
        self.last_activity: str | None = None

    # ------------------------------------------------------------------ lifecycle hooks
    async def setup(self) -> None:
        """Called once before the agent's loops start."""

    async def run_cycle(self) -> None:
        """Autonomous periodic work."""

    async def handle(self, msg: Message) -> dict | None:
        """Dispatch a message to ``on_<topic>`` (dots → underscores)."""
        fn = getattr(self, "on_" + msg.topic.replace(".", "_"), None)
        if fn is None:
            if msg.kind == "request":
                raise ValueError(f"{self.name} does not handle '{msg.topic}'")
            return None
        return await fn(msg.payload, msg)

    # ------------------------------------------------------------------ helpers
    def heartbeat(self) -> None:
        self.last_heartbeat = time.time()

    def log(self, message: str, level: str = "info", data: dict | None = None,
            correlation_id: str | None = None) -> None:
        if level not in LEVELS:
            level = "info"
        self.last_activity = message[:300]
        self.app.recorder.log(self.name, level, message, data, correlation_id)
        self.app.hub.broadcast("agent.log", {"agent": self.name, "level": level, "message": message[:600],
                                             "data": data if level in ("decision", "error", "warning") else None,
                                             "correlation_id": correlation_id, "ts": time.time()})
        getattr(self.log_, "info" if level == "decision" else level, self.log_.info)(message)

    async def publish(self, topic: str, payload: dict, correlation_id: str | None = None) -> None:
        await self.bus.publish(topic, payload, sender=self.name, correlation_id=correlation_id)

    async def ask(self, agent: str, topic: str, payload: dict, timeout: float = 20.0,
                  correlation_id: str | None = None) -> dict:
        return await self.bus.request(agent, topic, payload, sender=self.name, timeout=timeout,
                                      correlation_id=correlation_id)

    async def tell(self, agent: str, topic: str, payload: dict, correlation_id: str | None = None) -> None:
        await self.bus.send(agent, topic, payload, sender=self.name, correlation_id=correlation_id)

    def record_error(self, e: BaseException, where: str) -> None:
        self.error_count += 1
        self.consecutive_errors += 1
        self.last_error = f"{where}: {type(e).__name__}: {e}"[:1000]
        self.last_error_at = time.time()
        tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))[-3000:]
        self.log(f"error in {where}: {type(e).__name__}: {e}", level="error", data={"traceback": tb})

    # ------------------------------------------------------------------ introspection
    def profile(self) -> dict:
        return {"name": self.name, "title": self.title, "role": self.role, "responsibilities": self.responsibilities,
                "inputs": self.inputs, "outputs": self.outputs, "interval": self.interval,
                "subscriptions": list(self.subscriptions), "color": self.color, "icon": self.icon}

    def status_dict(self) -> dict:
        now = time.time()
        return {"name": self.name, "title": self.title, "status": "paused" if self.paused else self.status,
                "paused": self.paused, "last_heartbeat": self.last_heartbeat,
                "heartbeat_age": round(now - self.last_heartbeat, 1) if self.last_heartbeat else None,
                "last_run_at": self.last_run_at, "last_duration_ms": self.last_duration_ms,
                "last_error": self.last_error, "last_error_at": self.last_error_at, "error_count": self.error_count,
                "run_count": self.run_count, "handled": self.handled, "restarts": self.restarts,
                "inbox": self.bus.inbox_depths().get(self.name, 0), "metrics": self.metrics,
                "last_activity": self.last_activity, "uptime": round(now - self.started_at) if self.started_at else None}
