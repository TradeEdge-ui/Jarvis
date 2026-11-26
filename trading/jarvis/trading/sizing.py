"""Position sizing (Capital Management agent). Sizing never exceeds the configured risk per trade; the volatility
and Kelly methods can only scale risk *down*."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from jarvis.core.settings_store import RiskSettings
from jarvis.market.instruments import Instrument

REFERENCE_ATR_PCT = 2.0


@dataclass
class Allocation:
    qty: float
    notional: float
    risk_amount: float
    risk_pct: float
    risk_fraction_used: float
    method: str
    capped_by: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def kelly_fraction(win_rate: float | None, payoff: float | None) -> float | None:
    if win_rate is None or payoff is None or payoff <= 0:
        return None
    return win_rate - (1 - win_rate) / payoff


def size_position(inst: Instrument, entry: float, stop: float, equity: float, buying_power: float,
                  risk: RiskSettings, confidence: float = 1.0, atr_pct: float | None = None,
                  strategy_stats: dict | None = None, gross_exposure: float = 0.0) -> Allocation:
    notes: list[str] = []
    capped: list[str] = []
    dist = abs(entry - stop)
    if equity <= 0 or entry <= 0 or dist <= 0:
        return Allocation(0, 0, 0, 0, 0, risk.sizing_method, ["invalid inputs"],
                          [f"equity={equity:.2f} entry={entry} stop={stop}"])
    base = risk.risk_per_trade_pct / 100
    f = base
    method = risk.sizing_method
    if method == "volatility" and atr_pct:
        scale = max(0.25, min(1.0, REFERENCE_ATR_PCT / atr_pct))
        f = base * scale
        notes.append(f"volatility scaling ×{scale:.2f} (ATR {atr_pct:.2f}% vs reference {REFERENCE_ATR_PCT}%)")
    elif method == "kelly":
        st = strategy_stats or {}
        k = kelly_fraction(st.get("win_rate"), st.get("payoff_ratio")) if (st.get("trades") or 0) >= 20 else None
        if k is None:
            f = base * 0.5
            notes.append("Kelly: <20 backtest trades for this strategy — using half of fixed-fractional risk")
        else:
            f = max(0.0, min(base, k * risk.kelly_fraction))
            notes.append(f"Kelly f*={k:.3f} × {risk.kelly_fraction} = {k * risk.kelly_fraction:.4f} (capped at {base})")
    conf = max(0.0, min(1.0, confidence))
    f *= 0.5 + 0.5 * conf
    notes.append(f"confidence {conf:.2f} → risk × {0.5 + 0.5 * conf:.2f}")
    risk_amount = equity * f
    qty = risk_amount / dist

    max_notional = equity * risk.max_position_pct / 100
    if qty * entry > max_notional:
        qty = max_notional / entry
        capped.append(f"max position {risk.max_position_pct}% of equity")
    reserve = equity * risk.cash_reserve_pct / 100
    room_bp = max(0.0, buying_power - reserve)
    if qty * entry > room_bp:
        qty = room_bp / entry
        capped.append(f"buying power after {risk.cash_reserve_pct}% cash reserve")
    room_gross = max(0.0, equity * risk.max_gross_exposure_pct / 100 - gross_exposure)
    if qty * entry > room_gross:
        qty = room_gross / entry
        capped.append(f"gross exposure limit {risk.max_gross_exposure_pct}%")
    qty = inst.round_qty(qty)
    if qty < inst.min_size or qty * entry < inst.min_notional or qty <= 0:
        return Allocation(0, 0, 0, 0, f, method, capped,
                          notes + [f"size {qty} below exchange minimum (min size {inst.min_size}, "
                                   f"min notional {inst.min_notional})"])
    risk_amount = qty * dist
    return Allocation(qty=qty, notional=qty * entry, risk_amount=risk_amount, risk_pct=risk_amount / equity * 100,
                      risk_fraction_used=f, method=method, capped_by=capped, notes=notes)
