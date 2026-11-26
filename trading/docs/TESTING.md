# Testing

Tests run against **real market data**: recorded Coinbase candles, real RSS snapshots, a real Forex Factory calendar
week, Crypto Fear & Greed and CoinGecko responses (`tests/fixtures/`). Nothing is synthesised to make a strategy look
good. In the offline suite, an autouse guard (`respx`) blocks every network call that is not served by a recorded
fixture, so a test cannot pass by accidentally reaching the internet.

## Running

```bash
cd trading && . .venv/bin/activate
pytest                     # offline suite: 140 tests, about 40 s
pytest -m live             # live suite: 5 tests against real providers, about 75 s
cd web && npm run typecheck && npm test && npm run build
```

The browser E2E (part of the live suite) needs Node, a built UI (`npm run build`) and the Node `playwright` package
with Chromium. It can also run against any deployed instance:

```bash
node web/e2e/run-e2e.cjs https://jarvis.example.com <admin-user> '<password>' [screenshot-dir]
```

Set `E2E_IGNORE_HTTPS=1` for a staging server with a self-signed certificate. Run it against a fresh paper account:
it places and closes a small paper order, and toggles and restores the trading mode.

## What each suite proves

| File | Tests | Proves |
|---|---|---|
| `test_indicators.py` | 17 | SMA, EMA, RSI and ATR (Wilder), MACD, Bollinger (population σ), ADX/DMI, Stochastic, Donchian match reference formulas on real BTC data; no indicator looks ahead (values for bar *i* never change when later bars are appended) |
| `test_backtest.py` | 20 | Strategy signals are causal; equity = start + realised + unrealised (net of fees) on every bar; costs strictly reduce performance; risk per trade is respected at entry; stop is assumed before target inside one bar; walk-forward returns both segments; metric formulas on known values; **controls**: an oracle that peeks one bar ahead is profitable and a random strategy loses to costs, so the engine neither hides nor invents edge |
| `test_paper_broker.py` | 10 | Market fills at ask/bid + slippage with fees; round-trip P&L and trade records; stop-loss, take-profit and trailing stops trigger on ticks and fill at or through the level; short accounting; flipping through zero; rejections; resting limit orders; state survives a restart |
| `test_risk_sizing.py` | 27 | A clean proposal passes; each context rejection (e-stop, closed market, stale data, news blackout, cooldown, …) and proposal rejection (stop side, R:R, ATR band, volatility) fires; position, exposure and correlation caps; daily-loss halt and drawdown protection; fixed-fractional sizing and rounding; caps; volatility and Kelly sizing only scale down |
| `test_calendar.py` | 9 | NYSE holidays match the published 2025–2027 schedules, weekend-observance rules, early closes, Easter; NYSE session status; FX/metal weekend and daily breaks; FX centres report local business hours |
| `test_intel.py` | 7 | Sentiment lexicon direction; RSS parsing, instrument tagging (word boundaries), de-duplication and sentiment; custom feed specs; economic-calendar parsing, upcoming events and blackout windows; Fear & Greed and fundamentals scoring are explainable |
| `test_sandbox_adapters.py` | 5 | **Live-money endpoints are refused** for OANDA and Alpaca; OANDA market order with bracket and close, OANDA rejection handling, OANDA stop/target modification (a removed target is cancelled) and Alpaca bracket-order fill, against the documented API request/response formats (mocked HTTP) |
| `test_pipeline.py` | 7 | The whole agent runtime on recorded BTC/ETH/SOL data: autonomous entry then stop-loss exit; supervised mode requires and honours approval; rejection; the evidence gate holds unproven strategies; emergency stop blocks entries and persists; flatten closes everything; hybrid routes by confidence and risk |
| `test_security_core.py` | 14 | Audit hash chain verifies and detects edited and deleted rows; recursive redaction; password policy and roles; lockout; throttling; session revocation; TOTP enrolment, login and replay protection; message-bus request/reply, timeouts and errors; settings validation and persistence; supervisor restarts a crashing loop; trusted-proxy matching; production refuses unsafe configuration |
| `test_api.py` | 16 | Through the HTTP API: public health is minimal; security headers; CSRF and origin enforcement; session endpoint and logout; a viewer is refused settings, emergency stop and the audit log; settings changes are validated, audited and applied; emergency stop with password-protected release; manual orders pass the risk engine; editing a position's stop/target changes only what was sent and never removes the stop; deterministic voice flow; market endpoints; backtest jobs; WebSocket snapshot and live updates; WebSocket requires a session; first-run setup; production refuses unsafe config |
| `test_assistant_llm.py` | 5 | Claude tool loop with a fake client: tools execute and results return; tool errors go back to the model instead of crashing; refusals and connection errors are handled; actions the model proposes require the owner's confirmation; a viewer cannot have actions proposed |
| `test_push.py` | 3 | Web Push payloads are encrypted (RFC 8291, decrypted by an independent implementation) and VAPID-signed (JWT verified); expired subscriptions are pruned; the VAPID key is stable and stored encrypted |
| `test_live.py` *(live)* | 4 | Real Coinbase REST candles and WebSocket ticker; Kraken fallback; every intelligence source; the full platform with all 15 agents on live data for 45 seconds with no agent errors |
| `test_e2e_browser.py` *(live)* | 1 | Boots `jarvis serve` on live data and drives the real UI in Chromium through 10 steps (below) |

