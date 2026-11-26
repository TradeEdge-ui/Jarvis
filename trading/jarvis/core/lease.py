"""Single-runner lease: only one process may run the agent runtime (and therefore place orders) at a time.

A second instance (rolling deploy, accidental double start) serves the API but its agents stay stopped until the
lease holder disappears for longer than the TTL. On PostgreSQL the row is locked with SELECT ... FOR UPDATE.
"""
from __future__ import annotations

import os
import socket
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import RuntimeLease
from jarvis.timeutil import utcnow

LEASE_NAME = "agent-runtime"


class Lease:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], ttl_seconds: int = 45):
        self._sm = sessionmaker
        self.ttl = ttl_seconds
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.held = False

    async def acquire(self) -> bool:
        now = utcnow()
        try:
            async with self._sm() as s:
                row = (await s.execute(select(RuntimeLease).where(RuntimeLease.name == LEASE_NAME)
                                       .with_for_update())).scalar()
                if row is None:
                    s.add(RuntimeLease(name=LEASE_NAME, owner=self.owner, expires_at=now + timedelta(seconds=self.ttl),
                                       acquired_at=now))
                elif row.owner == self.owner or row.expires_at < now:
                    if row.owner != self.owner:
                        row.acquired_at = now
                    row.owner = self.owner
                    row.expires_at = now + timedelta(seconds=self.ttl)
                else:
                    self.held = False
                    return False
                await s.commit()
        except IntegrityError:
            self.held = False
            return False
        self.held = True
        return True

    async def release(self) -> None:
        async with self._sm() as s:
            row = await s.get(RuntimeLease, LEASE_NAME)
            if row is not None and row.owner == self.owner:
                await s.delete(row)
                await s.commit()
        self.held = False

    async def holder(self) -> dict | None:
        async with self._sm() as s:
            row = await s.get(RuntimeLease, LEASE_NAME)
            if row is None:
                return None
            return {"owner": row.owner, "expires_at": row.expires_at.isoformat(), "acquired_at": row.acquired_at.isoformat(),
                    "is_me": row.owner == self.owner}
