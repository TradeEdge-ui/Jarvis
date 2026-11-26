from __future__ import annotations

import numpy as np

from jarvis.agents.base import Agent
from jarvis.market import indicators as ta


def _f(x):
    return None if x is None or not np.isfinite(x) else float(x)


def technical_report(symbol: str, tf: str, arr: np.ndarray, htf_arr: np.ndarray | None, price: float | None) -> dict:
    o, h, l, c, v = arr[:, 1], arr[:, 2], arr[:, 3], arr[:, 4], arr[:, 5]
    px = price or float(c[-1])
    e20, e50, e200 = ta.ema(c, 20), ta.ema(c, 50), ta.ema(c, 200)
    rsi = ta.rsi(c, 14)
    macd, sig, hist = ta.macd(c)
    up, mid, lo = ta.bollinger(c, 20, 2)
    atr = ta.atr(h, l, c, 14)
    adx, pdi, mdi = ta.adx(h, l, c, 14)
    k, d = ta.stochastic(h, l, c)
    obv = ta.obv(c, v)
    vz = ta.zscore(v, 20)
    dh, dl = ta.donchian(h, l, 20)
    levels = ta.swing_levels(h, l, c)
    signals: list[str] = []

    def sgn(x):
        return 0.0 if x is None else float(np.sign(x))

    L = lambda a: _f(a[-1])
    trend_parts = [sgn(px - (L(e50) or px)), sgn((L(e20) or 0) - (L(e50) or 0))]
    if L(e200):
        trend_parts.append(sgn((L(e50) or 0) - L(e200)))
    if L(pdi) is not None and L(mdi) is not None:
        trend_parts.append(sgn(L(pdi) - L(mdi)))
    adx_v = L(adx) or 0.0
    trend = float(np.mean(trend_parts)) * min(1.0, 0.4 + adx_v / 40)
    signals.append(f"trend {'up' if trend > 0.2 else 'down' if trend < -0.2 else 'flat'} (ADX {adx_v:.0f})")
    r = L(rsi)
    mom = 0.0
    if r is not None:
        mom = float(np.clip((r - 50) / 25, -1, 1))
        if r > 75:
            mom -= 0.3
            signals.append(f"RSI {r:.0f} overbought")
        elif r < 25:
            mom += 0.3
            signals.append(f"RSI {r:.0f} oversold")
        else:
            signals.append(f"RSI {r:.0f}")
    hv, hp = L(hist), _f(hist[-2]) if len(hist) > 1 else None
    if hv is not None:
        mom = 0.6 * mom + 0.4 * sgn(hv)
        if hp is not None and np.sign(hv) != np.sign(hp):
            signals.append(f"MACD {'bullish' if hv > 0 else 'bearish'} crossover")
    htf = 0.0
    htf_note = None
    if htf_arr is not None and len(htf_arr) >= 60:
        hc = htf_arr[:, 4]
        he20, he50 = ta.ema(hc, 20), ta.ema(hc, 50)
        if np.isfinite(he50[-1]):
            htf = 0.5 * sgn(hc[-1] - he50[-1]) + 0.5 * sgn(he20[-1] - he50[-1])
            htf_note = "higher timeframe " + ("bullish" if htf > 0 else "bearish" if htf < 0 else "mixed")
            signals.append(htf_note)
    vol = 0.0
    if len(obv) > 21:
        slope = np.polyfit(np.arange(20), obv[-20:], 1)[0]
        vol = float(np.clip(slope / (np.mean(np.abs(np.diff(obv[-21:]))) + 1e-12), -1, 1))
    vzl = L(vz)
    if vzl is not None and vzl > 2:
        signals.append(f"volume surge (z={vzl:.1f})")
    bbpos = None
    if L(up) and L(lo) and L(up) > L(lo):
        bbpos = (px - L(lo)) / (L(up) - L(lo))
        if bbpos > 1:
            signals.append("closed above upper Bollinger band")
        elif bbpos < 0:
            signals.append("closed below lower Bollinger band")
    if L(dh) and px > L(dh):
        signals.append("breaking 20-bar high")
    elif L(dl) and px < L(dl):
        signals.append("breaking 20-bar low")
    comps = {"trend": trend, "momentum": mom, "higher_timeframe": htf, "volume": vol}
    score = float(np.clip(0.35 * trend + 0.25 * mom + 0.25 * htf + 0.15 * vol, -1, 1))
    signs = [np.sign(x) for x in comps.values() if abs(x) > 0.05]
    agreement = abs(sum(signs)) / len(signs) if signs else 0.0
    confidence = float(np.clip(0.3 + 0.5 * agreement + 0.2 * min(1.0, adx_v / 30), 0, 1)) if len(c) >= 200 else 0.3
    atr_v = L(atr)
    stance = "bullish" if score > 0.25 else "bearish" if score < -0.25 else "neutral"
    summary = f"{stance} ({score:+.2f}) on {tf}: " + "; ".join(signals[:5])
    return {"agent": "technical", "symbol": symbol, "timeframe": tf, "score": round(score, 4),
            "confidence": round(confidence, 3), "stance": stance, "summary": summary, "signals": signals,
            "components": {k2: round(v2, 3) for k2, v2 in comps.items()},
            "details": {"price": px, "ema20": L(e20), "ema50": L(e50), "ema200": L(e200), "rsi": r, "macd": L(macd),
                        "macd_signal": L(sig), "macd_hist": hv, "bb_upper": L(up), "bb_mid": L(mid), "bb_lower": L(lo),
                        "bb_position": bbpos, "atr": atr_v, "atr_pct": (atr_v / px * 100) if atr_v else None,
                        "adx": adx_v, "plus_di": L(pdi), "minus_di": L(mdi), "stoch_k": L(k), "stoch_d": L(d),
                        "volume_z": vzl, "donchian_high": L(dh), "donchian_low": L(dl)},
            "levels": levels, "bar_ts": int(arr[-1, 0]), "bars": len(arr)}