Frontend unit tests (`web/src/lib/lib.test.ts`, 5 tests) cover price, money and duration formatting and the live store
(snapshot, streamed quotes with direction, approvals, notifications, toasts).

### Browser E2E steps

1. A wrong password is rejected.
2. Login reaches the live Command Center (account and live prices render).
3. The Agents page lists 15 agents and opens a profile.
4. The assistant answers from live data ("what is the price of bitcoin").
5. Emergency stop engages, and release requires the password.
6. A settings change is applied live.
7. A manual paper order passes the risk engine; its stop is moved and its target removed in the position editor
   (checked against the server); then it is closed.
8. The audit chain verifies in the UI.
9. Mobile layout: bottom navigation and voice dock, no horizontal overflow.
10. No unexpected console errors or CSP violations on any page visited.

## Continuous integration

[`.github/workflows/trading.yml`](../../.github/workflows/trading.yml) runs on changes under `trading/`:

| Job | Does |
|---|---|
| backend | Offline suite on Python 3.11 and 3.13 |
| postgres | Migrations, user creation and audit verification on PostgreSQL 16; boots in production mode and signs in |
| frontend | `npm ci`, typecheck, Vitest, production build |
| docker | Builds the image, runs it in production mode, checks it serves the UI and runs as a non-root user |
| live | Weekly and on demand: the live suite including the browser E2E |

## Results (26 Nov 2026)

| Run | Result |
|---|---|
| Offline suite, Python 3.13 and 3.11 | 140 passed (each) |
| Live suite (real Coinbase, Kraken, news, calendar, sentiment; 45 s platform run; browser E2E) | 5 passed. In the final run 4 passed and `test_intelligence_sources` failed on a CoinGecko HTTP 429 rate limit (several local instances were polling it at once); it passed when re-run alone |
| Frontend typecheck, Vitest, build | clean, 5 passed, built |
| Every CI job's commands, run locally (PostgreSQL 16 container, Docker image) | passed |
| Browser E2E against the production stack (Docker image, PostgreSQL 16, Caddy TLS, `JARVIS_ENV=production`) | 10/10 |

Not covered by automated tests: real OANDA/Alpaca sandbox accounts and the real Claude API (no keys were available;
adapters are tested against their documented formats, the model loop against a fake client), delivery through
Google/Apple/Mozilla push services, and speech recognition with a real microphone. See [STATUS.md](STATUS.md).
