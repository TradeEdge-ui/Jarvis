from __future__ import annotations

from jarvis.agents.base import Agent
from jarvis.intel.news import news_to_dict


class FinancialNewsAgent(Agent):
    name = "news"
    title = "Financial News Agent"
    role = "Reads the financial news wire, links stories to instruments and scores their tone and impact."
    responsibilities = [
        "Poll CoinDesk, Cointelegraph, MarketWatch and Federal Reserve press releases every 3 minutes",
        "De-duplicate, tag instruments (aliases) and macro themes (Fed, CPI, jobs, yields…)",
        "Score sentiment (VADER + finance lexicon) and impact (source + event keywords)",
        "Alert on high-impact stories, especially for instruments currently held",
        "Provide time-decayed, impact-weighted news sentiment per instrument",
    ]
    inputs = ["RSS feeds"]
    outputs = ["news.item", "news reports"]
    interval = 180.0
    initial_delay = 1.0
    color = "#f472b6"
    icon = "newspaper"

    async def run_cycle(self) -> None:
        new = await self.app.news.poll()
        failing = [k for k, v in self.app.news.feed_status.items() if v.get("ok") is False]
        self.metrics.update(new_items=len(new), failing_feeds=len(failing))
        if failing:
            self.log(f"feeds unavailable: {', '.join(failing)}", level="warning",
                     data={k: self.app.news.feed_status[k] for k in failing})
        if not new:
            return
        held = {p.symbol for p in await self.app.router.positions(max_age=10)}
        for n in new[:30]:
            d = news_to_dict(n)
            self.app.hub.broadcast("news", d)
            await self.publish("news.item", {k: d[k] for k in ("id", "title", "source", "symbols", "tags",
                                                              "sentiment", "impact")})
            hits = held.intersection(n.symbols or [])
            if n.impact >= 0.8 or (hits and n.impact >= 0.6):
                await self.app.notifier.notify(
                    f"{'Held position ' + ', '.join(sorted(hits)) + ': ' if hits else ''}{n.title}"[:200],
                    f"{n.source} · sentiment {n.sentiment:+.2f} · impact {n.impact:.2f}", category="news",
                    severity="warning" if hits else "info", data={"url": "/news", "link": n.url})
        tagged = sum(1 for n in new if n.symbols)
        self.log(f"{len(new)} new stories ({tagged} linked to instruments); most impactful: "
                 f"“{max(new, key=lambda x: x.impact).title[:120]}”", level="decision",
                 data={"new": [news_to_dict(n) for n in new[:10]]})

    async def on_analyze(self, payload: dict, msg) -> dict:
        sym = payload["symbol"]
        r = await self.app.news.symbol_sentiment(sym)
        conf = min(0.8, 0.15 * r["direct_items"] + 0.03 * (r["items"] - r["direct_items"]))
        tone = "positive" if r["score"] > 0.15 else "negative" if r["score"] < -0.15 else "neutral"
        summary = (f"{tone} ({r['score']:+.2f}) from {r['direct_items']} stories on {sym} and "
                   f"{r['items'] - r['direct_items']} macro stories in 24h") if r["items"] else "no relevant news in 24h"
        return {"agent": "news", "symbol": sym, "score": r["score"], "confidence": round(conf, 3), "summary": summary,
                "items": r["items"], "direct_items": r["direct_items"], "headlines": r["headlines"]}

    async def on_latest(self, payload: dict, msg) -> dict:
        items = await self.app.news.recent(payload.get("symbol"), hours=float(payload.get("hours", 48)),
                                           limit=int(payload.get("limit", 20)))
        return {"items": [news_to_dict(n) for n in items]}
