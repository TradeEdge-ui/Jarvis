"""Runtime settings: validated, persisted in the database, audited on change, broadcast to agents and UI."""
from __future__ import annotations

import asyncio
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import Setting
from jarvis.timeutil import utcnow

DEFAULT_WATCHLIST = ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "LINK-USD", "AVAX-USD", "LTC-USD", "DOGE-USD",
                     "ADA-USD", "PAXG-USD"]

TradingMode = Literal["observe", "supervised", "hybrid", "autonomous"]


class StrategyConfig(BaseModel):
    enabled: bool = True
    params: dict[str, float] = Field(default_factory=dict)


class TradingSettings(BaseModel):
    mode: TradingMode = "hybrid"
    trading_enabled: bool = True
    watchlist: list[str] = Field(default_factory=lambda: list(DEFAULT_WATCHLIST))
    timeframe: Literal["5m", "15m", "1h", "6h"] = "1h"
    trend_timeframe: Literal["15m", "1h", "6h", "1d"] = "6h"
    strategies: dict[str, StrategyConfig] = Field(default_factory=lambda: {
        "ema_trend": StrategyConfig(), "rsi_reversion": StrategyConfig(),
        "donchian_breakout": StrategyConfig(), "macd_momentum": StrategyConfig()})
    min_score: float = Field(0.30, ge=0.05, le=1.0, description="composite score needed to propose an entry")
    # Evidence gate: a strategy may open trades on a symbol only if the Backtesting agent's latest walk-forward
    # OUT-OF-SAMPLE profit factor for that pair is >= evidence_gate_pf over >= evidence_min_trades trades.
    # 0 disables the gate (every enabled strategy is eligible) — useful to watch the pipeline in paper trading.
    evidence_gate_pf: float = Field(1.0, ge=0.0, le=5.0)
    evidence_min_trades: int = Field(5, ge=0, le=200)
    evaluation_days: int = Field(180, ge=30, le=730)
    hybrid_auto_confidence: float = Field(0.65, ge=0.0, le=1.0)
    hybrid_auto_max_risk_pct: float = Field(0.5, ge=0.0, le=5.0)
    approval_ttl_minutes: int = Field(15, ge=1, le=240)
    allow_short: bool = False             # crypto spot: long-only by default
    analysis_symbols_per_cycle: int = Field(6, ge=1, le=30)
    execution_venue: Literal["internal", "sandbox"] = "internal"
    paper_fee_bps: dict[str, float] = Field(default_factory=lambda: {"crypto": 10.0, "fx": 0.0, "metal": 0.0, "equity": 0.0})
    paper_slippage_bps: float = Field(2.0, ge=0.0, le=100.0)

    @field_validator("watchlist")
    @classmethod
    def _dedupe(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for s in v:
            s = s.strip().upper()
            if s and s not in out:
                out.append(s)
        if not out:
            raise ValueError("watchlist cannot be empty")
        if len(out) > 40:
            raise ValueError("watchlist is limited to 40 instruments")
        return out


class RiskSettings(BaseModel):
    risk_per_trade_pct: float = Field(1.0, gt=0, le=5.0)
    max_position_pct: float = Field(20.0, gt=0, le=100.0)
    max_gross_exposure_pct: float = Field(100.0, gt=0, le=300.0)
    max_open_positions: int = Field(5, ge=1, le=50)
    daily_loss_limit_pct: float = Field(3.0, gt=0, le=50.0)
    max_drawdown_pct: float = Field(10.0, gt=0, le=90.0)
    drawdown_action: Literal["halt", "flatten"] = "flatten"
    min_reward_risk: float = Field(1.2, ge=0.5, le=10.0)
    min_stop_atr: float = Field(0.5, ge=0.1, le=5.0)
    max_stop_atr: float = Field(6.0, ge=0.5, le=20.0)
    max_atr_pct: float = Field(8.0, gt=0, le=50.0, description="volatility filter: skip entries when ATR% exceeds this")
    correlation_limit: float = Field(0.85, ge=0.3, le=1.0)
    max_correlated_positions: int = Field(2, ge=1, le=20)
    max_trades_per_day: int = Field(20, ge=1, le=500)
    loss_cooldown_minutes: int = Field(30, ge=0, le=1440)
    news_blackout_minutes: int = Field(15, ge=0, le=240)
    stale_data_seconds: int = Field(30, ge=5, le=600)
    cash_reserve_pct: float = Field(5.0, ge=0, le=90.0)
    sizing_method: Literal["fixed_fractional", "volatility", "kelly"] = "fixed_fractional"
    kelly_fraction: float = Field(0.25, gt=0, le=1.0)
    use_trailing_stop: bool = False
    trailing_atr_multiple: float = Field(2.0, gt=0, le=10.0)

    @model_validator(mode="after")
    def _consistent(self):
        if self.min_stop_atr >= self.max_stop_atr:
            raise ValueError("min_stop_atr must be below max_stop_atr")
        return self


class NotificationSettings(BaseModel):
    push_categories: list[Literal["approval", "risk", "trade", "system", "news", "market"]] = Field(
        default_factory=lambda: ["approval", "risk", "trade", "system"])
    min_push_severity: Literal["info", "warning", "critical"] = "info"
    voice_announcements: bool = True


class EmergencyState(BaseModel):
    engaged: bool = False
    reason: str | None = None
    engaged_by: str | None = None
    engaged_at: str | None = None
    flatten: bool = False
    released_by: str | None = None
    released_at: str | None = None


MODELS: dict[str, type[BaseModel]] = {
    "trading": TradingSettings,
    "risk": RiskSettings,
    "notifications": NotificationSettings,
    "emergency": EmergencyState,
}


class SettingsStore:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]):
        self._sm = sessionmaker
        self._cache: dict[str, BaseModel] = {}
        self._lock = asyncio.Lock()
        self._listeners: list = []

    def on_change(self, fn) -> None:
        self._listeners.append(fn)

    async def load(self) -> None:
        async with self._sm() as s:
            rows = (await s.execute(select(Setting))).scalars().all()
        stored = {r.key: r.value for r in rows}
        for key, model in MODELS.items():
            try:
                self._cache[key] = model.model_validate(stored.get(key, {}))
            except Exception:
                self._cache[key] = model()   # invalid stored value: fall back to defaults (audited by caller)

    def get(self, key: str) -> Any:
        if key not in self._cache:
            self._cache[key] = MODELS[key]()
        return self._cache[key]

    @property
    def trading(self) -> TradingSettings:
        return self.get("trading")

    @property
    def risk(self) -> RiskSettings:
        return self.get("risk")

    @property
    def notifications(self) -> NotificationSettings:
        return self.get("notifications")

    @property
    def emergency(self) -> EmergencyState:
        return self.get("emergency")

    async def update(self, key: str, patch: dict, actor: str) -> tuple[BaseModel, dict]:
        """Validate and persist a partial update. Returns (new_value, changed_fields{field: [old, new]})."""
        async with self._lock:
            current = self.get(key)
            merged = current.model_dump()
            for k, v in patch.items():
                if k not in merged:
                    raise ValueError(f"unknown setting '{key}.{k}'")
                if isinstance(merged[k], dict) and isinstance(v, dict) and k != "params":
                    merged[k] = {**merged[k], **v}
                else:
                    merged[k] = v
            new = MODELS[key].model_validate(merged)
            old_d, new_d = current.model_dump(), new.model_dump()
            changed = {k: [old_d[k], new_d[k]] for k in new_d if old_d[k] != new_d[k]}
            async with self._sm() as s:
                row = await s.get(Setting, key)
                if row is None:
                    s.add(Setting(key=key, value=new_d, updated_by=actor, updated_at=utcnow()))
                else:
                    row.value = new_d
                    row.updated_by = actor
                    row.updated_at = utcnow()
                await s.commit()
            self._cache[key] = new
        for fn in self._listeners:
            try:
                await fn(key, new, changed, actor)
            except Exception:
                pass
        return new, changed
