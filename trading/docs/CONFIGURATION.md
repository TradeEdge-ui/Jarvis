# Configuration

JARVIS has two layers of configuration:

| Layer | Where | Changed by | Takes effect |
|---|---|---|---|
| **Process configuration**: secrets, keys, URLs, database, ports | environment variables or a `.env` file ([`.env.example`](../.env.example)) | whoever runs the server | on restart |
| **Runtime settings**: trading mode, watchlist, strategies, risk limits, notifications | the database; edited in **Settings** (admin) or `PUT /api/settings/{trading,risk,notifications}` | an admin, in the UI | immediately; every change is audited with old → new values |

## Environment variables

Prefix `JARVIS_` unless noted. A `.env` file in the working directory is read automatically. Put each comment on its own
line: systemd's `EnvironmentFile` does not strip inline comments.

### Deployment

| Variable | Default | Meaning |
|---|---|---|
| `JARVIS_ENV` | `development` | `development` or `production`. Production refuses to start with unsafe settings (below) and disables `/api/docs`. |
| `JARVIS_SECRET_KEY` | dev: generated into `<data>/secret.key` | Server secret, required in production (32+ random characters). Sessions, CSRF tokens and the encryption of TOTP seeds and VAPID keys derive from it, so keep it stable. |
| `JARVIS_PUBLIC_URL` | — | Public HTTPS URL, e.g. `https://jarvis.example.com`. Used for origin checks, Secure cookies and push. Required in production. |
| `JARVIS_DATA_DIR` | `./data` | SQLite database, dev secret, setup token. Mount a volume here in containers. |
| `JARVIS_DATABASE_URL` | SQLite in the data dir | e.g. `postgresql+asyncpg://user:pass@host:5432/jarvis`. `postgres://` and `postgresql://` URLs are converted automatically. Migrations run at start-up. |
| `JARVIS_HOST` / `JARVIS_PORT` | `127.0.0.1` / `8000` | Bind address. The Docker image uses `0.0.0.0`. |
| `JARVIS_TRUSTED_PROXIES` | `127.0.0.1` | Peers whose `X-Forwarded-For`/`-Proto` headers are believed: `*`, IPs or CIDRs (comma list). Set it to your reverse proxy; `*` only when nothing but the proxy can reach the app (compose, Fly, Render). |
| `JARVIS_ALLOWED_ORIGINS` | — | Extra browser origins allowed to call the API (comma list). |
| `JARVIS_COOKIE_SECURE` | true when `PUBLIC_URL` is https | Override the cookies' `Secure` flag. |
| `JARVIS_SESSION_TTL_HOURS` | `72` | Session lifetime. |
| `JARVIS_TIMEZONE` | `UTC` | Display time zone (IANA name). Market hours are always computed in each venue's own time zone. |
| `JARVIS_LOG_LEVEL` | `INFO` | Python log level. |
| `JARVIS_WEB_DIST` | packaged UI or `./web/dist` | Directory of the built UI. |

**Production refuses to start** (and `jarvis doctor` reports it) when `JARVIS_SECRET_KEY` is missing or weak (under
32 characters, or a `change…` placeholder), when `JARVIS_PUBLIC_URL` is missing or not `https://`, or when cookies would
be sent without the `Secure` flag.

### First admin

| Variable | Meaning |
|---|---|
| `JARVIS_ADMIN_USERNAME`, `JARVIS_ADMIN_PASSWORD` | Create this admin on start-up **only while the user table is empty**. Password: 12+ characters, must not contain the username. |
| `JARVIS_SETUP_TOKEN` | Without the two variables above, the first visit asks for a one-time setup token. It is printed to the log and written to `<data>/setup-token.txt` (mode 600). Set this variable to choose it yourself. |

Later accounts are created in **Settings → Users** or with `jarvis create-user`.

### Engine

| Variable | Default | Meaning |
|---|---|---|
| `JARVIS_START_AGENTS` | `true` | Run the 15-agent runtime in this process. `false` serves the UI and API only. |
| `JARVIS_LIVE_DATA` | `true` | Connect to real market data. |
| `JARVIS_PAPER_STARTING_BALANCE` | `100000` | Starting cash of the internal paper account (also resettable by an admin in Settings). |
| `JARVIS_BASE_CURRENCY` | `USD` | Account currency. |
| `JARVIS_CRYPTO_PROVIDER` | `coinbase` | `coinbase` or `kraken`. |
| `JARVIS_CRYPTO_FALLBACK_PROVIDER` | `kraken` | `kraken`, `coinbase` or `none`. |

