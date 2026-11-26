"""HTTP API + WebSocket through the real ASGI app (lifespan, agents, security middleware)."""
import time

import pytest
from fastapi.testclient import TestClient

from jarvis.api.app import create_app
from jarvis.app_state import AppState
from tests.conftest import ReplayProvider, make_config

PW = "correct-horse-battery-9"


@pytest.fixture
def client(tmp_path):
    cfg = make_config(tmp_path, start_agents=True)
    state = AppState(cfg, providers={"coinbase": ReplayProvider()})
    with TestClient(create_app(cfg, state)) as c:
        c.state = state
        login(c, "owner", PW)
        put(c, "/api/settings/trading", {"watchlist": ["BTC-USD", "ETH-USD", "SOL-USD"]})
        yield c


def login(c, user, pw, code=None):
    r = c.post("/api/auth/login", json={"username": user, "password": pw, "totp_code": code})
    assert r.status_code == 200, r.text
    return r.json()["user"]


def csrf(c):
    return {"X-CSRF-Token": c.cookies.get("jarvis_csrf")}


def post(c, url, body=None):
    return c.post(url, json=body or {}, headers=csrf(c))


def put(c, url, body):
    r = c.put(url, json=body, headers=csrf(c))
    assert r.status_code == 200, r.text
    return r.json()


def inject(c, symbol, price):
    from jarvis.market.providers.base import Quote
    q = Quote(symbol, price * 0.99995, price * 1.00005, price, time.time(), "coinbase")
    c.portal.call(c.state.market.inject_quote, q)


def test_health_is_public_and_minimal(client):
    client.cookies.clear()
    r = client.get("/api/health")
    assert r.status_code == 200 and set(r.json()) == {"status", "version", "runtime", "system"}
    assert client.get("/api/portfolio").status_code == 401


def test_security_headers(client):
    r = client.get("/api/health")
    h = r.headers
    assert "script-src 'self'" in h["content-security-policy"] and "frame-ancestors 'none'" in h["content-security-policy"]
    assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff"
    assert h["cache-control"] == "no-store"


