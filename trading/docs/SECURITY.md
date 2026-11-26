# Security

JARVIS controls trading accounts and is meant to be reachable from your phone over the internet, so it is built to be
safe to expose behind HTTPS. This page describes what protects it, what it assumes, and what you should do.

## Trading safety

* **No live-money execution.** The OANDA adapter accepts only the fxTrade **Practice** host and the Alpaca adapter only
  `paper-api.alpaca.markets`; any other endpoint raises before a request is sent (`assert_practice`, `assert_paper`,
  covered by `test_live_endpoints_are_refused`). The internal paper broker never leaves the process.
* **Deterministic risk path.** Every order (agent, approval, manual or voice) goes through the same risk engine, an
  independent mathematical re-check and the mode policy. Approved trades are re-validated at the current price before
  execution. The language model is never in this path.
* **Emergency stop.** Any trader can engage it (button, assistant, or automatically on max drawdown). It cancels resting
  orders and pending approvals, optionally flattens, persists across restarts, and can only be released by an
  **admin re-entering their password** (plus a 2FA code when enabled) — never by the assistant.

## Authentication and sessions

| Control | Implementation |
|---|---|
| Passwords | Argon2id (`argon2-cffi`). Minimum 12 characters, must not contain the username, not trivially repetitive |
| Brute force | Per-IP and per-username sliding-window throttling; account lockout for 15 minutes after 8 failed attempts; constant-time comparison against a dummy hash for unknown users |
| Two-factor | TOTP (RFC 6238) with QR enrolment; seeds encrypted at rest (Fernet); a code cannot be replayed within its window |
| Sessions | Random 256-bit tokens, stored only as SHA-256 hashes, server-side revocable (list and revoke from **Settings → Security**). Changing a password signs out every other session (the current device gets a fresh token); `jarvis set-password` signs out all of them. Lifetime `JARVIS_SESSION_TTL_HOURS` (72) |
| Cookies | Session cookie `HttpOnly`, `SameSite=Lax`, `Secure` in production. CSRF cookie `SameSite=Strict` |
| CSRF | Every state-changing request needs the `X-CSRF-Token` header matching the session's token, and an allowed `Origin` |
| WebSocket | Requires a valid session cookie and an allowed origin |
| First run | Admin created from environment variables, or claimed with a one-time setup token from the server log / data directory |

## Authorization

| Role | Can |
|---|---|
| `viewer` | See everything except users and the audit log; talk to the assistant (read-only answers); manage their own push devices, password, 2FA and sessions |
| `trader` | + place and close paper/sandbox orders, change stops/targets, approve or reject trades, run evaluations and backtests, **engage** the emergency stop |
| `admin` | + change settings, manage users, pause/resume/restart agents, release the emergency stop, reset the paper account, read and verify the audit log |

Of the 74 API routes, all but health, login, first-run setup and the session probe require a session and a minimum
role on the server; the WebSocket checks the session cookie and origin itself (`test_roles_are_enforced`,
`test_websocket_requires_session`). The assistant applies the same roles:
an action it proposes is executed only after the requesting user confirms it, and the role is checked again at
execution. Pending actions belong to the user who asked.

## Transport and browser hardening

* HTTPS terminated by Caddy (automatic certificates), Fly, Render or your proxy; `Strict-Transport-Security` when
  cookies are Secure.
* `Content-Security-Policy`: `default-src 'self'; script-src 'self'` (no inline or third-party scripts),
  `frame-ancestors 'none'`, `object-src 'none'`, `connect-src` limited to the app's own origin and WebSocket.
* `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: same-origin`,
  `Cross-Origin-Opener-Policy: same-origin`, `Permissions-Policy` (microphone only for the app itself).
* API responses are `Cache-Control: no-store`. Interactive API docs are disabled in production.
* `X-Forwarded-*` headers are honoured only from `JARVIS_TRUSTED_PROXIES`.

## Secrets

* `JARVIS_SECRET_KEY` is required in production; the server refuses to start with a missing or weak key, a non-HTTPS
  public URL, or cookies without the Secure flag.
* Stored secrets (TOTP seeds, the VAPID private key) are encrypted with a key derived from it.
* Broker and API keys are read from the environment only. They are never stored in the database, returned by the API,
  logged or written to the audit log (the audit writer recursively masks fields named like passwords, secrets,
  tokens, API keys, cookies and 2FA codes before hashing).
* Push payloads are end-to-end encrypted (RFC 8291) and signed with VAPID (RFC 8292).

## Audit log

Every security-relevant action is appended to `audit_log`: logins and failures, session revocation, user management
(including from the command line), settings changes with old → new values, orders, approvals, emergency stop and
release, agent control, paper resets. Each entry stores the SHA-256 of the previous entry, so editing or deleting any
row breaks the chain. `jarvis verify-audit` (or **System → Audit log → Verify chain**) reports the first bad entry
(`test_audit_chain_verifies_and_detects_tampering`, `test_audit_detects_deleted_row`). The chain detects tampering;
it does not prevent someone with database access from rewriting the whole chain, so keep off-site backups.

## The language model

With `ANTHROPIC_API_KEY` set, the assistant sends your question, recent conversation and read-only tool results
(prices, positions, decisions, news) to Anthropic's API. It cannot place orders, change settings or release the
emergency stop. It can only *propose* an action, which you must confirm. Remove the key to keep all conversation local
(the deterministic assistant answers from live data without any external model).

## Your responsibilities

1. Use a long unique admin password and **enable 2FA** on every account that can trade.
2. Give other people `viewer` accounts unless they need more.
3. Keep `.env` / `/etc/jarvis.env` readable only by root and the service (`chmod 600`), and never commit it.
4. Back up the database and the secret key (separately).
5. Update regularly (`git pull && docker compose up -d --build`).
6. Prefer private access (Tailscale, [DEPLOYMENT.md](DEPLOYMENT.md#e-private-access-with-tailscale-no-public-exposure))
   if you do not need the app on the open internet.
7. Claim a fresh instance immediately: until the first admin exists, anyone who can read the server log can use the
   setup token. Setting `JARVIS_ADMIN_PASSWORD` avoids this window.

## Reporting a problem

Open a private security advisory on the repository rather than a public issue.