### Optional keys (standard names, no prefix needed)

| Variable | Unlocks |
|---|---|
| `OANDA_API_TOKEN`, `OANDA_ACCOUNT_ID` | **fxTrade Practice** account: prices and sandbox execution for EUR_USD, GBP_USD, USD_JPY, AUD_USD, USD_CAD, XAU_USD, XAG_USD. Live endpoints are refused in code. |
| `ALPACA_API_KEY_ID`, `ALPACA_API_SECRET_KEY` (or `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY`) | **Alpaca Paper** account: prices and sandbox execution for SPY, QQQ, AAPL, MSFT, NVDA, TSLA (bracket orders). The live endpoint is refused in code. `JARVIS_ALPACA_DATA_FEED=iex` (free) or `sip` (paid). |
| `ANTHROPIC_API_KEY` | Claude narrates decisions and briefings, and the assistant holds free-form conversations over read-only tools. `JARVIS_LLM_MODEL` (default `claude-opus-5-5`), `JARVIS_LLM_EFFORT` (`low`…`max`, default `low`), `JARVIS_LLM_TIMEOUT_SECONDS` (60), `JARVIS_LLM_ENABLED` (true). The model never decides or places trades. |
| `JARVIS_SEC_USER_AGENT` | SEC EDGAR fundamentals for US equities. The SEC requires a contact, e.g. `JarvisTrading admin@yourdomain.com`. |
| `JARVIS_NEWS_FEEDS` | Replace the default feeds: `Name\|https-url\|category;…` with category `crypto`, `markets` or `macro`. |
| `JARVIS_VAPID_SUBJECT` | Contact (`mailto:` or `https:`) sent to push services. Default: `JARVIS_PUBLIC_URL`. The VAPID key pair is generated on first start and stored encrypted. |

Without any keys, the platform runs fully on the 12 Coinbase crypto pairs (BTC, ETH, SOL, XRP, ADA, DOGE, LINK, AVAX,
LTC, DOT, BCH, and PAXG, a gold-backed token that serves as a gold proxy until OANDA is configured).

## Runtime settings

All values are validated (types and ranges below). Invalid changes are rejected with the reason.

### Trading (`trading`)

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `mode` | `hybrid` | observe · supervised · hybrid · autonomous | What happens to a verified proposal (see below) |
| `trading_enabled` | `true` | | Master switch for new entries (exits and stops always work) |
| `watchlist` | 10 crypto pairs | 1–40 symbols | Instruments the agents stream, scan and evaluate |
| `timeframe` | `1h` | 5m · 15m · 1h · 6h | Bar size for signals and evaluation |
| `trend_timeframe` | `6h` | 15m · 1h · 6h · 1d | Higher timeframe for trend context |
| `strategies` | all four enabled | | Enable/disable each strategy; optional parameter overrides |
| `min_score` | 0.30 | 0.05–1.0 | Composite score needed to propose an entry |
| `evidence_gate_pf` | 1.0 | 0–5 | Minimum walk-forward **out-of-sample** profit factor for a strategy to trade an instrument. `0` disables the gate |
| `evidence_min_trades` | 5 | 0–200 | Minimum out-of-sample trades behind that profit factor |
| `evaluation_days` | 180 | 30–730 | History used by the evidence evaluation |
| `hybrid_auto_confidence` | 0.65 | 0–1 | Hybrid mode: auto-execute at or above this confidence… |
| `hybrid_auto_max_risk_pct` | 0.5 | 0–5 | …and at or below this risk % of equity; otherwise ask for approval |
| `approval_ttl_minutes` | 15 | 1–240 | Approvals expire after this |
| `allow_short` | `false` | | Allow short entries (crypto spot is long-only by default) |
| `analysis_symbols_per_cycle` | 6 | 1–30 | Candidates evaluated per orchestrator cycle (plus every open position) |
| `execution_venue` | `internal` | internal · sandbox | `sandbox` routes OANDA/Alpaca instruments to their sandbox accounts |
| `paper_fee_bps` | crypto 10, others 0 | | Internal paper broker fee per asset class (basis points) |
| `paper_slippage_bps` | 2.0 | 0–100 | Internal paper broker slippage |

