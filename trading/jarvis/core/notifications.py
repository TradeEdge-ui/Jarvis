"""Notifications: persisted, streamed to the UI in real time, and delivered as Web Push to subscribed devices.

VAPID keys are generated on first start (P-256) and the private key is stored encrypted in the database.
Push sending uses pywebpush (RFC 8291 aes128gcm payload encryption) in a worker thread.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.core.crypto import SecretBox
from jarvis.core.realtime import RealtimeHub
from jarvis.core.settings_store import SettingsStore
from jarvis.db.models import Notification, PushSubscription, SystemKV
from jarvis.timeutil import utcnow

log = logging.getLogger("jarvis.notify")
SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def notification_to_dict(n: Notification) -> dict:
    return {"id": n.id, "ts": n.ts.isoformat(), "severity": n.severity, "category": n.category, "title": n.title,
            "body": n.body, "data": n.data or {}, "read": n.read_at is not None}


class Notifier:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], hub: RealtimeHub, settings: SettingsStore,
                 box: SecretBox, vapid_subject: str):
        self._sm = sessionmaker
        self._hub = hub
        self._settings = settings
        self._box = box
        self._subject = vapid_subject
        self._private_pem: bytes | None = None
        self.public_key: str | None = None
        self._recent: dict[str, float] = {}
        self.push_stats = {"sent": 0, "failed": 0, "pruned": 0, "last_error": None}
        self._sender = None   # injectable for tests: fn(subscription_info, data, private_pem, claims) -> None

    # ------------------------------------------------------------------ VAPID
    async def init_vapid(self) -> None:
        async with self._sm() as s:
            priv = await s.get(SystemKV, "vapid_private_enc")
            pub = await s.get(SystemKV, "vapid_public")
            if priv is None or pub is None:
                key = ec.generate_private_key(ec.SECP256R1())
                pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption())
                public = _b64url(key.public_key().public_bytes(serialization.Encoding.X962,
                                                               serialization.PublicFormat.UncompressedPoint))
                s.add(SystemKV(key="vapid_private_enc", value=self._box.encrypt(pem.decode())))
                s.add(SystemKV(key="vapid_public", value=public))
                await s.commit()
                self._private_pem, self.public_key = pem, public
            else:
                self._private_pem = self._box.decrypt(priv.value).encode()
                self.public_key = pub.value

    # ------------------------------------------------------------------ subscriptions
    async def subscribe(self, user_id: int, endpoint: str, p256dh: str, auth: str, user_agent: str | None) -> None:
        async with self._sm() as s:
            existing = (await s.execute(select(PushSubscription).where(PushSubscription.endpoint == endpoint))).scalar()
            if existing:
                existing.user_id, existing.p256dh, existing.auth = user_id, p256dh, auth
                existing.failures = 0
            else:
                s.add(PushSubscription(user_id=user_id, endpoint=endpoint, p256dh=p256dh, auth=auth,
                                       user_agent=(user_agent or "")[:255]))
            await s.commit()

    async def unsubscribe(self, endpoint: str) -> None:
        async with self._sm() as s:
            await s.execute(delete(PushSubscription).where(PushSubscription.endpoint == endpoint))
            await s.commit()

    # ------------------------------------------------------------------ notify
    async def notify(self, title: str, body: str, *, severity: str = "info", category: str = "system",
                     data: dict | None = None, push: bool = True, dedup_key: str | None = None,
                     dedup_seconds: float = 300.0) -> Notification | None:
        if dedup_key:
            now = time.time()
            last = self._recent.get(dedup_key)
            if last and now - last < dedup_seconds:
                return None
            self._recent[dedup_key] = now
        n = Notification(ts=utcnow(), severity=severity, category=category, title=title[:200], body=body,
                         data=data or {})
        async with self._sm() as s:
            s.add(n)
            await s.commit()
            await s.refresh(n)
        self._hub.broadcast("notification", notification_to_dict(n))
        prefs = self._settings.notifications
        if (push and category in prefs.push_categories
                and SEVERITY_RANK.get(severity, 0) >= SEVERITY_RANK.get(prefs.min_push_severity, 0)):
            payload = {"title": title, "body": body, "tag": f"{category}-{n.id}", "severity": severity,
                       "category": category, "id": n.id, "url": (data or {}).get("url", "/")}
            asyncio.create_task(self._push_all(n.id, payload))
        return n

    async def _push_all(self, notification_id: int, payload: dict) -> tuple[int, int]:
        if not self._private_pem:
            return 0, 0
        async with self._sm() as s:
            subs = (await s.execute(select(PushSubscription))).scalars().all()
        sent = failed = 0
        for sub in subs:
            ok = await self.push_one(sub, payload)
            sent += ok
            failed += not ok
        if sent:
            async with self._sm() as s:
                n = await s.get(Notification, notification_id)
                if n:
                    n.pushed = sent
                    await s.commit()
        return sent, failed

    async def push_one(self, sub: PushSubscription, payload: dict) -> bool:
        info = {"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}
        claims = {"sub": self._subject}
        data = json.dumps(payload)
        try:
            if self._sender:
                await asyncio.to_thread(self._sender, info, data, self._private_pem, claims)
            else:
                await asyncio.to_thread(_webpush_send, info, data, self._private_pem, claims)
        except Exception as e:  # pywebpush.WebPushException or network error
            status = getattr(getattr(e, "response", None), "status_code", None)
            self.push_stats["failed"] += 1
            self.push_stats["last_error"] = f"{status or ''} {type(e).__name__}: {str(e)[:200]}".strip()
            async with self._sm() as s:
                row = await s.get(PushSubscription, sub.id)
                if row:
                    if status in (404, 410) or row.failures >= 9:
                        await s.delete(row)
                        self.push_stats["pruned"] += 1
                    else:
                        row.failures += 1
                    await s.commit()
            return False
        self.push_stats["sent"] += 1
        async with self._sm() as s:
            row = await s.get(PushSubscription, sub.id)
            if row:
                row.last_success_at = utcnow()
                row.failures = 0
                await s.commit()
        return True


def _webpush_send(info: dict, data: str, private_pem: bytes, claims: dict) -> None:
    from py_vapid import Vapid
    from pywebpush import webpush

    vapid = Vapid.from_pem(private_pem)
    webpush(subscription_info=info, data=data, vapid_private_key=vapid, vapid_claims=dict(claims), ttl=3600,
            timeout=10)
