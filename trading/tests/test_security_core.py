import asyncio

import pyotp
import pytest
from sqlalchemy import select, update

from jarvis.core.audit import AuditLog, redact
from jarvis.core.bus import AgentRequestError, MessageBus
from jarvis.core.crypto import SecretBox
from jarvis.core.settings_store import SettingsStore
from jarvis.db.base import make_engine, make_sessionmaker, run_migrations
from jarvis.db.models import AuditEntry, User
from jarvis.security.auth import AuthError, AuthService, LoginThrottle, role_at_least, validate_password


@pytest.fixture
async def sm(tmp_path):
    eng = make_engine(f"sqlite+aiosqlite:///{tmp_path / 's.db'}")
    await run_migrations(eng)
    yield make_sessionmaker(eng)
    await eng.dispose()


BOX = SecretBox(b"nOsDqJm0bQ0gq3t9f9rZ3o8w8n0X0xU1b2c3d4e5f6g=")


# ----------------------------------------------------------------------------- audit chain
async def test_audit_chain_verifies_and_detects_tampering(sm):
    log = AuditLog(sm)
    for i in range(5):
        await log.record("user", "owner", "settings.update", target="risk", details={"i": i, "password": "hunter2"})
    assert (await log.verify())["ok"]
    async with sm() as s:
        e = (await s.execute(select(AuditEntry).where(AuditEntry.id == 3))).scalar()
        assert '"***"' in e.details_json and "hunter2" not in e.details_json      # secrets redacted before hashing
        await s.execute(update(AuditEntry).where(AuditEntry.id == 3).values(action="settings.delete"))
        await s.commit()
    r = await log.verify()
    assert not r["ok"] and r["first_bad_id"] == 3 and r["reason"] == "content hash mismatch"


async def test_audit_detects_deleted_row(sm):
    log = AuditLog(sm)
    for i in range(4):
        await log.record("agent", "risk", "decision", details={"i": i})
    async with sm() as s:
        await s.delete(await s.get(AuditEntry, 2))
        await s.commit()
    r = await log.verify()
    assert not r["ok"] and r["first_bad_id"] == 3 and r["reason"] == "chain link mismatch"


def test_redaction_is_recursive():
    out = redact({"api_key": "x", "nested": {"token": "y", "ok": 1}, "list": [{"secret": "z"}]})
    assert out == {"api_key": "***", "nested": {"token": "***", "ok": 1}, "list": [{"secret": "***"}]}


# ----------------------------------------------------------------------------- authentication
def test_password_policy_and_roles():
    with pytest.raises(ValueError):
        validate_password("short")
    with pytest.raises(ValueError):
        validate_password("owner-is-my-password", "owner")
    with pytest.raises(ValueError):
        validate_password("aaaaaaaaaaaaaaaa")
    validate_password("correct-horse-battery-9", "owner")
    assert role_at_least("admin", "trader") and not role_at_least("viewer", "trader")


async def test_login_lockout_and_unknown_user(sm):
    auth = AuthService(sm, BOX)
    auth.throttle = LoginThrottle(per_ip=100, per_user=100)
    await auth.create_user("owner", "correct-horse-battery-9", "admin")
    with pytest.raises(AuthError):
        await auth.authenticate("nobody", "whatever-password", None, "1.1.1.1")
    for _ in range(8):
        with pytest.raises(AuthError):
            await auth.authenticate("owner", "wrong-password-123", None, "1.1.1.1")
    with pytest.raises(AuthError) as e:
        await auth.authenticate("owner", "correct-horse-battery-9", None, "1.1.1.1")
    assert e.value.status == 423          # locked even with the right password


async def test_login_throttle():
    t = LoginThrottle(per_ip=3, per_user=10, window=60)
    for _ in range(3):
        assert t.allowed("9.9.9.9", "a")
        t.hit("9.9.9.9", "a")
    assert not t.allowed("9.9.9.9", "b")


async def test_sessions_and_revocation(sm):
    auth = AuthService(sm, BOX)
    u = await auth.create_user("owner", "correct-horse-battery-9", "admin")
    token, csrf = await auth.create_session(u, "1.2.3.4", "pytest")
    ctx = await auth.resolve(token)
    assert ctx.username == "owner" and ctx.csrf_token == csrf
    assert await auth.resolve("forged-token") is None
    await auth.revoke(ctx.session_id)
    assert await auth.resolve(token) is None
    t2, _ = await auth.create_session(u, None, None)
    await auth.set_password(u.id, "another-long-passphrase-7")     # password change revokes all sessions
    assert await auth.resolve(t2) is None


async def test_totp_enable_login_and_replay_protection(sm):
    auth = AuthService(sm, BOX)
    u = await auth.create_user("owner", "correct-horse-battery-9", "admin")
    setup = await auth.begin_totp(u.id)
    assert "<svg" in setup["qr_svg"] and setup["otpauth_uri"].startswith("otpauth://totp/")
    totp = pyotp.TOTP(setup["secret"])
    await auth.enable_totp(u.id, totp.now())
    async with sm() as s:
        row = await s.get(User, u.id)
        assert row.totp_enabled and setup["secret"] not in (row.totp_secret_enc or "")   # stored encrypted
    with pytest.raises(AuthError):
        await auth.authenticate("owner", "correct-horse-battery-9", None, "1.1.1.1")     # code required
    # the code used to enable is now spent: replay must fail
    with pytest.raises(AuthError):
        await auth.authenticate("owner", "correct-horse-battery-9", totp.now(), "1.1.1.1")
    next_code = totp.at(totp.timecode(__import__("datetime").datetime.now()) * 30 + 30)
    ok = await auth.authenticate("owner", "correct-horse-battery-9", next_code, "1.1.1.1")
    assert ok.username == "owner"