| Mode | Behaviour |
|---|---|
| `observe` | Agents analyse and record signals; nothing is executed |
| `supervised` | Every verified proposal waits in the approval center |
| `hybrid` | Auto-execute when confidence ≥ `hybrid_auto_confidence` **and** risk ≤ `hybrid_auto_max_risk_pct`; otherwise approval |
| `autonomous` | Every proposal that passes Capital, Risk and Math is executed |

In every mode the risk checks, the emergency stop, market hours and the evidence gate apply.

### Risk (`risk`)

| Setting | Default | Range | Meaning |
|---|---|---|---|
| `risk_per_trade_pct` | 1.0 | 0–5 | Equity lost if the stop is hit (quantity × stop distance, before fees and slippage). Scaled down by signal confidence (× 0.5–1.0) and by the caps below, never up |
| `max_position_pct` | 20 | 0–100 | Largest position, % of equity |
| `max_gross_exposure_pct` | 100 | 0–300 | Sum of all positions, % of equity |
| `max_open_positions` | 5 | 1–50 | |
| `daily_loss_limit_pct` | 3.0 | 0–50 | Day's loss from the day-start equity (UTC) that halts new entries until the next day |
| `max_drawdown_pct` | 10 | 0–90 | Drawdown from the high-water mark that engages the **emergency stop** |
| `drawdown_action` | `flatten` | halt · flatten | On max drawdown: stop entries, or also close all positions |
| `min_reward_risk` | 1.2 | 0.5–10 | Minimum target distance ÷ stop distance |
| `min_stop_atr` / `max_stop_atr` | 0.5 / 6.0 | | Stop distance must lie in this ATR band |
| `max_atr_pct` | 8.0 | 0–50 | Volatility filter: no entries above this ATR % of price |
| `correlation_limit` / `max_correlated_positions` | 0.85 / 2 | | At most N open positions correlated above the limit |
| `max_trades_per_day` | 20 | 1–500 | |
| `loss_cooldown_minutes` | 30 | 0–1440 | No re-entry on an instrument for this long after a loss on it |
| `news_blackout_minutes` | 15 | 0–240 | No entries within ± this many minutes of a high-impact economic release for a currency the instrument reacts to (FX/metals: their own currencies; crypto and US equities: USD) |
| `stale_data_seconds` | 30 | 5–600 | Refuse entries when the latest price is older |
| `cash_reserve_pct` | 5 | 0–90 | Cash never committed |
| `sizing_method` | `fixed_fractional` | fixed_fractional · volatility · kelly | Volatility and Kelly sizing can only scale **down** from the risk limit |
| `kelly_fraction` | 0.25 | 0–1 | Fraction of full Kelly |
| `use_trailing_stop` / `trailing_atr_multiple` | off / 2.0 | | ATR trailing stop on new entries |

### Notifications (`notifications`)

| Setting | Default | Meaning |
|---|---|---|
| `push_categories` | approval, risk, trade, system | Which categories reach your devices (also: news, market) |
| `min_push_severity` | `info` | info · warning · critical |
| `voice_announcements` | `true` | The UI speaks important events aloud |

The emergency stop is not a normal setting: it is engaged with the Emergency button, the assistant or the Risk agent,
and released only by an admin re-entering their password (and 2FA code when enabled).

## Command line

```text
jarvis serve [--host H] [--port P]           run the API, UI and agent runtime
jarvis doctor                                check every data source, optional key and production setting
jarvis create-user NAME [--role admin|trader|viewer] [--password …]   (prompts when --password is omitted)
jarvis set-password NAME [--password …]      reset a password; revokes that user's sessions
jarvis verify-audit                          verify the audit hash chain (exit code 2 if tampered)
jarvis migrate                               apply database migrations (also done at start-up)
jarvis backtest SYMBOL STRATEGY [--timeframe 1h] [--days 180] [--fee-bps 10] [--slippage-bps 2] [--short]
```

User creation and password resets from the command line are recorded in the audit log.
