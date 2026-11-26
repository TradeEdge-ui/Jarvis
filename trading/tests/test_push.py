"""Web Push end to end at the protocol level: the real sender (pywebpush, RFC 8291 aes128gcm + RFC 8292 VAPID) posts
to a local push-service stand-in; the test decrypts the payload with the subscription's private key and verifies the
VAPID JWT signature with the server's public key."""
import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import http_ece
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from jarvis.db.models import PushSubscription


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def receiver(status=201):
    got = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            got["body"] = self.rfile.read(n)
            got["headers"] = {k.lower(): v for k, v in self.headers.items()}
            self.send_response(status)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, got


async def test_push_payload_is_encrypted_and_vapid_signed(app, monkeypatch):
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    srv, got = receiver()
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = os.urandom(16)
    async with app.sm() as s:
        sub = PushSubscription(user_id=1, endpoint=f"http://127.0.0.1:{srv.server_port}/send/abc", p256dh=b64u(pub), auth=b64u(auth))
        s.add(sub)
        await s.commit()
        await s.refresh(sub)
    payload = {"title": "Approval needed: BUY 0.1 BTC-USD", "body": "Confidence 0.71", "url": "/approvals?id=3"}
    assert await app.notifier.push_one(sub, payload)
    srv.shutdown()

    assert got["headers"]["content-encoding"] == "aes128gcm" and int(got["headers"]["ttl"]) > 0
    plain = http_ece.decrypt(got["body"], private_key=priv, auth_secret=auth, version="aes128gcm")
    assert json.loads(plain) == payload

    authz = got["headers"]["authorization"]
    assert authz.startswith("vapid ")
    parts = dict(p.strip().split("=", 1) for p in authz[len("vapid "):].split(","))
    assert parts["k"] == app.notifier.public_key
    header_b64, claims_b64, sig_b64 = parts["t"].split(".")
    claims = json.loads(unb64u(claims_b64))
    assert claims["aud"] == f"http://127.0.0.1:{srv.server_port}" and claims["sub"].startswith(("mailto:", "https://"))
    sig = unb64u(sig_b64)
    der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
    server_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(app.notifier.public_key))
    server_pub.verify(der, f"{header_b64}.{claims_b64}".encode(), ec.ECDSA(hashes.SHA256()))   # raises if forged


async def test_gone_subscriptions_are_pruned(app, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    srv, _ = receiver(status=410)
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    async with app.sm() as s:
        sub = PushSubscription(user_id=1, endpoint=f"http://127.0.0.1:{srv.server_port}/x", p256dh=b64u(pub), auth=b64u(os.urandom(16)))
        s.add(sub)
        await s.commit()
        await s.refresh(sub)
    assert not await app.notifier.push_one(sub, {"title": "t"})
    srv.shutdown()
    async with app.sm() as s:
        assert await s.get(PushSubscription, sub.id) is None
    assert app.notifier.push_stats["pruned"] == 1


async def test_vapid_key_is_stable_and_private_key_encrypted(app):
    from jarvis.db.models import SystemKV
    async with app.sm() as s:
        row = await s.get(SystemKV, "vapid_private_enc")
    assert "BEGIN PRIVATE KEY" not in row.value                    # stored encrypted
    from jarvis.core.notifications import Notifier
    n2 = Notifier(app.sm, app.hub, app.settings, app.box, "mailto:x@example.com")
    await n2.init_vapid()
    assert n2.public_key == app.notifier.public_key
