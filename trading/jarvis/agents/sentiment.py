from __future__ import annotations

import numpy as np

from jarvis.agents.base import Agent
from jarvis.timeutil import utcnow


class MarketSentimentAgent(Agent):
    name = "sentiment"
    title = "Market Sentiment Agent"
    role = "Measures crowd psychology: fear & greed, market breadth and relative strength."
    responsibilities = [
        "Track the Crypto Fear & Greed Index and its 7-day trend",
        "Measure breadth (share of the watchlist above its EMA50) and advancers vs decliners",
        "Gauge the overall news mood across all stories",
        "Score each instrument: contrarian extremes of fear/greed, breadth, and relative strength vs the basket",
    ]
    inputs = ["alternative.me Fear & Greed", "Market Research scan", "news store"]
    outputs = ["sentiment.update", "sentiment reports"]
    interval = 300.0
    initial_delay = 4.0
    color = "#facc15"
    icon = "gauge"

    async def run_cycle(self) -> None:
        await self.app.fng.refresh()
        scan = self.app.supervisor.get("research").memory.get("scan") or {}
        ov = scan.get("overview", {})
        items = await self.app.news.recent(None, hours=24, limit=500)
        news_mood = float(np.mean([i.sentiment for i in items])) if items else None
        fg = self.app.fng.latest
        mood = {"fear_greed": fg, "fear_greed_trend_7d": self.app.fng.trend(), "breadth": ov.get("breadth_above_ema50"),
                "advancers": ov.get("advancers"), "decliners": ov.get("decliners"), "news_mood_24h": news_mood,
                "news_items_24h": len(items), "ts": utcnow().isoformat(), "error": self.app.fng.last_error}
        await self.memory.set("market_mood", mood)
        self.metrics.update(fear_greed=fg["value"] if fg else None, news_mood=news_mood)
        await self.publish("sentiment.update", mood)
        self.app.hub.broadcast("sentiment", mood, key="mood")
        self.log(f"market mood: Fear & Greed {fg['value']} ({fg['label']})" if fg else "Fear & Greed unavailable",
                 level="decision" if fg else "warning", data=mood)

    async def on_analyze(self, payload: dict, msg) -> dict:
        sym = payload["symbol"]
        inst = self.app.registry.get(sym)
        mood = self.memory.get("market_mood") or {}
        parts: list[tuple[str, float, str]] = []
        fg = (mood.get("fear_greed") or {}).get("value") if mood.get("fear_greed") else None
        if fg is not None and inst.asset_class == "crypto":
            if fg <= 25 or fg >= 75:
                v = float(np.clip((50 - fg) / 50, -1, 1)) * 0.6
                parts.append(("fear_greed", v, f"F&G {fg}: {'extreme fear (contrarian bullish)' if fg <= 25 else 'extreme greed (contrarian bearish)'}"))
            else:
                parts.append(("fear_greed", 0.0, f"F&G {fg}: no extreme"))
        b = mood.get("breadth")
        if b is not None:
            parts.append(("breadth", float(np.clip((b - 0.5) * 2, -1, 1)) * 0.5,
                          f"{b * 100:.0f}% of the watchlist above EMA50"))
        scan = self.app.supervisor.get("research").memory.get("scan") or {}
        row = next((r for r in scan.get("rows", []) if r["symbol"] == sym), None)
        med = (scan.get("overview") or {}).get("median_change_24h")
        if row and row.get("change_24h") is not None and med is not None:
            rs = row["change_24h"] - med
            parts.append(("relative_strength", float(np.clip(rs / 5, -1, 1)) * 0.5,
                          f"24h {row['change_24h']:+.2f}% vs basket median {med:+.2f}%"))
        if not parts:
            return {"agent": "sentiment", "symbol": sym, "score": 0.0, "confidence": 0.0,
                    "summary": "no sentiment data yet"}
        score = float(np.clip(sum(p[1] for p in parts), -1, 1))
        conf = 0.25 + 0.1 * len(parts) + (0.15 if fg is not None and inst.asset_class == "crypto" else 0)
        return {"agent": "sentiment", "symbol": sym, "score": round(score, 4), "confidence": round(min(conf, 0.7), 3),
                "summary": "; ".join(p[2] for p in parts), "components": {p[0]: round(p[1], 3) for p in parts}}

    async def on_mood(self, payload: dict, msg) -> dict:
        return self.memory.get("market_mood") or {}
