export type Severity = "info" | "warning" | "critical";

export interface User { id: number; username: string; role: "admin" | "trader" | "viewer"; totp_enabled: boolean; csrf_token: string }

export interface Position {
  broker: string; symbol: string; qty: number; avg_price: number; market_price: number | null;
  unrealized_pnl: number | null; stop_loss: number | null; take_profit: number | null; trailing_distance: number | null;
  opened_at: string | null; strategy: string | null; decision_id: number | null; asset_class: string;
  market_value: number; side: "long" | "short"; pnl_pct: number | null;
}

export interface BrokerAccount {
  broker: string; currency: string; cash: number; equity: number; buying_power: number; realized_pnl: number;
  unrealized_pnl: number; fees_paid: number; starting_balance: number | null; sandbox: boolean; connected: boolean; error: string | null;
}

export interface Account {
  equity: number; cash: number; buying_power: number; realized_pnl: number; unrealized_pnl: number; fees_paid: number;
  starting_balance: number; peak_equity: number; drawdown_pct: number; day_start_equity: number; day_pnl: number;
  day_pnl_pct: number; halted_today: boolean; gross_exposure: number; gross_exposure_pct: number;
  exposure_by_class: Record<string, number>; open_positions: number; accounts: BrokerAccount[]; ts: string;
  total_pnl: number | null; total_return_pct: number | null;
}

export interface Quote { symbol: string; bid: number | null; ask: number | null; last: number; mid: number; ts: number; source: string }

export interface AgentInfo {
  name: string; title: string; role: string; responsibilities: string[]; inputs: string[]; outputs: string[];
  interval: number | null; subscriptions: string[]; color: string; icon: string;
  status: string; paused: boolean; last_heartbeat: number | null; heartbeat_age: number | null; last_run_at: number | null;
  last_duration_ms: number | null; last_error: string | null; last_error_at: number | null; error_count: number;
  run_count: number; handled: number; restarts: number; inbox: number; metrics: Record<string, unknown>;
  last_activity: string | null; uptime: number | null;
}

export interface AgentLogEvent { id?: number; agent: string; level: string; message: string; data?: any; correlation_id?: string | null; ts: number | string }
export interface AgentMessageEvent { id: string; ts: number; sender: string; recipient: string | null; topic: string; kind: string; correlation_id: string | null }

export interface Emergency { engaged: boolean; reason: string | null; engaged_by: string | null; engaged_at: string | null; flatten: boolean; released_by?: string | null; released_at?: string | null }

export interface HealthIssue { severity: Severity; component: string; message: string }
export interface Health {
  status: "ok" | "degraded" | "critical"; issues: HealthIssue[]; ts: string; uptime_s: number;
  agents: { name: string; status: string; heartbeat_age: number | null; errors: number }[];
  feeds: Record<string, { mode: string; errors: number; reconnects: number; last_error: string | null }>;
  stale_quotes: string[]; db_latency_ms: number | null; event_loop_lag_ms: number; rss_mb: number; cpu_pct: number;
  disk_free_pct: number | null; bus: Record<string, number>; inboxes: Record<string, number>;
  recorder: { written: number; dropped: number }; push: Record<string, unknown>; llm: Record<string, unknown>;
  venues: Record<string, { connected: boolean; error: string | null }>; lease: any; ws_clients: number; emergency: boolean;
}

export interface SessionStatus { calendar: string; is_open: boolean; reason: string; opens_at: string | null; closes_at: string | null; early_close: boolean }
export interface EconEvent { title: string; currency: string; time: string; impact: string; forecast: string; previous: string }
export interface ClockData { sessions: Record<string, SessionStatus>; fx_sessions: { name: string; local_time: string; active: boolean; hours: string; timezone: string }[]; next_events: EconEvent[]; server_time: string }

export interface ResearchRow {
  symbol: string; price: number; change_24h: number | null; change_7d: number | null; atr_pct: number | null; adx: number | null;
  regime: string; volume_ratio: number | null; range_position: number; above_ema50: boolean | null; opportunity: number;
}
export interface ResearchScan { rows: ResearchRow[]; candidates: string[]; overview: Record<string, any> }

export interface TechSnapshot { score: number; confidence: number; stance: string; summary: string; signals: string[]; details: Record<string, number | null>; levels: any; timeframe: string; bar_ts: number; components: Record<string, number> }

export interface Decision {
  id: number; ts: string; cycle_id?: string; symbol: string; timeframe?: string; action: string; status: string; strategy: string | null;
  direction?: number; confidence: number; score: number; entry_price: number | null; stop_loss: number | null; take_profit: number | null;
  quantity: number | null; notional?: number | null; risk_amount?: number | null; rationale?: string; narrative?: string | null;
  reports?: Record<string, any>; risk?: any; allocation?: any; verification?: any; signal?: any; order_id?: number | null;
  approval_id?: number | null; mode?: string; updated_at?: string;
}

export interface Approval {
  id: number; decision_id: number; created_at: string; expires_at: string; status: string; decided_by: string | null;
  decided_at: string | null; channel: string | null; note: string | null; summary: Record<string, any>;
  decision?: { symbol: string; action: string; direction: number; strategy: string | null; confidence: number; entry_price: number | null;
    stop_loss: number | null; take_profit: number | null; quantity: number | null; notional: number | null; risk_amount: number | null;
    rationale: string; status: string };
}

export interface NotificationItem { id: number; ts: string; severity: Severity; category: string; title: string; body: string; data: Record<string, any>; read: boolean }

export interface NewsItem { id: number; source: string; category: string; title: string; url: string; summary: string; published_at: string; symbols: string[]; tags: string[]; sentiment: number; impact: number }

export interface Instrument { symbol: string; name: string; asset_class: string; provider: string; base: string; quote: string; calendar: string; price_increment: number; size_increment: number; min_size: number; min_notional: number; allow_short: boolean; note: string | null; watchlist: boolean }

export interface TradeRow { id: number; broker: string; symbol: string; direction: number; side: string; quantity: number; entry_price: number; exit_price: number; entry_time: string; exit_time: string; pnl: number; pnl_pct: number; fees: number; r_multiple: number | null; strategy: string | null; decision_id: number | null; exit_reason: string | null; holding_seconds: number }

export interface OrderRow { id: number; broker: string; symbol: string; side: string; type: string; quantity: number; status: string; filled_qty: number; avg_fill_price: number | null; fees: number; reason: string | null; source: string; strategy: string | null; decision_id: number | null; created_at: string; stop_loss: number | null; take_profit: number | null; limit_price: number | null; stop_price: number | null; reduce_only: boolean }

export interface BacktestRow { id: number; created_at: string; finished_at: string | null; status: string; requested_by: string; symbol: string; timeframe: string; strategy: string; params: any; start_ts: number; end_ts: number; error: string | null; metrics: Record<string, any>; equity_curve?: [number, number][]; trades?: any[] }

export interface Mood { fear_greed: { value: number; label: string; ts: number } | null; fear_greed_trend_7d: number | null; breadth: number | null; advancers: number | null; decliners: number | null; news_mood_24h: number | null; news_items_24h: number; ts: string; error: string | null }
