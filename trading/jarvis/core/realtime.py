"""Real-time fan-out to connected UI clients (WebSocket). Non-blocking: slow clients lose old events, never block
the engine. High-frequency topics (quotes) are coalesced per key."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field

log = logging.getLogger("jarvis.realtime")

COALESCED = {"quote", "candle", "account", "agent.status", "system.health", "clock", "positions"}


@dataclass(eq=False)
class Client:
    user: str
    role: str
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=2000))
    candle_subs: set[tuple[str, str]] = field(default_factory=set)
    connected_at: float = field(default_factory=time.time)
    dropped: int = 0


class RealtimeHub:
    def __init__(self) -> None:
        self.clients: set[Client] = set()
        self._latest: dict[tuple[str, str], dict] = {}   # last value of coalesced topics, for snapshots
        self.sent = 0

    def connect(self, user: str, role: str) -> Client:
        c = Client(user=user, role=role)
        self.clients.add(c)
        return c

    def disconnect(self, client: Client) -> None:
        self.clients.discard(client)

    def latest(self, topic: str) -> list[dict]:
        return [v for (t, _k), v in self._latest.items() if t == topic]

    def broadcast(self, topic: str, data: dict, key: str = "") -> None:
        msg = {"topic": topic, "data": data, "ts": time.time()}
        if topic in COALESCED:
            self._latest[(topic, key)] = data
        if not self.clients:
            return
        text = json.dumps(msg, default=str, separators=(",", ":"))
        for c in list(self.clients):
            if topic == "candle":
                sym, tf = data.get("symbol"), data.get("timeframe")
                if (sym, tf) not in c.candle_subs:
                    continue
            try:
                c.queue.put_nowait(text)
            except asyncio.QueueFull:
                c.dropped += 1
                try:
                    c.queue.get_nowait()
                    c.queue.put_nowait(text)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass
        self.sent += 1
