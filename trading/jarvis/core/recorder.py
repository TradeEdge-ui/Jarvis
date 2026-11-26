"""Batched, single-writer persistence for high-volume records (agent logs and inter-agent messages).

Agents never wait on the database to log: records are queued and flushed in one transaction every second.
This also keeps SQLite free of write contention."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.core.bus import Message, summarize_payload
from jarvis.db.models import AgentLog, AgentMessage
from jarvis.timeutil import from_ts, utcnow

log = logging.getLogger("jarvis.recorder")

# Bus topics that are too chatty / low value to persist as messages (still visible live).
SKIP_TOPICS = {"pnl.update", "clock.tick"}


class Recorder:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], interval: float = 1.0, max_queue: int = 50_000):
        self._sm = sessionmaker
        self._interval = interval
        self._queue: asyncio.Queue = asyncio.Queue(maxsize=max_queue)
        self._task: asyncio.Task | None = None
        self.written = 0
        self.dropped = 0
        self.last_error: str | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="recorder")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self.flush()

    def _put(self, item) -> None:
        try:
            self._queue.put_nowait(item)
        except asyncio.QueueFull:
            self.dropped += 1

    def log(self, agent: str, level: str, message: str, data: dict | None = None,
            correlation_id: str | None = None, ts: datetime | None = None) -> None:
        self._put(AgentLog(ts=ts or utcnow(), agent=agent, level=level, message=message[:4000],
                           data=summarize_payload(data) if data else None, correlation_id=correlation_id))

    def message(self, msg: Message) -> None:
        if msg.topic in SKIP_TOPICS or msg.topic.endswith(".reply") and msg.payload.get("_skip_record"):
            return
        self._put(AgentMessage(msg_id=msg.id, ts=from_ts(msg.ts), sender=msg.sender, recipient=msg.recipient,
                               topic=msg.topic, kind=msg.kind, payload=summarize_payload(msg.payload),
                               correlation_id=msg.correlation_id, reply_to=msg.reply_to))

    async def flush(self) -> int:
        batch = []
        while not self._queue.empty() and len(batch) < 5000:
            batch.append(self._queue.get_nowait())
        if not batch:
            return 0
        try:
            async with self._sm() as s:
                s.add_all(batch)
                await s.commit()
            self.written += len(batch)
            self.last_error = None
        except Exception as e:  # keep running; report through the monitor agent
            self.last_error = f"{type(e).__name__}: {e}"
            log.exception("recorder flush failed (%d records lost)", len(batch))
        return len(batch)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            await self.flush()
