"""Inter-agent message bus.

Three primitives, all asynchronous and all observable (every message is tapped for persistence and the live UI):

* ``publish(topic, payload)``  – broadcast event; delivered to every agent subscribed to a matching pattern.
* ``send(recipient, topic, payload)`` – direct, fire-and-forget message to one agent's inbox.
* ``request(recipient, topic, payload)`` – direct message that expects a reply (correlated by message id);
  the caller awaits the reply payload or gets ``AgentRequestError`` / ``asyncio.TimeoutError``.

Each agent owns a bounded inbox processed by its own worker task(s), so agents process work independently and
concurrently. Back-pressure: a full inbox rejects requests immediately and drops the oldest *events*.
"""
from __future__ import annotations

import asyncio
import fnmatch
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

log = logging.getLogger("jarvis.bus")


class AgentRequestError(RuntimeError):
    pass


@dataclass
class Message:
    topic: str
    payload: dict
    sender: str
    kind: str = "event"            # event | direct | request | reply
    recipient: str | None = None
    correlation_id: str | None = None
    reply_to: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)


Tap = Callable[[Message], None]


class MessageBus:
    def __init__(self, inbox_size: int = 2000):
        self._inbox_size = inbox_size
        self._inboxes: dict[str, asyncio.Queue[Message]] = {}
        self._subscriptions: dict[str, list[str]] = {}   # agent -> patterns
        self._pending: dict[str, asyncio.Future] = {}
        self._taps: list[Tap] = []
        self.stats = {"published": 0, "direct": 0, "requests": 0, "replies": 0, "dropped": 0, "timeouts": 0}

    # ------------------------------------------------------------------ wiring
    def register(self, agent: str) -> asyncio.Queue[Message]:
        if agent not in self._inboxes:
            self._inboxes[agent] = asyncio.Queue(maxsize=self._inbox_size)
        return self._inboxes[agent]

    def subscribe(self, agent: str, *patterns: str) -> None:
        self.register(agent)
        self._subscriptions.setdefault(agent, [])
        for p in patterns:
            if p not in self._subscriptions[agent]:
                self._subscriptions[agent].append(p)

    def add_tap(self, tap: Tap) -> None:
        self._taps.append(tap)

    def inbox_depths(self) -> dict[str, int]:
        return {name: q.qsize() for name, q in self._inboxes.items()}

    # ------------------------------------------------------------------ delivery
    def _tap(self, msg: Message) -> None:
        for tap in self._taps:
            try:
                tap(msg)
            except Exception:  # a broken observer must never break messaging
                log.exception("bus tap failed")

    def _deliver(self, agent: str, msg: Message, *, strict: bool) -> None:
        q = self._inboxes.get(agent)
        if q is None:
            if strict:
                raise AgentRequestError(f"unknown agent '{agent}'")
            return
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            if strict:
                raise AgentRequestError(f"agent '{agent}' inbox is full")
            try:
                q.get_nowait()          # drop oldest event
                q.put_nowait(msg)
            except (asyncio.QueueEmpty, asyncio.QueueFull):
                pass
            self.stats["dropped"] += 1

    async def publish(self, topic: str, payload: dict, sender: str, correlation_id: str | None = None) -> Message:
        msg = Message(topic=topic, payload=payload, sender=sender, kind="event", correlation_id=correlation_id)
        self.stats["published"] += 1
        self._tap(msg)
        for agent, patterns in self._subscriptions.items():
            if agent == sender:
                continue
            if any(fnmatch.fnmatchcase(topic, p) for p in patterns):
                self._deliver(agent, msg, strict=False)
        return msg

    async def send(self, recipient: str, topic: str, payload: dict, sender: str,
                   correlation_id: str | None = None) -> Message:
        msg = Message(topic=topic, payload=payload, sender=sender, kind="direct", recipient=recipient,
                      correlation_id=correlation_id)
        self.stats["direct"] += 1
        self._tap(msg)
        self._deliver(recipient, msg, strict=True)
        return msg

    async def request(self, recipient: str, topic: str, payload: dict, sender: str, timeout: float = 15.0,
                      correlation_id: str | None = None) -> dict:
        msg = Message(topic=topic, payload=payload, sender=sender, kind="request", recipient=recipient,
                      correlation_id=correlation_id)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[msg.id] = fut
        self.stats["requests"] += 1
        self._tap(msg)
        try:
            self._deliver(recipient, msg, strict=True)
            reply: Message = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.stats["timeouts"] += 1
            raise
        finally:
            self._pending.pop(msg.id, None)
        if "error" in reply.payload and reply.payload.get("_error"):
            raise AgentRequestError(f"{recipient}: {reply.payload['error']}")
        return reply.payload

    async def reply(self, original: Message, payload: dict, sender: str) -> None:
        msg = Message(topic=f"{original.topic}.reply", payload=payload, sender=sender, kind="reply",
                      recipient=original.sender, correlation_id=original.correlation_id, reply_to=original.id)
        self.stats["replies"] += 1
        self._tap(msg)
        fut = self._pending.get(original.id)
        if fut is not None and not fut.done():
            fut.set_result(msg)

    async def reply_error(self, original: Message, error: str, sender: str) -> None:
        await self.reply(original, {"error": error, "_error": True}, sender)


def summarize_payload(payload: Any, limit: int = 600) -> Any:
    """Compact a payload for UI/persistence: keep structure, trim long strings and big lists."""
    if isinstance(payload, dict):
        return {k: summarize_payload(v, limit) for k, v in list(payload.items())[:40]}
    if isinstance(payload, list):
        trimmed = [summarize_payload(v, limit) for v in payload[:20]]
        if len(payload) > 20:
            trimmed.append(f"... {len(payload) - 20} more")
        return trimmed
    if isinstance(payload, str) and len(payload) > limit:
        return payload[:limit] + "…"
    if isinstance(payload, float):
        return round(payload, 8)
    return payload
