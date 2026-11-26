"""Append-only, hash-chained audit log for user actions, agent decisions and system events.

Each entry stores ``hash = sha256(canonical(entry) + prev_hash)``. Editing or deleting any row breaks the chain,
which ``verify()`` detects and reports with the first broken id. Secrets are redacted before hashing/storage.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import AuditEntry
from jarvis.timeutil import to_utc, utcnow

GENESIS = "0" * 64
_SECRET_KEYS = re.compile(r"(pass(word)?|secret|token|api[_-]?key|authorization|cookie|totp|code)$", re.I)


def redact(value):
    if isinstance(value, dict):
        return {k: ("***" if _SECRET_KEYS.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def _ts_text(ts: datetime) -> str:
    return to_utc(ts).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compute_hash(*, ts: datetime, actor_type: str, actor: str, action: str, target: str | None,
                 details_json: str, ip: str | None, prev_hash: str) -> str:
    body = canonical_json({"ts": _ts_text(ts), "actor_type": actor_type, "actor": actor, "action": action,
                           "target": target, "details": details_json, "ip": ip})
    return hashlib.sha256((body + prev_hash).encode()).hexdigest()


class AuditLog:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], on_record=None):
        self._sm = sessionmaker
        self._lock = asyncio.Lock()
        self._head: str | None = None
        self._on_record = on_record

    async def _load_head(self, s: AsyncSession) -> str:
        row = (await s.execute(select(AuditEntry.hash).order_by(AuditEntry.id.desc()).limit(1))).scalar()
        return row or GENESIS

    async def record(self, actor_type: str, actor: str, action: str, target: str | None = None,
                     details: dict | None = None, ip: str | None = None) -> AuditEntry:
        details_json = canonical_json(redact(details or {}))
        async with self._lock:
            async with self._sm() as s:
                prev = self._head if self._head is not None else await self._load_head(s)
                ts = utcnow()  # microsecond precision round-trips on SQLite and PostgreSQL
                entry = AuditEntry(ts=ts, actor_type=actor_type, actor=actor, action=action, target=target,
                                   details_json=details_json, ip=ip, prev_hash=prev)
                entry.hash = compute_hash(ts=ts, actor_type=actor_type, actor=actor, action=action, target=target,
                                          details_json=details_json, ip=ip, prev_hash=prev)
                s.add(entry)
                await s.commit()
                self._head = entry.hash
        if self._on_record:
            try:
                self._on_record(entry)
            except Exception:
                pass
        return entry

    async def verify(self) -> dict:
        """Recompute the whole chain. Returns {"ok", "entries", "first_bad_id", "reason"}."""
        prev = GENESIS
        count = 0
        async with self._sm() as s:
            result = await s.stream(select(AuditEntry).order_by(AuditEntry.id))
            async for (e,) in result:
                count += 1
                if e.prev_hash != prev:
                    return {"ok": False, "entries": count, "first_bad_id": e.id, "reason": "chain link mismatch"}
                expected = compute_hash(ts=e.ts, actor_type=e.actor_type, actor=e.actor, action=e.action,
                                        target=e.target, details_json=e.details_json, ip=e.ip, prev_hash=e.prev_hash)
                if expected != e.hash:
                    return {"ok": False, "entries": count, "first_bad_id": e.id, "reason": "content hash mismatch"}
                prev = e.hash
            total = (await s.execute(select(func.count(AuditEntry.id)))).scalar() or 0
        return {"ok": True, "entries": total, "first_bad_id": None, "reason": None}


def entry_to_dict(e: AuditEntry) -> dict:
    try:
        details = json.loads(e.details_json)
    except ValueError:
        details = {}
    return {"id": e.id, "ts": e.ts.isoformat(), "actor_type": e.actor_type, "actor": e.actor, "action": e.action,
            "target": e.target, "details": details, "ip": e.ip, "hash": e.hash, "prev_hash": e.prev_hash}