class TechnicalAnalysisAgent(Agent):
    name = "technical"
    title = "Technical Analysis Agent"
    role = "Reads price action: trend, momentum, volatility, volume and key levels on two timeframes."
    responsibilities = [
        "Compute EMA 20/50/200, RSI, MACD, Bollinger, ATR, ADX/DMI, Stochastic, OBV, volume z-score, Donchian",
        "Detect support/resistance from clustered swing pivots",
        "Blend trend, momentum, higher-timeframe and volume evidence into a score in [−1, 1] with confidence",
        "Refresh a technical snapshot of every watchlist instrument each minute for the UI",
    ]
    inputs = ["closed candles at the trading and trend timeframes"]
    outputs = ["technical reports"]
    interval = 60.0
    initial_delay = 5.0
    concurrency = 3
    color = "#22d3ee"
    icon = "candlestick"

    async def analyze(self, symbol: str, tf: str | None = None, htf: str | None = None) -> dict:
        ts = self.app.settings.trading
        tf, htf = tf or ts.timeframe, htf or ts.trend_timeframe
        bars = await self.app.market.candles(symbol, tf, 400, closed_only=True)
        if len(bars) < 60:
            return {"agent": "technical", "symbol": symbol, "score": 0.0, "confidence": 0.0,
                    "summary": f"insufficient {tf} history ({len(bars)} bars)"}
        arr = np.array([b.to_list() for b in bars])
        try:
            hb = await self.app.market.candles(symbol, htf, 300, closed_only=True)
            harr = np.array([b.to_list() for b in hb]) if hb else None
        except Exception:
            harr = None
        return technical_report(symbol, tf, arr, harr, self.app.market.price(symbol))

    async def on_analyze(self, payload: dict, msg) -> dict:
        return await self.analyze(payload["symbol"], payload.get("timeframe"), payload.get("trend_timeframe"))

    async def run_cycle(self) -> None:
        latest = {}
        for sym in self.app.settings.trading.watchlist:
            if self.app.registry.maybe(sym) is None:
                continue
            try:
                r = await self.analyze(sym)
            except Exception as e:
                self.log(f"analysis of {sym} failed: {e}", level="warning")
                continue
            latest[sym] = {k: r.get(k) for k in ("score", "confidence", "stance", "summary", "signals", "details",
                                                 "levels", "timeframe", "bar_ts", "components")}
        if latest:
            await self.memory.set("latest", latest)
            bull = sum(1 for r in latest.values() if r.get("stance") == "bullish")
            bear = sum(1 for r in latest.values() if r.get("stance") == "bearish")
            self.metrics.update(bullish=bull, bearish=bear, analysed=len(latest))
            self.app.hub.broadcast("technical", {"latest": latest}, key="latest")
            self.log(f"technical snapshot: {bull} bullish, {bear} bearish, {len(latest) - bull - bear} neutral")
