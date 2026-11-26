"""Financial news: RSS ingestion, de-duplication, instrument tagging, sentiment and impact scoring."""
from __future__ import annotations

import asyncio
import calendar as _cal
import hashlib
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import timedelta

import feedparser
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from jarvis.db.models import NewsItem
from jarvis.intel.sentiment import SentimentScorer, clean_text
from jarvis.market.instruments import InstrumentRegistry
from jarvis.market.providers.base import HttpClient
from jarvis.timeutil import from_ts, utcnow

log = logging.getLogger("jarvis.news")

DEFAULT_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss", "crypto"),
    ("Cointelegraph", "https://cointelegraph.com/rss", "crypto"),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "markets"),
    ("Federal Reserve", "https://www.federalreserve.gov/feeds/press_all.xml", "macro"),
]

MACRO_TERMS = re.compile(r"\b(fed|fomc|federal reserve|powell|interest rates?|rate (cut|hike)s?|inflation|cpi|pce|"
                         r"jobs report|payrolls|nonfarm|unemployment|recession|gdp|treasur(y|ies)|yields?|tariffs?|"
                         r"central bank|ecb|boj|boe)\b", re.I)
IMPACT_TERMS = {
    r"\b(sec|cftc|regulator|lawsuit|sues|charges|indictment)\b": 0.25,
    r"\b(etf|approval|approves|rejects|denies)\b": 0.2,
    r"\b(hack|hacked|exploit|breach|stolen|insolven|bankrupt)\w*": 0.35,
    r"\b(fomc|rate (cut|hike)|cpi|payrolls|nonfarm|powell)\b": 0.3,
    r"\b(liquidat\w*|crash\w*|plunge\w*|soar\w*|surge\w*|record high)\b": 0.15,
    r"\b(halt\w*|delist\w*|ban\w*|sanction\w*)\b": 0.2,
}
SOURCE_BASE = {"macro": 0.55, "crypto": 0.35, "markets": 0.35, "broker": 0.4}


@dataclass
class Feed:
    name: str
    url: str
    category: str


def parse_feeds(spec: str | None) -> list[Feed]:
    if not spec:
        return [Feed(*f) for f in DEFAULT_FEEDS]
    feeds = []
    for part in spec.split(";"):
        bits = [b.strip() for b in part.split("|")]
        if len(bits) == 3 and bits[1].startswith("https://"):
            feeds.append(Feed(*bits))
    return feeds or [Feed(*f) for f in DEFAULT_FEEDS]


