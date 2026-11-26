"""Routes orders to the right venue and aggregates accounts/positions across venues."""
from __future__ import annotations

import asyncio

from jarvis.core.settings_store import SettingsStore
from jarvis.market.instruments import InstrumentRegistry
from jarvis.trading.brokers.base import Broker, BrokerAccount, BrokerPosition, OrderRequest, OrderResult
from jarvis.trading.brokers.paper import PaperBroker


class BrokerRouter:
    def __init__(self, paper: PaperBroker, sandboxes: dict[str, Broker], settings: SettingsStore,
                 registry: InstrumentRegistry):
        self.paper = paper
        self.sandboxes = sandboxes          # provider name ('oanda' / 'alpaca') -> broker
        self._settings = settings
        self.registry = registry
        self._pos_cache: tuple[float, list[BrokerPosition]] | None = None

    @property
    def brokers(self) -> list[Broker]:
        return [self.paper, *self.sandboxes.values()]

    def venue_for(self, symbol: str) -> Broker:
        inst = self.registry.get(symbol)
        if self._settings.trading.execution_venue == "sandbox" and inst.provider in self.sandboxes:
            return self.sandboxes[inst.provider]
        return self.paper

    async def holder_of(self, symbol: str) -> Broker | None:
        for p in await self.positions():
            if p.symbol == symbol:
                return next(b for b in self.brokers if b.name == p.broker)
        return None

    async def place_order(self, req: OrderRequest) -> OrderResult:
        broker = (await self.holder_of(req.symbol)) if req.reduce_only else self.venue_for(req.symbol)
        if broker is None:
            return OrderResult(False, "rejected", message=f"no open position in {req.symbol} to reduce")
        self._pos_cache = None
        return await broker.place_order(req)

    async def close_position(self, symbol: str, reason: str = "close", decision_id: int | None = None) -> OrderResult | None:
        broker = await self.holder_of(symbol)
        self._pos_cache = None
        if broker is None:
            return None
        return await broker.close_position(symbol, reason, decision_id)

    async def update_protection(self, symbol: str, sl: float | None, tp: float | None) -> bool:
        broker = await self.holder_of(symbol)
        return bool(broker and await broker.update_protection(symbol, sl, tp))

    async def accounts(self) -> list[BrokerAccount]:
        res = await asyncio.gather(*(b.account() for b in self.brokers), return_exceptions=True)
        out = []
        for b, r in zip(self.brokers, res):
            if isinstance(r, Exception):
                out.append(BrokerAccount(b.name, "USD", 0, 0, 0, 0, 0, 0, None, connected=False, error=str(r)[:200]))
            else:
                out.append(r)
        return out

    async def positions(self, max_age: float = 0.0) -> list[BrokerPosition]:
        import time
        if max_age and self._pos_cache and time.time() - self._pos_cache[0] < max_age:
            return self._pos_cache[1]
        res = await asyncio.gather(*(b.positions() for b in self.brokers), return_exceptions=True)
        out: list[BrokerPosition] = []
        for r in res:
            if not isinstance(r, Exception):
                out += r
        self._pos_cache = (time.time(), out)
        return out

    async def cancel_all(self) -> int:
        return await self.paper.cancel_all("emergency stop")

    async def sync_external(self) -> None:
        for b in self.sandboxes.values():
            try:
                await b.sync()
            except Exception as e:
                b.last_error = str(e)[:300]   # type: ignore[attr-defined]

    async def close(self) -> None:
        for b in self.brokers:
            await b.close()
