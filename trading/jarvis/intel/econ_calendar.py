"""Economic calendar from the public Forex Factory weekly JSON export (no key), cached and persisted."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import SystemKV
from jarvis.market.instruments import Instrument
from jarvis.market.providers.base import HttpClient
from jarvis.timeutil import to_utc, utcnow

log = logging.getLogger("jarvis.calendar")
URLS = ["https://nfs.faireconomy.media/ff_calendar_thisweek.json"]
IMPACT_RANK = {"Holiday": 0, "Low": 1, "Medium": 2, "High": 3}


@dataclass
class EconEvent:
    title: str
    currency: str
    time: datetime
    impact: str
    forecast: str
    previous: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["time"] = self.time.isoformat()
        return d


def affected_currencies(inst: Instrument) -> set[str]:
    if inst.asset_class in ("fx", "metal"):
        return {inst.base, inst.quote} - {"XAU", "XAG"} | ({"USD"} if inst.quote == "USD" else set())
    return {"USD"}   # crypto and US equities react to US macro releases


class EconomicCalendar:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], user_agent: str, urls: list[str] | None = None):
        self._sm = sessionmaker
        self.http = HttpClient(user_agent, timeout=20)
        self.urls = urls or URLS
        self.events: list[EconEvent] = []
        self.fetched_at: float | None = None
        self.last_error: str | None = None

    @staticmethod
    def parse(rows: list[dict]) -> list[EconEvent]:
        out = []
        for r in rows:
            try:
                t = to_utc(datetime.fromisoformat(r["date"]))
            except (KeyError, ValueError):
                continue
            out.append(EconEvent(title=r.get("title", "").strip(), currency=r.get("country", "").upper(), time=t,
                                 impact=r.get("impact", "Low"), forecast=r.get("forecast", "") or "",
                                 previous=r.get("previous", "") or ""))
        out.sort(key=lambda e: e.time)
        return out

    async def load_cached(self) -> None:
        async with self._sm() as s:
            row = await s.get(SystemKV, "econ_calendar")
        if row:
            try:
                d = json.loads(row.value)
                self.events = self.parse(d["rows"])
                self.fetched_at = d.get("fetched_at")
            except (ValueError, KeyError):
                pass

    async def refresh(self, force: bool = False) -> bool:
        if not force and self.fetched_at and time.time() - self.fetched_at < 3600:
            return False
        rows: list[dict] = []
        try:
            for url in self.urls:
                data = await self.http.get_json(url)
                if isinstance(data, list):
                    rows += data
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"[:200]
            log.warning("economic calendar refresh failed: %s", self.last_error)
            return False
        self.events = self.parse(rows)
        self.fetched_at = time.time()
        self.last_error = None
        async with self._sm() as s:
            row = await s.get(SystemKV, "econ_calendar")
            value = json.dumps({"rows": rows, "fetched_at": self.fetched_at})
            if row:
                row.value = value
                row.updated_at = utcnow()
            else:
                s.add(SystemKV(key="econ_calendar", value=value))
            await s.commit()
        return True

    def upcoming(self, hours: float = 48, min_impact: str = "Low", now: datetime | None = None) -> list[EconEvent]:
        now = now or utcnow()
        end = now + timedelta(hours=hours)
        rank = IMPACT_RANK.get(min_impact, 1)
        return [e for e in self.events if now - timedelta(minutes=30) <= e.time <= end
                and IMPACT_RANK.get(e.impact, 0) >= rank]

    def blackout(self, inst: Instrument, minutes: int, now: datetime | None = None) -> EconEvent | None:
        """A high-impact release for a currency this instrument reacts to, within ±minutes of now."""
        if minutes <= 0:
            return None
        now = now or utcnow()
        ccys = affected_currencies(inst)
        for e in self.events:
            if e.impact != "High" or e.currency not in ccys:
                continue
            if abs((e.time - now).total_seconds()) <= minutes * 60:
                return e
        return None

    def status(self) -> dict:
        return {"events": len(self.events), "fetched_at": self.fetched_at, "last_error": self.last_error}

    async def close(self) -> None:
        await self.http.aclose()
