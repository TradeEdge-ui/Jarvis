"""Authentication: argon2id passwords, server-side sessions (hashed tokens), CSRF tokens, TOTP 2FA with replay
protection, login throttling + account lockout, role hierarchy."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta

import pyotp
import segno
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.core.crypto import SecretBox
from jarvis.db.models import Session as DbSession
from jarvis.db.models import User
from jarvis.timeutil import utcnow

ROLES = ("viewer", "trader", "admin")
ROLE_RANK = {r: i for i, r in enumerate(ROLES)}
MIN_PASSWORD_LENGTH = 12
MAX_FAILED_LOGINS = 8
LOCKOUT_MINUTES = 15

_ph = PasswordHasher()   # argon2id, library defaults (RFC 9106 low-memory profile)
_DUMMY_HASH = _ph.hash("timing-equaliser-" + secrets.token_hex(8))


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _ph.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def validate_password(password: str, username: str | None = None) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if username and username.lower() in password.lower():
        raise ValueError("password must not contain the username")
    if len(set(password)) < 6:
        raise ValueError("password is too repetitive")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def role_at_least(role: str, required: str) -> bool:
    return ROLE_RANK.get(role, -1) >= ROLE_RANK[required]


# ----------------------------------------------------------------------------- throttling
class LoginThrottle:
    """Sliding-window limiter for login attempts per client IP and per username."""

    def __init__(self, per_ip: int = 20, per_user: int = 10, window: float = 300.0):
        self.per_ip, self.per_user, self.window = per_ip, per_user, window
        self._ip: dict[str, deque] = defaultdict(deque)
        self._user: dict[str, deque] = defaultdict(deque)

    def _prune(self, q: deque, now: float) -> None:
        while q and now - q[0] > self.window:
            q.popleft()

    def allowed(self, ip: str, username: str) -> bool:
        now = time.monotonic()
        qi, qu = self._ip[ip], self._user[username.lower()]
        self._prune(qi, now)
        self._prune(qu, now)
        return len(qi) < self.per_ip and len(qu) < self.per_user

    def hit(self, ip: str, username: str) -> None:
        now = time.monotonic()
        self._ip[ip].append(now)
        self._user[username.lower()].append(now)

    def reset_user(self, username: str) -> None:
        self._user.pop(username.lower(), None)


class RateLimiter:
    """Simple token bucket per key (used for mutating API calls and voice commands)."""

    def __init__(self, rate: float, burst: int):
        self.rate, self.burst = rate, burst
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        tokens, last = self._buckets.get(key, (float(self.burst), now))
        tokens = min(self.burst, tokens + (now - last) * self.rate)
        if tokens < 1:
            self._buckets[key] = (tokens, now)
            return False
        self._buckets[key] = (tokens - 1, now)
        return True


# ----------------------------------------------------------------------------- sessions
@dataclass
class AuthContext:
    user_id: int
    username: str
    role: str
    session_id: int
    csrf_token: str
    totp_enabled: bool


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


class AuthService:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], box: SecretBox, session_ttl_hours: int = 72):
        self._sm = sessionmaker
        self._box = box
        self.ttl = timedelta(hours=session_ttl_hours)
        self.throttle = LoginThrottle()
        self._cache: dict[str, tuple[float, AuthContext]] = {}
        self._touch_lock = asyncio.Lock()

    # -- users ------------------------------------------------------------------
    async def user_count(self) -> int:
        async with self._sm() as s:
            return len((await s.execute(select(User.id))).all())

    async def create_user(self, username: str, password: str, role: str = "viewer") -> User:
        username = username.strip()
        if not (3 <= len(username) <= 64) or not all(c.isalnum() or c in "._-" for c in username):
            raise ValueError("username must be 3-64 characters: letters, digits, . _ -")
        if role not in ROLES:
            raise ValueError(f"role must be one of {ROLES}")
        validate_password(password, username)
        async with self._sm() as s:
            exists = (await s.execute(select(User).where(User.username == username))).scalar()
            if exists:
                raise ValueError("username already exists")
            u = User(username=username, password_hash=hash_password(password), role=role)
            s.add(u)
            await s.commit()
            await s.refresh(u)
            return u

    async def set_password(self, user_id: int, new_password: str) -> None:
        async with self._sm() as s:
            u = await s.get(User, user_id)
            if u is None:
                raise ValueError("no such user")
            validate_password(new_password, u.username)
            u.password_hash = hash_password(new_password)
            u.password_changed_at = utcnow()
            u.failed_logins = 0
            u.locked_until = None
            await s.commit()
        await self.revoke_all(user_id)

    # -- login ------------------------------------------------------------------
    async def authenticate(self, username: str, password: str, totp_code: str | None, ip: str) -> User:
        if not self.throttle.allowed(ip, username):
            raise AuthError("too many login attempts; try again in a few minutes", 429)
        self.throttle.hit(ip, username)
        async with self._sm() as s:
            u = (await s.execute(select(User).where(User.username == username.strip()))).scalar()
            if u is None:
                verify_password(_DUMMY_HASH, password)   # equalise timing for unknown users
                raise AuthError("invalid username or password")
            now = utcnow()
            if u.locked_until and u.locked_until > now:
                raise AuthError("account temporarily locked after repeated failures", 423)
            if u.disabled:
                raise AuthError("account disabled", 403)
            if not verify_password(u.password_hash, password):
                u.failed_logins += 1
                if u.failed_logins >= MAX_FAILED_LOGINS:
                    u.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
                    u.failed_logins = 0
                await s.commit()
                raise AuthError("invalid username or password")
            if u.totp_enabled:
                if not totp_code:
                    raise AuthError("two-factor code required", 401)
                step = self._check_totp(u, totp_code)
                if step is None:
                    u.failed_logins += 1
                    await s.commit()
                    raise AuthError("invalid two-factor code")
                u.totp_last_step = step
            if _ph.check_needs_rehash(u.password_hash):
                u.password_hash = hash_password(password)
            u.failed_logins = 0
            u.locked_until = None
            u.last_login_at = now
            await s.commit()
            await s.refresh(u)
        self.throttle.reset_user(username)
        return u

    async def create_session(self, user: User, ip: str | None, user_agent: str | None) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        async with self._sm() as s:
            s.add(DbSession(user_id=user.id, token_hash=token_hash(token), csrf_token=csrf,
                            expires_at=utcnow() + self.ttl, ip=ip, user_agent=(user_agent or "")[:255]))
            await s.commit()
        return token, csrf

    async def resolve(self, token: str | None) -> AuthContext | None:
        if not token:
            return None
        h = token_hash(token)
        cached = self._cache.get(h)
        now = time.monotonic()
        if cached and now - cached[0] < 20:
            return cached[1]
        async with self._sm() as s:
            row = (await s.execute(select(DbSession, User).join(User, User.id == DbSession.user_id)
                                   .where(DbSession.token_hash == h))).first()
            if row is None:
                self._cache.pop(h, None)
                return None
            sess, user = row
            t = utcnow()
            if sess.revoked or sess.expires_at < t or user.disabled:
                self._cache.pop(h, None)
                return None
            # sliding expiry, written at most every 20 s per session (cache window)
            sess.last_seen_at = t
            sess.expires_at = t + self.ttl
            await s.commit()
            ctx = AuthContext(user_id=user.id, username=user.username, role=user.role, session_id=sess.id,
                              csrf_token=sess.csrf_token, totp_enabled=user.totp_enabled)
        self._cache[h] = (now, ctx)
        return ctx

    async def revoke(self, session_id: int) -> None:
        async with self._sm() as s:
            await s.execute(update(DbSession).where(DbSession.id == session_id).values(revoked=True))
            await s.commit()
        self._cache = {k: v for k, v in self._cache.items() if v[1].session_id != session_id}

    async def revoke_all(self, user_id: int, except_session: int | None = None) -> None:
        async with self._sm() as s:
            q = update(DbSession).where(DbSession.user_id == user_id)
            if except_session is not None:
                q = q.where(DbSession.id != except_session)
            await s.execute(q.values(revoked=True))
            await s.commit()
        self._cache = {k: v for k, v in self._cache.items()
                       if not (v[1].user_id == user_id and v[1].session_id != except_session)}

    def invalidate_user(self, user_id: int) -> None:
        self._cache = {k: v for k, v in self._cache.items() if v[1].user_id != user_id}

    async def list_sessions(self, user_id: int) -> list[DbSession]:
        async with self._sm() as s:
            return list((await s.execute(select(DbSession).where(DbSession.user_id == user_id, DbSession.revoked.is_(False),
                                                                  DbSession.expires_at > utcnow())
                                         .order_by(DbSession.last_seen_at.desc()))).scalars())

    async def verify_password_for(self, user_id: int, password: str) -> bool:
        async with self._sm() as s:
            u = await s.get(User, user_id)
            return bool(u and verify_password(u.password_hash, password))

    # -- TOTP ---------------------------------------------------------------------
    def _check_totp(self, u: User, code: str) -> int | None:
        if not u.totp_secret_enc:
            return None
        totp = pyotp.TOTP(self._box.decrypt(u.totp_secret_enc))
        code = code.strip().replace(" ", "")
        current = totp.timecode(utcnow())
        for step in (current - 1, current, current + 1):
            if step <= (u.totp_last_step or 0):
                continue      # replayed or older code
            if hmac.compare_digest(totp.generate_otp(step), code):
                return step
        return None

    async def begin_totp(self, user_id: int) -> dict:
        secret = pyotp.random_base32()
        async with self._sm() as s:
            u = await s.get(User, user_id)
            if u.totp_enabled:
                raise ValueError("two-factor authentication is already enabled")
            u.totp_secret_enc = self._box.encrypt(secret)
            await s.commit()
            uri = pyotp.TOTP(secret).provisioning_uri(name=u.username, issuer_name="JARVIS Trading")
        qr = segno.make(uri, error="m")
        return {"secret": secret, "otpauth_uri": uri, "qr_svg": qr.svg_inline(scale=5, dark="#e2e8f0", light=None)}

    async def enable_totp(self, user_id: int, code: str) -> None:
        async with self._sm() as s:
            u = await s.get(User, user_id)
            if not u.totp_secret_enc:
                raise ValueError("start two-factor setup first")
            step = self._check_totp(u, code)
            if step is None:
                raise ValueError("code did not match — check the time on your phone")
            u.totp_enabled = True
            u.totp_last_step = step
            await s.commit()
        self.invalidate_user(user_id)

    async def disable_totp(self, user_id: int) -> None:
        async with self._sm() as s:
            u = await s.get(User, user_id)
            u.totp_enabled = False
            u.totp_secret_enc = None
            u.totp_last_step = 0
            await s.commit()
        self.invalidate_user(user_id)

    async def verify_totp_for(self, user_id: int, code: str) -> bool:
        async with self._sm() as s:
            u = await s.get(User, user_id)
            if not u or not u.totp_enabled:
                return False
            step = self._check_totp(u, code)
            if step is None:
                return False
            u.totp_last_step = step
            await s.commit()
            return True