class NewsService:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], registry: InstrumentRegistry,
                 user_agent: str, feeds: list[Feed]):
        self._sm = sessionmaker
        self.registry = registry
        self.feeds = feeds
        self.http = HttpClient(user_agent, timeout=20)
        self.scorer = SentimentScorer()
        self.feed_status: dict[str, dict] = {f.name: {"ok": None, "items": 0, "error": None, "at": None} for f in feeds}
        self._alias_patterns = None

    def _patterns(self):
        if self._alias_patterns is None:
            pats = []
            for inst in self.registry.all():
                words = set(inst.aliases) | {inst.name.lower()}
                if inst.asset_class == "crypto" and len(inst.base) >= 3:
                    words.add(inst.base.lower())
                for w in words:
                    if len(w) < 3:
                        continue
                    pats.append((re.compile(r"(?<![\w$])\$?" + re.escape(w) + r"(?![\w])", re.I), inst.symbol))
            self._alias_patterns = pats
        return self._alias_patterns

    def tag(self, text: str) -> tuple[list[str], list[str]]:
        symbols = sorted({sym for pat, sym in self._patterns() if pat.search(text)})
        tags = []
        if MACRO_TERMS.search(text):
            tags.append("macro")
        return symbols, tags

    def impact(self, text: str, category: str) -> float:
        score = SOURCE_BASE.get(category, 0.35)
        for pat, w in IMPACT_TERMS.items():
            if re.search(pat, text, re.I):
                score += w
        return round(min(1.0, score), 3)

    def parse(self, raw: bytes, feed: Feed) -> list[dict]:
        parsed = feedparser.parse(raw)
        items = []
        for e in parsed.entries[:60]:
            title = clean_text(e.get("title", ""))
            link = e.get("link") or e.get("id") or ""
            if not title or not link:
                continue
            summary = clean_text(e.get("summary", "") or e.get("description", ""))[:1000]
            tp = e.get("published_parsed") or e.get("updated_parsed")
            published = from_ts(_cal.timegm(tp)) if tp else utcnow()
            text = f"{title}. {summary}"
            symbols, tags = self.tag(text)
            items.append({
                "uid": hashlib.sha256((e.get("id") or link).encode()).hexdigest(),
                "source": feed.name, "category": feed.category, "title": title[:500], "url": link[:2000],
                "summary": summary, "published_at": min(published, utcnow()), "symbols": symbols, "tags": tags,
                "sentiment": self.scorer.score(title, summary), "impact": self.impact(text, feed.category),
            })
        return items

    async def fetch_feed(self, feed: Feed) -> list[dict]:
        r = await self.http.request("GET", feed.url, retries=1)
        return self.parse(r.content, feed)

    async def poll(self) -> list[NewsItem]:
        """Fetch all feeds concurrently, store unseen items, return the new ones."""
        results = await asyncio.gather(*(self.fetch_feed(f) for f in self.feeds), return_exceptions=True)
        candidates: dict[str, dict] = {}
        for feed, res in zip(self.feeds, results):
            st = self.feed_status[feed.name]
            st["at"] = time.time()
            if isinstance(res, Exception):
                st.update(ok=False, error=f"{type(res).__name__}: {res}"[:200])
                continue
            st.update(ok=True, error=None, items=len(res))
            for it in res:
                candidates.setdefault(it["uid"], it)
        return await self.store(list(candidates.values()))

    async def store(self, items: list[dict]) -> list[NewsItem]:
        if not items:
            return []
        async with self._sm() as s:
            known = set((await s.execute(select(NewsItem.uid).where(NewsItem.uid.in_([i["uid"] for i in items]))))
                        .scalars())
            new = [NewsItem(**i) for i in items if i["uid"] not in known]
            s.add_all(new)
            await s.commit()
        return sorted(new, key=lambda n: n.published_at, reverse=True)

    async def recent(self, symbol: str | None = None, hours: float = 24, limit: int = 100,
                     include_macro: bool = True) -> list[NewsItem]:
        since = utcnow() - timedelta(hours=hours)
        async with self._sm() as s:
            rows = (await s.execute(select(NewsItem).where(NewsItem.published_at >= since)
                                    .order_by(NewsItem.published_at.desc()).limit(1000))).scalars().all()
        if symbol is None:
            return list(rows[:limit])
        out = [r for r in rows if symbol in (r.symbols or []) or (include_macro and "macro" in (r.tags or []))]
        return out[:limit]

    async def symbol_sentiment(self, symbol: str, hours: float = 24, half_life_hours: float = 6) -> dict:
        """Time-decayed, impact-weighted sentiment for one instrument (macro items count half)."""
        items = await self.recent(symbol, hours=hours, limit=200)
        now = utcnow()
        num = den = 0.0
        direct = 0
        for it in items:
            age_h = max(0.0, (now - it.published_at).total_seconds() / 3600)
            w = math.pow(0.5, age_h / half_life_hours) * (0.3 + it.impact)
            if symbol not in (it.symbols or []):
                w *= 0.5
            else:
                direct += 1
            num += w * it.sentiment
            den += w
        score = num / den if den else 0.0
        return {"score": round(score, 4), "items": len(items), "direct_items": direct,
                "headlines": [news_to_dict(i) for i in items[:5]]}

    async def close(self) -> None:
        await self.http.aclose()


def news_to_dict(n: NewsItem) -> dict:
    return {"id": n.id, "source": n.source, "category": n.category, "title": n.title, "url": n.url,
            "summary": n.summary[:300], "published_at": n.published_at.isoformat(), "symbols": n.symbols or [],
            "tags": n.tags or [], "sentiment": n.sentiment, "impact": n.impact}
