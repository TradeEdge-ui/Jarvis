"""Crypto Fear & Greed Index (alternative.me, public)."""
from __future__ import annotations

import time

from jarvis.market.providers.base import HttpClient

URL = "https://api.alternative.me/fng/"


class FearGreedIndex:
    def __init__(self, user_agent: str, url: str = URL):
        self.http = HttpClient(user_agent, timeout=15)
        self.url = url
        self.history: list[dict] = []
        self.fetched_at: float | None = None
        self.last_error: str | None = None

    async def refresh(self, force: bool = False) -> None:
        if not force and self.fetched_at and time.time() - self.fetched_at < 3600:
            return
        try:
            d = await self.http.get_json(self.url, params={"limit": 30})
            rows = d.get("data") or []
            self.history = [{"value": int(r["value"]), "label": r["value_classification"], "ts": int(r["timestamp"])}
                            for r in rows]
            self.fetched_at = time.time()
            self.last_error = None
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"[:200]

    @property
    def latest(self) -> dict | None:
        return self.history[0] if self.history else None

    def trend(self, days: int = 7) -> float | None:
        if len(self.history) <= days:
            return None
        return self.history[0]["value"] - self.history[days]["value"]

    async def close(self) -> None:
        await self.http.aclose()