def test_csrf_and_origin_enforced(client):
    assert client.post("/api/system/emergency-stop", json={}).status_code == 403            # no CSRF header
    r = client.post("/api/system/emergency-stop", json={}, headers={**csrf(client), "Origin": "https://evil.example"})
    assert r.status_code == 403 and "cross-origin" in r.text
    r = client.post("/api/auth/login", json={"username": "owner", "password": PW}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_session_endpoint_and_logout(client):
    assert client.get("/api/auth/session").json()["user"]["username"] == "owner"
    assert post(client, "/api/auth/logout").status_code == 200
    assert client.get("/api/auth/session").json()["user"] is None
    assert client.get("/api/auth/me").status_code == 401


def test_roles_are_enforced(client):
    assert post(client, "/api/users", {"username": "watcher", "password": "blue-falcon-river-42", "role": "viewer"}).status_code == 200
    login(client, "watcher", "blue-falcon-river-42")
    assert client.get("/api/portfolio").status_code == 200
    assert client.put("/api/settings/risk", json={"risk_per_trade_pct": 2}, headers=csrf(client)).status_code == 403
    assert post(client, "/api/system/emergency-stop", {"reason": "x"}).status_code == 403
    assert client.get("/api/audit").status_code == 403


def test_settings_update_is_validated_audited_and_applied(client):
    r = client.put("/api/settings/risk", json={"risk_per_trade_pct": 99}, headers=csrf(client))
    assert r.status_code == 422
    out = put(client, "/api/settings/risk", {"risk_per_trade_pct": 0.5, "max_open_positions": 3})
    assert set(out["changed"]) == {"risk_per_trade_pct", "max_open_positions"}
    assert client.get("/api/settings").json()["risk"]["risk_per_trade_pct"] == 0.5
    entries = client.get("/api/audit?action=settings").json()["entries"]
    assert entries and entries[0]["target"] == "risk"
    assert client.get("/api/audit/verify").json()["ok"]


def test_emergency_stop_engage_and_password_protected_release(client):
    r = post(client, "/api/system/emergency-stop", {"reason": "test", "flatten": False})
    assert r.status_code == 200 and r.json()["engaged"]
    assert post(client, "/api/system/emergency-release", {"password": "wrong-password"}).status_code == 403
    r = post(client, "/api/system/emergency-release", {"password": PW})
    assert r.status_code == 200 and not r.json()["engaged"]


def test_manual_order_goes_through_risk_engine(client):
    inject(client, "ETH-USD", 1700.0)
    r = post(client, "/api/orders", {"symbol": "ETH-USD", "side": "buy", "qty": 1})            # no stop-loss
    assert r.status_code == 422 and "stop_loss" in r.text
    r = post(client, "/api/orders", {"symbol": "ETH-USD", "side": "buy", "qty": 100, "stop_loss": 1650})
    assert r.status_code == 422 and "position_size" in r.text                                  # $170k > 20 %
    r = post(client, "/api/orders", {"symbol": "ETH-USD", "side": "buy", "qty": 2, "stop_loss": 1650, "take_profit": 1800})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "filled"
    pos = client.get("/api/portfolio").json()["positions"]
    assert pos[0]["symbol"] == "ETH-USD" and pos[0]["qty"] == 2 and pos[0]["stop_loss"] == 1650
    r = client.patch("/api/portfolio/positions/ETH-USD/protection", json={"stop_loss": 1800}, headers=csrf(client))
    assert r.status_code == 422                                                                  # stop above price
    assert post(client, "/api/portfolio/positions/ETH-USD/close").status_code == 200
    assert client.get("/api/trades").json()["trades"][0]["exit_reason"] == "close"



def test_position_protection_edits_are_partial_and_keep_a_stop(client):
    inject(client, "ETH-USD", 1700.0)
    r = post(client, "/api/orders", {"symbol": "ETH-USD", "side": "buy", "qty": 2, "stop_loss": 1650, "take_profit": 1800})
    assert r.status_code == 200, r.text
    url = "/api/portfolio/positions/ETH-USD/protection"

    def levels():
        p = client.get("/api/portfolio").json()["positions"][0]
        return p["stop_loss"], p["take_profit"]

    r = client.patch(url, json={"stop_loss": 1660}, headers=csrf(client))          # move only the stop
    assert r.status_code == 200 and r.json() == {"ok": True, "stop_loss": 1660, "take_profit": 1800}
    assert levels() == (1660, 1800)                                              # target untouched
    assert client.patch(url, json={"take_profit": 1820}, headers=csrf(client)).status_code == 200
    assert levels() == (1660, 1820)
    r = client.patch(url, json={"stop_loss": None}, headers=csrf(client))
    assert r.status_code == 422 and "not removed" in r.text                       # a stop is mandatory
    assert client.patch(url, json={"take_profit": 1650}, headers=csrf(client)).status_code == 422   # below price
    assert client.patch(url, json={}, headers=csrf(client)).status_code == 422
    assert client.patch(url, json={"take_profit": None}, headers=csrf(client)).status_code == 200   # remove target
    assert levels() == (1660, None)
    assert client.patch("/api/portfolio/positions/BTC-USD/protection", json={"stop_loss": 1}, headers=csrf(client)).status_code == 404
    entries = client.get("/api/audit").json()["entries"]
    changes = [e for e in entries if e["action"] == "position.protection"]
    assert len(changes) == 3 and changes[0]["details"]["take_profit"] == [1820, None]

def test_voice_assistant_deterministic_flow(client):
    inject(client, "BTC-USD", 60500.0)
    r = post(client, "/api/voice/command", {"text": "Jarvis, what's the price of bitcoin?"}).json()
    assert r["intent"] == "price" and "60,500" in r["text"]
    r = post(client, "/api/voice/command", {"text": "is the stock market open"}).json()
    assert r["intent"] == "hours" and "NYSE" in r["text"]
    r = post(client, "/api/voice/command", {"text": "emergency stop"}).json()
    assert r["confirm"] and not client.portal.call(lambda: _engaged(client.state))
    r = post(client, "/api/voice/command", {"text": "confirm"}).json()
    assert "Emergency stop engaged" in r["text"] and client.state.settings.emergency.engaged
    r = post(client, "/api/voice/command", {"text": "resume trading"}).json()
    assert "password" in r["text"] and client.state.settings.emergency.engaged             # never released by voice
    r = post(client, "/api/voice/command", {"text": "switch to observe mode"}).json()
    assert r["confirm"]
    r = post(client, "/api/voice/confirm", {"id": r["confirm"]["id"], "accept": False}).json()
    assert r["text"] == "Cancelled." and client.state.settings.trading.mode != "observe"
    hist = client.get("/api/voice/history").json()["messages"]
    assert len(hist) >= 10 and hist[-1]["role"] == "assistant"


async def _engaged(state):
    return state.settings.emergency.engaged


def test_market_endpoints(client):
    r = client.get("/api/market/candles?symbol=BTC-USD&tf=1h&limit=100").json()
    assert len(r["candles"]) == 100 and r["source"] == "coinbase"
    assert client.get("/api/market/candles?symbol=NOPE&tf=1h").status_code == 404
    assert client.get("/api/market/candles?symbol=BTC-USD&tf=7m").status_code == 422
    insts = client.get("/api/market/instruments").json()
    assert any(i["symbol"] == "PAXG-USD" for i in insts["instruments"])
    a = client.get("/api/market/analysis/BTC-USD").json()
    assert a["technical"]["agent"] == "technical" and "summary" in a["news"]
    clock = client.get("/api/market/clock").json()
    assert set(clock["sessions"]) == {"crypto", "fx", "metal", "nyse"}


def test_backtest_job_runs(client):
    r = post(client, "/api/backtests", {"symbol": "BTC-USD", "strategy": "ema_trend", "timeframe": "1h", "days": 60})
    assert r.status_code == 200
    bid = r.json()["id"]
    for _ in range(100):
        b = client.get(f"/api/backtests/{bid}").json()
        if b["status"] in ("done", "failed"):
            break
        time.sleep(0.1)
    assert b["status"] == "done", b.get("error")
    assert b["metrics"]["bars"] > 0 and "walk_forward" in b["metrics"] and len(b["equity_curve"]) > 1


def test_websocket_snapshot_and_live_updates(client):
    with client.websocket_connect("/api/ws") as ws:
        first = ws.receive_json()
        assert first["topic"] == "snapshot"
        snap = first["data"]
        assert len(snap["agents"]) == 15 and snap["account"]["equity"] > 0 and "emergency" in snap
        inject(client, "SOL-USD", 71.25)
        for _ in range(50):
            m = ws.receive_json()
            if m["topic"] == "quote" and m["data"]["symbol"] == "SOL-USD":
                assert m["data"]["mid"] == pytest.approx(71.25)
                break
        else:
            pytest.fail("no live quote received")


def test_websocket_requires_session(tmp_path, client):
    client.cookies.clear()
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/ws") as ws:
            ws.receive_json()


def test_first_run_setup_flow(tmp_path):
    cfg = make_config(tmp_path, admin_username=None, admin_password=None)
    state = AppState(cfg, providers={"coinbase": ReplayProvider()})
    with TestClient(create_app(cfg, state)) as c:
        assert c.get("/api/auth/setup-status").json()["needs_setup"]
        assert c.post("/api/auth/setup", json={"setup_token": "wrong-token-123", "username": "boss", "password": PW}).status_code == 403
        token = (cfg.data_dir / "setup-token.txt").read_text().strip()
        r = c.post("/api/auth/setup", json={"setup_token": token, "username": "boss", "password": PW})
        assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
        assert c.post("/api/auth/setup", json={"setup_token": token, "username": "second", "password": PW}).status_code == 409
        assert not (cfg.data_dir / "setup-token.txt").exists()


def test_production_refuses_unsafe_config(tmp_path):
    cfg = make_config(tmp_path, env="production", public_url="http://insecure.example")
    with pytest.raises(RuntimeError):
        with TestClient(create_app(cfg, AppState(cfg, providers={"coinbase": ReplayProvider()}))):
            pass
