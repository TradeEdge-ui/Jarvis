"""Risk engine: deterministic pre-trade checks and portfolio protections. Plain code, no model: a language model
or a strategy can only *propose* a trade; this decides whether it may be placed."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

from jarvis.core.settings_store import RiskSettings, TradingSettings
from jarvis.market.instruments import Instrument


@dataclass
class TradeProposal:
    symbol: str
    direction: int                  # +1 long, -1 short
    entry: float
    stop_loss: float | None
    take_profit: float | None
    qty: float | None = None
    strategy: str | None = None
    confidence: float = 0.0
    atr: float | None = None

    @property
    def stop_distance(self) -> float | None:
        return abs(self.entry - self.stop_loss) if self.stop_loss is not None else None

    @property
    def reward_risk(self) -> float | None:
        if self.stop_loss is None or self.take_profit is None:
            return None
        d = self.stop_distance
        return abs(self.take_profit - self.entry) / d if d else None


@dataclass
class PositionView:
    symbol: str
    qty: float
    avg_price: float
    market_price: float
    asset_class: str

    @property
    def notional(self) -> float:
        return abs(self.qty) * self.market_price

    @property
    def direction(self) -> int:
        return 1 if self.qty > 0 else -1


@dataclass
class RiskContext:
    now: datetime
    instrument: Instrument
    equity: float
    buying_power: float
    positions: list[PositionView]
    quote_age: float | None
    market_open: bool
    market_reason: str
    blackout_event: dict | None
    trades_today: int
    day_pnl_pct: float
    drawdown_pct: float
    halted_today: bool
    emergency: bool
    last_loss_at: datetime | None
    correlations: dict[str, float] = field(default_factory=dict)
    atr_pct: float | None = None


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    blocking: bool = True


@dataclass
class RiskVerdict:
    approved: bool
    checks: list[Check]
    risk_score: float
    summary: str

    def to_dict(self) -> dict:
        return {"approved": self.approved, "risk_score": round(self.risk_score, 3), "summary": self.summary,
                "checks": [asdict(c) for c in self.checks]}

    @property
    def failures(self) -> list[Check]:
        return [c for c in self.checks if not c.passed and c.blocking]


@dataclass
class Breach:
    kind: str           # daily_loss | max_drawdown
    value: float
    limit: float
    action: str         # halt_day | emergency_halt | emergency_flatten
    message: str


class RiskEngine:
    def evaluate_entry(self, p: TradeProposal, ctx: RiskContext, risk: RiskSettings,
                       trading: TradingSettings) -> RiskVerdict:
        checks: list[Check] = []

        def add(name, ok, detail, blocking=True):
            checks.append(Check(name, bool(ok), detail, blocking))

        inst = ctx.instrument
        add("emergency_stop", not ctx.emergency, "emergency stop engaged" if ctx.emergency else "not engaged")
        add("trading_enabled", trading.trading_enabled,
            "automated trading switched off" if not trading.trading_enabled else "enabled")
        add("daily_halt", not ctx.halted_today, "daily loss limit hit — new entries halted until tomorrow (UTC)"
            if ctx.halted_today else "not halted")
        add("market_open", ctx.market_open, ctx.market_reason)
        fresh = ctx.quote_age is not None and ctx.quote_age <= risk.stale_data_seconds
        add("data_fresh", fresh, f"last price {ctx.quote_age:.1f}s old (limit {risk.stale_data_seconds}s)"
            if ctx.quote_age is not None else "no live price")
        ev = ctx.blackout_event
        add("news_blackout", ev is None, f"high-impact {ev['currency']} event '{ev['title']}' at {ev['time']}"
            if ev else f"no high-impact event within ±{risk.news_blackout_minutes} min")
        d = p.direction
        if d < 0:
            allowed = inst.allow_short or (trading.allow_short and inst.asset_class == "crypto")
            add("short_allowed", allowed, "short selling enabled" if allowed else
                f"short entries disabled for {inst.asset_class} (Settings → Trading → allow short)")
        sl_ok = p.stop_loss is not None and ((d > 0 and p.stop_loss < p.entry) or (d < 0 and p.stop_loss > p.entry))
        add("stop_loss", sl_ok,   # every automated entry must carry a protective stop on the correct side
            f"stop {p.stop_loss} vs entry {p.entry}" if p.stop_loss is not None else "no stop-loss")
        if p.take_profit is not None:
            tp_ok = (d > 0 and p.take_profit > p.entry) or (d < 0 and p.take_profit < p.entry)
            add("take_profit_side", tp_ok, f"target {p.take_profit} vs entry {p.entry}")
        rr = p.reward_risk
        add("reward_risk", rr is not None and rr >= risk.min_reward_risk,
            f"reward:risk {rr:.2f} (min {risk.min_reward_risk})" if rr is not None else "no target to measure reward")
        if p.atr and p.stop_distance:
            m = p.stop_distance / p.atr
            add("stop_distance", risk.min_stop_atr <= m <= risk.max_stop_atr,
                f"stop is {m:.2f}× ATR (allowed {risk.min_stop_atr}–{risk.max_stop_atr})")
        if ctx.atr_pct is not None:
            add("volatility", ctx.atr_pct <= risk.max_atr_pct, f"ATR {ctx.atr_pct:.2f}% of price (max {risk.max_atr_pct}%)")
        same = [x for x in ctx.positions if x.symbol == p.symbol]
        add("no_existing_position", not same, f"already holding {same[0].qty} {p.symbol}" if same else "flat")
        add("max_open_positions", len(ctx.positions) < risk.max_open_positions,
            f"{len(ctx.positions)} open (max {risk.max_open_positions})")
        add("max_trades_per_day", ctx.trades_today < risk.max_trades_per_day,
            f"{ctx.trades_today} entries today (max {risk.max_trades_per_day})")
        if ctx.last_loss_at is not None and risk.loss_cooldown_minutes > 0:
            ready = ctx.now - ctx.last_loss_at >= timedelta(minutes=risk.loss_cooldown_minutes)
            add("loss_cooldown", ready, f"last losing trade on {p.symbol} at {ctx.last_loss_at.isoformat()} "
                f"(cooldown {risk.loss_cooldown_minutes} min)")
        gross = sum(x.notional for x in ctx.positions)
        if p.qty:
            notional = abs(p.qty) * p.entry
            add("position_size", notional <= ctx.equity * risk.max_position_pct / 100 * 1.001,
                f"notional {notional:,.2f} = {notional / ctx.equity * 100:.1f}% of equity (max {risk.max_position_pct}%)")
            add("gross_exposure", gross + notional <= ctx.equity * risk.max_gross_exposure_pct / 100 * 1.001,
                f"gross after trade {(gross + notional) / ctx.equity * 100:.1f}% (max {risk.max_gross_exposure_pct}%)")
            if p.stop_distance:
                r_pct = abs(p.qty) * p.stop_distance / ctx.equity * 100
                add("risk_per_trade", r_pct <= risk.risk_per_trade_pct * 1.001,
                    f"risk {r_pct:.3f}% of equity (max {risk.risk_per_trade_pct}%)")
                room = risk.daily_loss_limit_pct + min(0.0, ctx.day_pnl_pct)
                add("daily_loss_room", r_pct <= max(0.0, room) + 1e-9,
                    f"today {ctx.day_pnl_pct:+.2f}%; a stop-out (−{r_pct:.2f}%) must stay within the "
                    f"{risk.daily_loss_limit_pct}% daily limit")
        correlated = [x.symbol for x in ctx.positions if x.direction == d
                      and abs(ctx.correlations.get(x.symbol, 0.0)) >= risk.correlation_limit]
        add("correlation", len(correlated) < risk.max_correlated_positions,
            f"{len(correlated)} same-direction positions with |ρ| ≥ {risk.correlation_limit}"
            + (f": {', '.join(correlated)}" if correlated else ""))
        failures = [c for c in checks if not c.passed and c.blocking]
        # composite risk score in [0,1] for display (higher = riskier)
        r_frac = (abs(p.qty or 0) * (p.stop_distance or 0) / ctx.equity) / (risk.risk_per_trade_pct / 100) if ctx.equity else 0
        score = min(1.0, 0.4 * min(1.0, r_frac) + 0.3 * min(1.0, gross / max(1e-9, ctx.equity * risk.max_gross_exposure_pct / 100))
                    + 0.2 * min(1.0, ctx.drawdown_pct / max(1e-9, risk.max_drawdown_pct))
                    + 0.1 * min(1.0, len(correlated) / max(1, risk.max_correlated_positions)))
        summary = "approved: all risk checks passed" if not failures else \
            "rejected: " + "; ".join(f"{c.name} ({c.detail})" for c in failures[:4])
        return RiskVerdict(approved=not failures, checks=checks, risk_score=score, summary=summary)

    def protections(self, equity: float, peak_equity: float, day_start_equity: float,
                    risk: RiskSettings) -> list[Breach]:
        out: list[Breach] = []
        if day_start_equity > 0:
            day_pct = (equity / day_start_equity - 1) * 100
            if day_pct <= -risk.daily_loss_limit_pct:
                out.append(Breach("daily_loss", day_pct, -risk.daily_loss_limit_pct, "halt_day",
                                  f"daily loss {day_pct:.2f}% reached the {risk.daily_loss_limit_pct}% limit — "
                                  "new entries halted for the rest of the UTC day"))
        if peak_equity > 0:
            dd = (1 - equity / peak_equity) * 100
            if dd >= risk.max_drawdown_pct:
                action = "emergency_flatten" if risk.drawdown_action == "flatten" else "emergency_halt"
                out.append(Breach("max_drawdown", dd, risk.max_drawdown_pct, action,
                                  f"drawdown {dd:.2f}% from peak reached the {risk.max_drawdown_pct}% limit"))
        return out
