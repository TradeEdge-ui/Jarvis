from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime


@dataclass
class OrderRequest:
    symbol: str
    side: str                       # buy | sell
    qty: float                      # positive
    type: str = "market"            # market | limit | stop
    limit_price: float | None = None
    stop_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    trailing_distance: float | None = None
    decision_id: int | None = None
    strategy: str | None = None
    source: str = "agent"
    reduce_only: bool = False
    reason: str | None = None
    client_order_id: str = field(default_factory=lambda: "jv-" + uuid.uuid4().hex[:20])


@dataclass
class OrderResult:
    ok: bool
    status: str                     # filled | accepted | rejected | cancelled
    order_id: int | None = None
    filled_qty: float = 0.0
    avg_price: float | None = None
    fees: float = 0.0
    message: str = ""
    broker: str = ""
    broker_order_id: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class FillEvent:
    broker: str
    order_id: int | None
    symbol: str
    side: str
    qty: float
    price: float
    fee: float
    reason: str                     # entry | stop_loss | take_profit | close | flatten | limit | stop | exit
    realized_pnl: float = 0.0
    trade_id: int | None = None
    decision_id: int | None = None
    position_qty_after: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class BrokerPosition:
    broker: str
    symbol: str
    qty: float
    avg_price: float
    market_price: float | None
    unrealized_pnl: float | None
    stop_loss: float | None = None
    take_profit: float | None = None
    trailing_distance: float | None = None
    opened_at: datetime | None = None
    strategy: str | None = None
    decision_id: int | None = None
    asset_class: str = ""

    @property
    def market_value(self) -> float:
        return self.qty * (self.market_price or self.avg_price)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["opened_at"] = self.opened_at.isoformat() if self.opened_at else None
        d["market_value"] = self.market_value
        d["side"] = "long" if self.qty > 0 else "short"
        mp = self.market_price or self.avg_price
        d["pnl_pct"] = ((mp / self.avg_price - 1) * 100 * (1 if self.qty > 0 else -1)) if self.avg_price else None
        return d


@dataclass
class BrokerAccount:
    broker: str
    currency: str
    cash: float
    equity: float
    buying_power: float
    realized_pnl: float
    unrealized_pnl: float
    fees_paid: float
    starting_balance: float | None
    sandbox: bool = True
    connected: bool = True
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


FillCallback = Callable[[FillEvent], Awaitable[None]]


class Broker(ABC):
    name = "base"
    sandbox = True
    external = False

    def __init__(self) -> None:
        self._fill_callbacks: list[FillCallback] = []

    def on_fill(self, cb: FillCallback) -> None:
        self._fill_callbacks.append(cb)

    async def _emit(self, ev: FillEvent) -> None:
        for cb in self._fill_callbacks:
            try:
                await cb(ev)
            except Exception:
                import logging
                logging.getLogger("jarvis.broker").exception("fill callback failed")

    async def start(self) -> None:
        pass

    @abstractmethod
    async def account(self) -> BrokerAccount: ...

    @abstractmethod
    async def positions(self) -> list[BrokerPosition]: ...

    @abstractmethod
    async def place_order(self, req: OrderRequest) -> OrderResult: ...

    @abstractmethod
    async def close_position(self, symbol: str, reason: str = "close", decision_id: int | None = None) -> OrderResult | None: ...

    async def cancel_order(self, order_id: int) -> bool:
        return False

    async def update_protection(self, symbol: str, stop_loss: float | None, take_profit: float | None) -> bool:
        """Set the position's protection to exactly these levels (None = no such order). False if unsupported."""
        return False

    async def sync(self) -> None:
        """External brokers: reconcile orders/positions/fills with the venue."""

    async def close(self) -> None:
        pass
