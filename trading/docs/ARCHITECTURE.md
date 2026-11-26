# Architecture

## One picture

```text
 phone / desktop browser (React PWA)  ──HTTPS──▶  Caddy (TLS)  ──▶  JARVIS process (FastAPI + uvicorn)
   REST /api/*  ·  WebSocket /api/ws  ·  Web Push ◀── push services (FCM / APNs / Mozilla)
                                                    │
        ┌───────────────────────────────────────────┼──────────────────────────────────────────────┐
        │  Agent runtime (Supervisor)                │   Services                                   │
        │   15 agents, each: cycle loop + inbox     │   MarketDataService  (Coinbase WS/REST,     │
        │   workers, persistent memory, activity    │     Kraken fallback, OANDA, Alpaca)         │
        │   log, heartbeat, auto-restart            │   News · EconomicCalendar · FearGreed ·      │
        │                                           │     Fundamentals (CoinGecko, SEC EDGAR)       │
        │   ◀──── MessageBus: publish / send /  ────▶│   BrokerRouter → PaperBroker | OANDA practice│
        │         request-reply (correlated)        │     | Alpaca paper                           │
        │                                           │   RiskEngine · Sizing · Portfolio · Metrics   │
        │                                           │   Emergency · Approvals · Notifier (push)     │
        │                                           │   Audit (hash chain) · Settings · Assistant   │
        └───────────────────────────────────────────┴──────────────────────────────────────────────┘
                                                    │
                           SQLite (dev) / PostgreSQL (prod) via SQLAlchemy 2 + Alembic
```

Everything runs in **one Python process** (asyncio). That keeps deployment to a single container, makes the agents'
inter-communication fast and observable, and avoids distributed-state bugs in the part of the system that places
orders. A database **lease** guarantees only one process runs the agents even if two instances are started (for
example during a rolling deploy); a second instance serves the API read-only until the lease frees up.

## Technology choices

| Choice | Why |
|---|---|
| Python 3.11+ · FastAPI · asyncio | Quant/indicator maths in numpy, first-class async I/O for many feeds, typed request validation |
| SQLAlchemy 2 (async) + Alembic | Same models on SQLite (zero-setup local) and PostgreSQL (production); versioned migrations run at start-up |
| One process, in-memory message bus | Low latency, no broker to operate; every message is still persisted and streamed (observable) |
| React 18 + TypeScript + Vite + Tailwind | Fast, typed UI; code-split per page; strict CSP (no inline scripts) |
| TradingView lightweight-charts | Professional canvas charts at ~50 KB gzipped |
| Web Push (VAPID) + PWA | Phone notifications and an installable app without app-store builds |
| Web Speech API | Speech recognition/synthesis in the browser — no audio leaves the device to a third-party STT by default |
| Anthropic Claude (optional) | Narration and free-form conversation; never in the trade-decision path |

## Data flow

1. **Market data.** `MarketDataService` keeps the latest quote and a candle series per (symbol, timeframe). Ticks from
   the Coinbase WebSocket update the forming bar of every series; at each bar boundary the official OHLCV is re-fetched
   by REST and persisted. A staleness guard polls REST quotes for any symbol silent for >10 s and falls back to Kraken
   if Coinbase fails. Quotes and candles are pushed to the UI (coalesced to ≤4/s per symbol).
2. **Agents** consume that data, the intelligence services and each other's outputs (see [AGENTS.md](AGENTS.md)).
3. **Decision pipeline** (Orchestrator, every new closed bar per candidate):

```text
 Research candidates + open positions
        │
        ├─▶ Technical  ─┐
        ├─▶ Fundamental ├─▶ Strategy (signals on closed bars + evidence gate + weights + vetoes)
        ├─▶ News       ─┤        │ hold → decision record (reasons) ■
        └─▶ Sentiment  ─┘        ▼
                              Capital (size: risk %, caps, rounding)      ── qty 0 → rejected_capital ■
                                 ▼
                              Risk (≈20 checks)                           ── fail → rejected_risk ■
                                 ▼
                              Math (independent re-computation)           ── fail → rejected_verification ■
                                 ▼
             mode policy: observe → signal_only ■ · supervised → approval · hybrid → auto or approval · autonomous → auto
                                 ▼
                              Execution → broker (paper / sandbox) → fill → P&L, notifications, audit
```

   Approvals are executed only after the Orchestrator re-runs Capital, Risk and Math at the current price.
4. **Execution.** The `BrokerRouter` sends entries to the configured venue (internal paper broker, or the OANDA/Alpaca
   sandbox for their instruments) and closes to whichever venue holds the position. The paper broker fills at the live
   ask/bid plus slippage, charges fees, and evaluates stop-loss / take-profit / trailing stops on every tick.
5. **Protection.** The Risk agent checks equity every 5 s: the daily-loss limit halts new entries for the UTC day; the
   max-drawdown limit engages the emergency stop (optionally flattening). The emergency stop is persisted and cancels
   resting orders and pending approvals.

## Persistence

| Table | Contents |
|---|---|
| users, sessions | accounts (argon2id hashes, encrypted TOTP seeds), hashed session tokens + CSRF tokens |
| audit_log | append-only SHA-256 hash chain of user, agent and system actions |
| settings, system_kv, runtime_lease | runtime settings (trading/risk/notifications/emergency), VAPID keys (encrypted), calendar cache, lease |
| agent_state, agent_memory, agent_logs, agent_messages | supervisor state, persistent agent memory, activity logs, every inter-agent message |
| candles | OHLCV history (served to backtests and to cold starts) |
| news | stories with instrument tags, sentiment, impact |
| decisions, approvals | every evaluation with reports, risk checks, verification, rationale; approval requests |
| orders, fills, positions, trades, accounts, portfolio_state, equity_snapshots | full trading ledger, high-water mark, minute equity |
| backtests | queued/finished backtests with metrics, equity curve and trades |
| notifications, push_subscriptions, voice_messages | notification history, device subscriptions, assistant conversations |

Logs and inter-agent messages are written by a batched single writer (1 s) so agents never block on the database.
Housekeeping (System Monitor, hourly) prunes old logs, messages, `hold` decisions and fine-grained candles.

## Real-time API

`GET /api/ws` (session cookie + origin check) sends a `snapshot` (account, positions, agents, quotes, health, clock,
research, technical, sentiment, briefing, counters, recent activity) and then events: `quote`, `candle` (subscribed),
`account`, `positions`, `agent.status`, `agent.log`, `agent.message`, `decision`, `order`, `fill`, `approval`,
`notification`, `system.health`, `clock`, `research`, `technical`, `sentiment`, `news`, `emergency`, `settings`,
`backtest`, `briefing`. Slow clients drop old events rather than slowing the engine.

The REST API is self-documented at `/api/docs` in development (disabled in production).

## Failure handling

| Failure | Behaviour |
|---|---|
| Agent cycle raises | logged with traceback, error counters, exponential back-off; loop keeps running |
| Agent loop crashes / hangs | Supervisor restarts the loop; System Monitor restarts agents with stale heartbeats or crash loops (max 5/h, then a critical alert) |
| WebSocket feed drops | reconnect with back-off; REST polling keeps prices fresh meanwhile |
| Coinbase unavailable | Kraken fallback for quotes and candles, marked "degraded" in the UI |
| Price older than 30 s | Risk agent refuses entries (`data_fresh`) |
| Broker sandbox unreachable | account marked disconnected; orders rejected with the venue's error; alert raised |
| Process restart | positions, orders, settings, emergency state, approvals, agent memory restored from the database |
| Two instances | lease: only one runs agents |