# ----------------------------------------------------------------------------- bus
async def test_bus_request_reply_timeout_and_errors():
    bus = MessageBus()
    q = bus.register("echo")
    seen = []
    bus.add_tap(seen.append)

    async def worker():
        while True:
            m = await q.get()
            if m.topic == "boom":
                await bus.reply_error(m, "exploded", "echo")
            elif m.topic == "slow":
                continue
            else:
                await bus.reply(m, {"echo": m.payload["x"]}, "echo")
    task = asyncio.create_task(worker())
    try:
        assert (await bus.request("echo", "say", {"x": 5}, sender="t"))["echo"] == 5
        with pytest.raises(AgentRequestError):
            await bus.request("echo", "boom", {}, sender="t")
        with pytest.raises(asyncio.TimeoutError):
            await bus.request("echo", "slow", {}, sender="t", timeout=0.2)
        with pytest.raises(AgentRequestError):
            await bus.request("ghost", "x", {}, sender="t")
        assert {m.kind for m in seen} >= {"request", "reply"}
    finally:
        task.cancel()


async def test_bus_pubsub_patterns():
    bus = MessageBus()
    bus.subscribe("a", "news.*")
    bus.subscribe("b", "execution.fill")
    await bus.publish("news.item", {"t": 1}, sender="news")
    await bus.publish("execution.fill", {"q": 1}, sender="execution")
    assert bus.register("a").qsize() == 1 and bus.register("b").qsize() == 1


# ----------------------------------------------------------------------------- settings
async def test_settings_validation_and_persistence(sm):
    st = SettingsStore(sm)
    await st.load()
    assert st.trading.mode == "hybrid" and st.risk.max_drawdown_pct == 10.0
    with pytest.raises(Exception):
        await st.update("risk", {"risk_per_trade_pct": 50}, "owner")
    with pytest.raises(ValueError):
        await st.update("risk", {"not_a_field": 1}, "owner")
    with pytest.raises(Exception):
        await st.update("risk", {"min_stop_atr": 9, "max_stop_atr": 2}, "owner")
    v, changed = await st.update("trading", {"mode": "supervised", "watchlist": ["btc-usd", "BTC-USD", "eth-usd"]}, "owner")
    assert v.mode == "supervised" and v.watchlist == ["BTC-USD", "ETH-USD"] and "mode" in changed
    again = SettingsStore(sm)
    await again.load()
    assert again.trading.mode == "supervised"


# ----------------------------------------------------------------------------- supervisor recovery
async def test_supervisor_restarts_a_crashing_loop(app):
    from jarvis.agents.base import Agent
    from jarvis.agents.runtime import Supervisor

    class Flaky(Agent):
        name, title, interval = "flaky", "Flaky", 0.05
        calls = 0

        async def run_cycle(self):
            Flaky.calls += 1
            if Flaky.calls <= 3:
                raise RuntimeError("transient")

    sup = Supervisor(app, [Flaky(app)])
    await sup.start()
    await asyncio.sleep(0.8)
    a = sup.get("flaky")
    assert a.error_count >= 3 and a.run_count >= 1 and Flaky.calls > 3   # kept running after errors
    await sup.restart("flaky", "test")
    assert a.restarts == 1
    await sup.set_paused("flaky", True)
    n = Flaky.calls
    await asyncio.sleep(0.3)
    assert Flaky.calls == n                                             # paused: no cycles
    await sup.stop()


# ----------------------------------------------------------------------------- deployment configuration
def test_trusted_proxy_matching(tmp_path):
    from tests.conftest import make_config
    cfg = make_config(tmp_path, trusted_proxies="127.0.0.1, 10.0.0.0/8")
    assert cfg.is_trusted_proxy("127.0.0.1") and cfg.is_trusted_proxy("10.20.30.40")
    assert not cfg.is_trusted_proxy("192.168.1.5") and not cfg.is_trusted_proxy(None)
    assert not cfg.is_trusted_proxy("not-an-ip")
    assert make_config(tmp_path, trusted_proxies="*").is_trusted_proxy("203.0.113.7")


def test_production_refuses_unsafe_configuration(tmp_path):
    from tests.conftest import make_config
    weak = make_config(tmp_path, env="production", secret_key="change-me", public_url="http://jarvis.example.com")
    problems = " | ".join(weak.production_problems())
    assert "too weak" in problems and "https://" in problems and "Secure flag" in problems
    good = make_config(tmp_path, env="production", secret_key="k" * 8 + "Qx7_v2Lm9pZr4TbW1yNc8sHd3fGj6uKe",
                       public_url="https://jarvis.example.com")
    assert good.production_problems() == []
    assert make_config(tmp_path, env="production", secret_key=None, public_url="https://x.example.com"
                       ).production_problems() == ["JARVIS_SECRET_KEY is not set"]
