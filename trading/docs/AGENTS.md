# The 15 agents

Every agent is an independent `Agent` subclass (`jarvis/agents/`) run by the `Supervisor`:

* **Independent processing** — its own cycle loop (if it has an interval) and inbox worker(s), so agents work in
  parallel and a slow agent never blocks another.
* **Inter-agent communication** — `publish` (events to subscribers), `send` (direct) and `request` (direct with a
  correlated reply) over the `MessageBus`. Every message is persisted (`agent_messages`) and streamed live to the UI's
  network view; a decision's full message trail is shown on its detail page.
* **Persistent memory** — a key/value store per agent (`agent_memory`), loaded on start, visible in the UI.
* **Transparent activity log** — `agent_logs` with levels `info / decision / warning / error`, correlation ids tying
  log lines to the decision cycle that produced them, streamed live.
* **Health** — heartbeat, run/error/restart counters, last error with traceback; pause / resume / run-now / restart
  from the UI (admin).

| # | Agent | Cadence | Does | Talks to |
|---|---|---|---|---|
| 1 | **Master Orchestrator** | 60 s | Picks candidates + open positions, evaluates each on every new closed bar, routes proposals through Capital → Risk → Math → mode policy → Execution or the approval queue, executes owner-approved trades after re-validation, writes decision records, expires approvals, hourly briefing | requests all analysts, Strategy, Capital, Risk, Math, Execution, Research |
| 2 | **Market Research** | 120 s | 24h/7d moves, ATR%, ADX regime (trending/ranging/volatile), volume surges, range position; ranks opportunities; correlation matrix; market overview | publishes `research.scan`; answers `candidates`, `correlations` |
| 3 | **Technical Analysis** | on request + 60 s snapshot | EMA 20/50/200, RSI, MACD, Bollinger, ATR, ADX/DMI, Stochastic, OBV, volume z-score, Donchian, swing-pivot support/resistance on two timeframes → score in [−1,1] + confidence | answers `analyze` |
| 4 | **Fundamental Analysis** | 15 min + on request | Crypto: liquidity, rank, dilution, ATH distance, 7d/30d trend (CoinGecko). US equities: revenue/EPS growth, margin, leverage, liquidity (SEC EDGAR). FX/metals: reports *no coverage* rather than guessing | answers `analyze` |
| 5 | **Financial News** | 3 min + on request | RSS ingestion, de-duplication, instrument/macro tagging, VADER+finance-lexicon sentiment, impact scoring; alerts on high-impact stories and held positions; time-decayed per-instrument sentiment | publishes `news.item`; answers `analyze`, `latest` |
| 6 | **Market Sentiment** | 5 min + on request | Fear & Greed (contrarian at extremes), breadth above EMA50, relative strength vs the basket, overall news mood | publishes `sentiment.update`; answers `analyze`, `mood` |
| 7 | **Trading Strategy** | on request | Runs the strategy library on closed bars, applies the **evidence gate** and walk-forward weights, blends strategy votes (45%) with technical (25%), sentiment/news/fundamental (10% each), vetoes, exits; proposes buy/sell/close/hold with stop and target | subscribes `backtest.evaluation`; answers `propose`, `weights` |
| 8 | **Simulated Execution** | 10 s + on request | Places paper/sandbox orders with stop-loss/take-profit/trailing, closes and flattens, reports every fill, reconciles sandbox venues; live endpoints are refused in code | publishes `execution.order`, `execution.fill` |
| 9 | **Risk Management** | 5 s + on request | ~20 pre-trade checks (e-stop, market hours, stale data, news blackout, stop side, R:R, stop vs ATR, volatility, duplicates, max positions, trades/day, loss cooldown, position %, gross exposure, risk %, daily-loss room, correlation); daily-loss halt; max-drawdown emergency stop | answers `evaluate`, `status`; publishes `risk.breach` |
| 10 | **Capital Management** | 60 s + on request | Fixed-fractional / volatility / fractional-Kelly sizing (never above the risk limit), confidence scaling, caps (position %, buying power after reserve, gross exposure), increment rounding, exchange minimums; utilisation report | answers `size`, `report` |
| 11 | **Profit & Loss** | 5 s | Marks positions to market, equity/cash/P&L/drawdown stream, high-water mark and day-start equity, minute equity snapshots, daily summary, attribution | subscribes `execution.fill`; answers `performance`, `summary` |
| 12 | **Mathematical Calculation** | 60 s + on request | Independently re-computes every proposal (sides, risk amount, risk %, R:R, notional, rounding) before execution; portfolio volatility, Sharpe, Sortino, max DD, historical/parametric VaR & CVaR, beta to BTC, Monte Carlo | answers `verify`, `stats`, `monte_carlo` |
| 13 | **Market Clock** | 15 s + on request | Crypto 24/7, FX 24/5, metals with daily break, NYSE holidays/early closes (rule-based), FX trading centres, economic calendar refresh, 30-minute warnings before high-impact releases, blackout windows | answers `tradable`, `schedule`; publishes `clock.session_change`, `calendar.alert` |
| 14 | **Backtesting & Testing** | 6 h + jobs | Walk-forward evaluation (70/30) of every enabled strategy × watchlist instrument at the trading timeframe with fees and slippage → drives the evidence gate; on-demand backtests from UI/voice | publishes `backtest.evaluation`; answers `run`, `evaluation` |
| 15 | **System Monitoring** | 10 s | Agent heartbeats and error loops (auto-restart), feed modes and stale prices, fallback use, DB latency, event-loop lag, CPU/memory/disk, broker connectivity, push and LLM status, runner lease; alerts on status changes; hourly housekeeping | publishes `system.health` |

## The evidence gate

A strategy may open a trade on an instrument only if the Backtesting agent's latest **walk-forward out-of-sample**
profit factor for that (instrument, strategy) pair is at least `evidence_gate_pf` (default **1.0**) over at least
`evidence_min_trades` (default 5) trades, measured on the trading timeframe over the last `evaluation_days` (180).

Why it exists: in the evaluation of 26 Nov 2026 (180 days of hourly data, fees and slippage included), 35 of the 40
instrument × strategy pairs lost money out-of-sample, every pair on BTC, ETH, SOL and PAXG among them, and in-sample
results that looked strong (profit factors up to 3.5) collapsed below 0.5 out-of-sample. The 5 pairs that passed did
so on 5–13 trades ([STATUS.md](STATUS.md#strategy-evidence-honest-expectations)). The gate stops the system from
trading rules its own evidence contradicts. Expect **few trades** with the default gate; that is the honest outcome,
not a malfunction. Set the gate to 0 in Settings to watch the full pipeline execute in paper trading regardless of
evidence.

## Strategy library (`jarvis/trading/strategies.py`)

| Strategy | Entry | Exit | Stop / target |
|---|---|---|---|
| EMA Trend | EMA12/26 cross in the direction of EMA100 with ADX > 20 | EMAs cross back | 2×ATR / 3×ATR |
| RSI Reversion | ADX < 25; RSI recovers through 30 (70) after piercing the lower (upper) Bollinger band | RSI > 55 (< 45) or price reaches the band middle | 1.5×ATR / band middle (≥1×ATR) |
| Donchian Breakout | close beyond the prior 20-bar high/low on 1.5× average volume | close through the 10-bar opposite channel | 2×ATR / 4×ATR |
| MACD Momentum | MACD/signal cross with expanding histogram, price beyond EMA50, RSI not stretched | opposite cross | 2×ATR / 3×ATR |

All are pure, causal, vectorised functions used identically by the live Strategy agent and the backtester
(tested: values for bar *i* never change when later bars are appended).
