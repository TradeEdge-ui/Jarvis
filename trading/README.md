# JARVIS — multi-agent AI trading command center

A self-hosted command center where **15 specialised AI agents** research markets, analyse them, propose trades,
check risk, size positions, verify the maths and execute — on the **internal paper broker** (live prices, simulated
fills) or a **broker sandbox** (OANDA fxTrade Practice, Alpaca Paper). You monitor, talk to and control it from a
desktop browser or your phone (installable PWA with push notifications and a voice assistant).

> **Paper trading and broker sandboxes only.** Live-money endpoints are refused in code
> (`assert_practice` / `assert_paper`). No result here is investment advice.

| | |
|---|---|
| ![Command Center](docs/img/command-center.jpg) | ![Phone](docs/img/mobile.jpg) |

## What it does

* **Real market data, no fabricated prices.** Coinbase Exchange WebSocket ticks + REST candles (Kraken as automatic
  fallback), CoinGecko market structure, SEC EDGAR financial statements, Crypto Fear & Greed, Forex Factory economic
  calendar, and news from CoinDesk, Cointelegraph, MarketWatch and the Federal Reserve. OANDA practice (FX, **XAU/USD**)
  and Alpaca (US equities) data appear when you add their keys.
* **15 interconnected agents** — Master Orchestrator, Market Research, Technical, Fundamental, Financial News, Market
  Sentiment, Trading Strategy, Simulated Execution, Risk Management, Capital Management, Profit & Loss, Mathematical
  Calculation, Market Clock, Backtesting & Testing, System Monitoring. Each has its own loop and inbox, persistent
  memory, and a transparent activity log; they talk over a message bus you can watch live
  ([docs/AGENTS.md](docs/AGENTS.md)).
* **An honest decision pipeline.** Analysts → Strategy (with an **evidence gate**: a strategy may only trade an
  instrument if its *walk-forward out-of-sample* results earn it) → Capital (sizing) → Risk (~20 deterministic checks)
  → Math (independent re-computation) → your mode policy (observe / supervised / hybrid / autonomous) → Execution.
  Every evaluation — including holds and rejections — is stored with its full rationale.
* **Risk controls that hold.** Stop-loss on every entry, take-profit and optional trailing stops, risk per trade,
  position/exposure/correlation limits, news blackout around high-impact releases, loss cooldown, daily loss limit
  (halts entries) and max drawdown (engages the **emergency stop**, optionally flattening). The emergency stop
  survives restarts and can only be released by an admin re-entering their password.
* **Backtesting** on real exchange history with next-bar fills, fees, slippage, a conservative stop-first intrabar rule,
  walk-forward validation and Monte Carlo — the same strategy code that runs live.
* **Approval center & push.** Trades outside your auto-execute band wait for approval on any device; approved trades
  are re-validated against live prices before execution. Web Push (VAPID) reaches your phone even when the app is closed.
* **Voice assistant.** Push-to-talk speech recognition and spoken replies in the browser; it answers from live data,
  explains decisions, reports performance, and executes commands after you confirm. With an `ANTHROPIC_API_KEY` it
  becomes a free-form Claude conversation over read-only tools (actions are still proposal + confirm).
* **Security.** Argon2id passwords, server-side sessions, CSRF tokens + origin checks, TOTP 2FA with replay
  protection, login throttling and lockout, viewer / trader / admin roles, strict CSP, and a **hash-chained audit log**
  that detects any edited or deleted record ([docs/SECURITY.md](docs/SECURITY.md)).

## Quick start (local)

Requires Python 3.11+ and Node 20+.

```bash
cd trading
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
(cd web && npm ci && npm run build)
JARVIS_ADMIN_USERNAME=owner JARVIS_ADMIN_PASSWORD='choose-a-long-passphrase' jarvis serve
```

Open http://127.0.0.1:8000 and sign in. (Without the two admin variables, the first visit asks for the one-time setup
token printed in the log and written to `data/setup-token.txt`.) Within a minute the agents are streaming prices,
scanning markets, reading news and evaluating candidates. `jarvis doctor` checks every data source.

## Run it 24/7 and use it from your phone

The recommended deployment is Docker Compose on any small VPS: JARVIS + PostgreSQL + Caddy (automatic HTTPS).

```bash
cd trading
cp .env.example .env        # set JARVIS_DOMAIN, JARVIS_SECRET_KEY, POSTGRES_PASSWORD, admin bootstrap
docker compose up -d --build
```

Then open `https://<your-domain>` on your phone → **Add to Home Screen** → Settings → Security → **Enable push on this
device**. Fly.io, Render and systemd recipes are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Configuration

Environment variables (secrets, keys, URLs) are documented in [`.env.example`](.env.example) and
[docs/CONFIGURATION.md](docs/CONFIGURATION.md). Trading mode, risk limits, watchlist, strategies, evidence gate and
notification preferences are changed live in **Settings** (audited).

| Optional key | Unlocks |
|---|---|
| `OANDA_API_TOKEN` + `OANDA_ACCOUNT_ID` (fxTrade **Practice**) | FX majors, XAU/USD, XAG/USD prices and sandbox execution |
| `ALPACA_API_KEY_ID` + `ALPACA_API_SECRET_KEY` (**Paper**) | US equities/ETFs prices and sandbox execution with bracket orders |
| `ANTHROPIC_API_KEY` | Claude-narrated decisions/briefings and free-form voice conversation (`claude-opus-5-5` by default) |
| `JARVIS_SEC_USER_AGENT` | SEC EDGAR fundamentals for US equities |

## Tests

```bash
cd trading && . .venv/bin/activate
pytest                      # 140 offline tests (real recorded market data, no network)
pytest -m live              # 5 live tests: real providers, 45 s live platform run, browser E2E
cd web && npm test          # frontend unit tests
```

What each suite proves, and what has *not* been verified, is in [docs/TESTING.md](docs/TESTING.md) and
[docs/STATUS.md](docs/STATUS.md).

## Documentation

[Architecture](docs/ARCHITECTURE.md) · [Agents](docs/AGENTS.md) · [Configuration](docs/CONFIGURATION.md) ·
[Deployment](docs/DEPLOYMENT.md) · [Security](docs/SECURITY.md) · [Testing](docs/TESTING.md) · [Status](docs/STATUS.md)

## Layout

```text
trading/
  jarvis/            backend package
    agents/          the 15 agents + supervisor runtime
    api/             FastAPI app, REST routes, WebSocket stream
    assistant/       voice/text assistant (intents + optional Claude tool loop)
    core/            message bus, audit chain, settings, notifications/push, emergency & approvals, lease
    db/              SQLAlchemy models + Alembic migrations (SQLite or PostgreSQL)
    intel/           news, sentiment, economic calendar, fear & greed, fundamentals
    market/          instruments, providers (Coinbase, Kraken, OANDA, Alpaca), market data service, calendars, indicators
    security/        authentication, sessions, TOTP, throttling, roles
    trading/         strategies, backtester, metrics, risk engine, sizing, portfolio, brokers (paper, OANDA, Alpaca)
  web/               React + TypeScript PWA (Vite, Tailwind, lightweight-charts, Framer Motion)
  tests/             pytest suites + recorded real-market fixtures
  deploy/            Caddyfile, fly.toml, render.yaml, systemd unit
  Dockerfile  docker-compose.yml  .env.example
```
