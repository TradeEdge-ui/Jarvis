from __future__ import annotations

import numpy as np

from jarvis.agents.base import Agent
from jarvis.market import indicators as ta
from jarvis.trading.metrics import correlation_matrix
from jarvis.timeutil import utcnow


class MarketResearchAgent(Agent):
    name = "research"
    title = "Market Research Agent"
    role = "Scans the whole watchlist, classifies market regimes and ranks where opportunity is."
    responsibilities = [
        "Measure 24h/7d moves, volatility (ATR%), trend strength (ADX) and volume surges for every instrument",
        "Classify each market's regime: trending up/down, ranging or volatile",
        "Rank opportunities and hand the Orchestrator a candidate list each cycle",
        "Maintain the cross-asset correlation matrix used by the Risk agent",
    ]
    inputs = ["1h candles (Market Data service)"]
    outputs = ["research.scan", "candidates", "correlation matrix"]
    interval = 120.0
    initial_delay = 3.0
    color = "#38bdf8"
    icon = "radar"

    async def run_cycle(self) -> None:
        rows, closes = [], {}
        for sym in self.app.settings.trading.watchlist:
            if self.app.registry.maybe(sym) is None:
                continue
            try:
                c = await self.app.market.candles(sym, "1h", 300)
            except Exception as e:
                self.log(f"no 1h data for {sym}: {e}", level="warning")
                continue
            if len(c) < 60:
                continue
            a = np.array([x.to_list() for x in c])
            h, l, cl, v = a[:, 2], a[:, 3], a[:, 4], a[:, 5]
            price = self.app.market.price(sym) or float(cl[-1])
            atr = ta.atr(h, l, cl, 14)
            adx, pdi, mdi = ta.adx(h, l, cl, 14)
            ema50 = ta.ema(cl, 50)
            ch24 = (price / cl[-25] - 1) * 100 if len(cl) > 25 else None
            ch7d = (price / cl[-169] - 1) * 100 if len(cl) > 169 else None
            vol24 = float(v[-24:].sum())
            prev = v[-24 * 8:-24] if len(v) >= 24 * 8 else v[:-24]
            vol_ratio = vol24 / (prev.sum() / max(1, len(prev) / 24)) if len(prev) >= 24 and prev.sum() > 0 else None
            win = min(240, len(cl))
            hi, lo = float(h[-win:].max()), float(l[-win:].min())
            pos = (price - lo) / (hi - lo) if hi > lo else 0.5
            atr_pct = float(atr[-1] / price * 100) if np.isfinite(atr[-1]) else None
            adx_v = ta.last(adx)
            up = (ta.last(pdi) or 0) > (ta.last(mdi) or 0)
            regime = "ranging"
            if adx_v and adx_v >= 25:
                regime = "trending up" if up else "trending down"
            elif adx_v and adx_v < 20:
                regime = "ranging"
            else:
                regime = "transitional"
            med_atr = float(np.nanmedian(atr[-120:] / cl[-120:] * 100)) if len(cl) >= 120 else atr_pct
            if atr_pct and med_atr and atr_pct > 1.8 * med_atr:
                regime = "volatile"
            momentum = (ch24 or 0) / max(0.5, (atr_pct or 1) * 4.9)    # 24h move in units of daily ATR (~√24 × 1h ATR)
            score = (0.35 * min(2.0, abs(momentum)) + 0.3 * min(1.0, (adx_v or 0) / 40)
                     + 0.2 * min(2.0, (vol_ratio or 1) - 1 if vol_ratio and vol_ratio > 1 else 0)
                     + 0.15 * (1 if pos > 0.9 or pos < 0.1 else 0))
            rows.append({"symbol": sym, "price": price, "change_24h": ch24, "change_7d": ch7d, "atr_pct": atr_pct,
                         "adx": adx_v, "regime": regime, "volume_ratio": vol_ratio, "range_position": pos,
                         "above_ema50": bool(price > ema50[-1]) if np.isfinite(ema50[-1]) else None,
                         "range_high": hi, "range_low": lo, "opportunity": round(score, 4)})
            closes[sym] = [float(x) for x in cl[-169:]]
        if not rows:
            self.log("market scan produced no data (market data unavailable)", level="warning")
            return
        rows.sort(key=lambda r: -r["opportunity"])
        k = self.app.settings.trading.analysis_symbols_per_cycle
        candidates = [r["symbol"] for r in rows[:k]]
        corr = correlation_matrix(closes)
        above = [r for r in rows if r["above_ema50"] is not None]
        changes = [r["change_24h"] for r in rows if r["change_24h"] is not None]
        regimes: dict[str, int] = {}
        for r in rows:
            regimes[r["regime"]] = regimes.get(r["regime"], 0) + 1
        overview = {
            "instruments": len(rows), "breadth_above_ema50": (sum(r["above_ema50"] for r in above) / len(above)) if above else None,
            "avg_change_24h": float(np.mean(changes)) if changes else None,
            "median_change_24h": float(np.median(changes)) if changes else None,
            "advancers": sum(1 for x in changes if x > 0), "decliners": sum(1 for x in changes if x < 0),
            "leaders": [r["symbol"] for r in sorted(rows, key=lambda r: -(r["change_24h"] or -1e9))[:3]],
            "laggards": [r["symbol"] for r in sorted(rows, key=lambda r: (r["change_24h"] or 1e9))[:3]],
            "regimes": regimes, "ts": utcnow().isoformat(),
        }
        scan = {"rows": rows, "candidates": candidates, "overview": overview}
        await self.memory.set("scan", scan)
        await self.memory.set("correlations", corr)
        self.metrics.update(instruments=len(rows), breadth=overview["breadth_above_ema50"])
        await self.publish("research.scan", {"candidates": candidates, "overview": overview})
        self.app.hub.broadcast("research", scan, key="scan")
        reg = ", ".join(f"{n} {k2}" for k2, n in regimes.items())
        self.log(f"scanned {len(rows)} markets — {overview['advancers']} up / {overview['decliners']} down; regimes: {reg}; "
                 f"top candidates: {', '.join(candidates)}", level="decision",
                 data={"overview": overview, "top": rows[:k]})

    async def on_candidates(self, payload: dict, msg) -> dict:
        scan = self.memory.get("scan") or {}
        return {"candidates": scan.get("candidates", []), "overview": scan.get("overview", {})}

    async def on_correlations(self, payload: dict, msg) -> dict:
        return {"matrix": self.memory.get("correlations") or {}}

    async def on_scan(self, payload: dict, msg) -> dict:
        return self.memory.get("scan") or {}
