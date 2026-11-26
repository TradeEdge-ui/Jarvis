# Status

What is built, how each part was verified, and what has **not** been verified. Last updated 26 Nov 2026.

Legend: **Verified** = exercised end-to-end here on real data or real services · **Contract-tested** = implemented and
tested against the provider's documented request/response formats, but not run against the real service (no account
or key was available) · **Needs your account** = cannot be done from the development environment.

## Requirements

### User interface

| Requirement | Status | Evidence |
|---|---|---|
| Dark, futuristic, responsive UI (desktop, tablet, phone) | Verified | Browser E2E at 1440×900 and on an emulated phone; all 12 pages checked at iPad portrait/landscape with no horizontal overflow and no console errors |
| Central command center, real-time interactive charts | Verified | Live Coinbase candles and ticks; TradingView lightweight-charts with EMA overlays, timeframe switching, crosshair |
| Agent profiles, status, activity, analysis | Verified | E2E opens the 15-agent page and a profile; live activity log, memory and message trail |
| Portfolio, balance, equity, P&L, history, analytics | Verified | Paper-broker accounting tests (equity identity on every bar/tick); E2E manual order and close |
| Economic calendar and news feed | Verified | Live Forex Factory, CoinDesk, Cointelegraph, MarketWatch, Federal Reserve feeds in the live suite |
| Notifications and approval center | Verified | Pipeline tests (supervised and hybrid approvals, rejection); UI approve/reject. Approval expiry is implemented but not separately tested |
| Voice assistant interface | Verified (typed); speech depends on the browser | E2E sends a typed question and checks the live answer. Speech recognition and synthesis use the browser's Web Speech API and were not exercised with a real microphone |
| Smooth animations | Done | Framer Motion; not something tests measure |

### Agents (all 15)

| Requirement | Status | Evidence |
|---|---|---|
| Defined responsibilities, independent processing, inter-agent communication | Verified | [AGENTS.md](AGENTS.md); 45-second live run of the whole platform with all 15 agents and zero agent errors |
| Persistent memory, transparent activity logs | Verified | State-survives-restart tests; memory and logs visible per agent |
| Automatic error detection and recovery | Verified | Supervisor restarts a crashing loop (test). The System Monitor also restarts agents whose heartbeat stalls (implemented, not separately tested) |

### Trading system

| Requirement | Status | Evidence |
|---|---|---|
| Real-time market data | Verified | Coinbase REST + WebSocket, Kraken fallback (live suite) |
| Automated research, analysis, strategy evaluation, paper execution | Verified | Pipeline tests on recorded real data (entry → stop-loss exit, approvals, gate, emergency stop); live 45 s run |
| Position sizing and risk calculations | Verified | 27 risk/sizing tests; independent Math agent re-check on every proposal |
| Configurable stop-loss / take-profit simulation | Verified | Set by each strategy (ATR multiples) or per manual order; movable on open positions from the Portfolio page (API test + browser E2E); a stop can be moved but never removed; optional ATR trailing stops; paper-broker trigger tests |
| Historical backtesting and reports | Verified | Backtester with fees, slippage, walk-forward, Monte Carlo; oracle/random controls; UI reports |
| Broker sandbox integration | **Contract-tested** | OANDA fxTrade Practice and Alpaca Paper adapters (orders, brackets, close, reconciliation) tested against their documented formats; not run against real sandbox accounts. Add your keys and run `jarvis doctor` |
| Emergency stop, drawdown protection | Verified | Tests and E2E: engage, persist across restart, cancel orders/approvals, password-protected release |
| Execution limited to paper and sandbox | Verified | Live-money endpoints refused in code (test) |
| Respect market hours | Verified | NYSE holidays/early closes 2025–2027 match the published schedule; FX/metal sessions |

### Infrastructure

| Requirement | Status | Evidence |
|---|---|---|
| Runs continuously in the cloud | **Needs your account** | Docker image, Compose (PostgreSQL + Caddy HTTPS), Fly.io, Render and systemd recipes ([DEPLOYMENT.md](DEPLOYMENT.md)). The production stack (image + PostgreSQL 16 + Caddy TLS, `JARVIS_ENV=production`) was run here and passed the browser E2E 10/10 |
| Control from a smartphone | Verified on an emulated phone | Installable PWA, bottom navigation, voice dock; E2E mobile step. Not tried on a physical phone |
| Push notifications | Protocol verified | Payload encryption (RFC 8291) and VAPID signing verified by an independent decryptor and JWT check against a local push receiver. Delivery through Google/Apple/Mozilla push services needs a deployed HTTPS instance and a device |
| Persistent database | Verified | SQLite and PostgreSQL 16 (migrations, audit chain and production boot on PostgreSQL) |
| Secure authentication and authorization | Verified | Argon2id, sessions, CSRF/origin checks, TOTP, lockout, roles ([SECURITY.md](SECURITY.md)) |
| Audit logs for system and decisions | Verified | Hash-chained audit log with tamper detection; every decision stored with reports, checks and rationale |
| Language model (Claude) | **Contract-tested** | Tool loop, refusals, errors and the confirm-before-act rule tested with a fake client; not called with a real key. Requests opt in to the API's server-side refusal fallback; if the model is unavailable the assistant says so and its built-in commands keep working |

## Strategy evidence (honest expectations)

The Backtesting agent's walk-forward evaluation on **26 Nov 2026** (last 180 days of hourly Coinbase data, 70 %
in-sample / 30 % out-of-sample, 10 bps fees and 2 bps slippage per side):

* **35 of 40** instrument × strategy pairs lost money out-of-sample, including **every** pair on BTC, ETH, SOL and PAXG.
* The 5 pairs that pass the default gate (out-of-sample profit factor ≥ 1.0 over ≥ 5 trades) did so on 5–13 trades:
  MACD momentum on XRP (PF 1.04, 9 trades), LINK (1.42, 8), LTC (1.09, 8) and DOGE (3.48, 5), and Donchian breakout on
  ADA (1.11, 13). That is too few trades to call an edge.
* In-sample results did not survive: e.g. RSI reversion on BTC went from PF 3.47 in-sample to 0.18 out-of-sample,
  EMA trend on SOL from 2.98 to 0.47.

So **no strategy here has demonstrated a reliable edge**, and the platform says so: the evidence gate only lets the
few pairs with positive out-of-sample results trade, and expects few trades. The pairs change as the evaluation
re-runs every 6 hours. This is a paper-trading research and operations platform, not a source of profitable signals.
Results on the internal paper broker also flatter reality: fills are at the live bid/ask plus fixed slippage, with no
order-book depth or partial fills.

## Measured footprint

The production image with all 15 agents on live data (10 instruments, 1-hour bars):

| Phase | CPU (one core) | Memory |
|---|---|---|
| First ~40 s: walk-forward evaluation of 40 pairs | bursts up to ~75 % | ~130 MiB |
| Steady state | ~1–2 % | ~136 MiB |

A 1 vCPU / 1 GB instance is ample. The image is ~510 MB.

## Known limitations

* **Economic calendar**: the free Forex Factory feed covers the current week only, so blackouts know about releases
  from the current week; next week's appear when the feed rolls over.
* **NYSE calendar**: holidays and early closes are rule-based and verified for 2025–2027; unscheduled closures (e.g.
  national days of mourning) cannot be predicted.
* **News**: CNBC's feeds block automated clients and are not used. Sentiment is lexicon-based (VADER + finance terms),
  which is transparent but shallow.
* **CoinGecko** (crypto fundamentals) rate-limits its free API aggressively (HTTP 429), especially when several
  instances share an IP. The client retries with back-off; on failure the Fundamental agent keeps its last good data
  and the System Monitor shows the error.
* **Kraken fallback**: 6-hour candles are aggregated from 1-hour candles.
* **Crypto shorts** are off by default (`allow_short`), matching spot markets.
* **iOS push** works only for the home-screen app on iOS/iPadOS 16.4+. **Firefox** has no speech recognition (the
  assistant accepts typing).
* **SEC EDGAR fundamentals** require `JARVIS_SEC_USER_AGENT`. FX and metals have no fundamental coverage; the agent
  reports that instead of guessing.
* **One instance by design** (a database lease prevents two agent runtimes).

## How to verify the unverified parts yourself

1. Create an OANDA fxTrade **Practice** account and/or an Alpaca **Paper** account, put the keys in `.env`, restart,
   run `jarvis doctor`, add `XAU_USD`, `EUR_USD` or `SPY` to the watchlist, and set **Settings → Trading → execution
   venue** to `sandbox`.
2. Add `ANTHROPIC_API_KEY` and ask the assistant an open question ("why did you skip ETH?").
3. Deploy ([DEPLOYMENT.md](DEPLOYMENT.md)), install the app on your phone, enable push and use **Approvals → Send test**.
4. Run the browser E2E against your deployment: `node web/e2e/run-e2e.cjs https://<domain> <user> '<password>'`.
