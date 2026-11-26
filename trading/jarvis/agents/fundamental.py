from __future__ import annotations

from jarvis.agents.base import Agent


class FundamentalAnalysisAgent(Agent):
    name = "fundamental"
    title = "Fundamental Analysis Agent"
    role = "Judges asset quality: market structure for crypto, financial statements for equities."
    responsibilities = [
        "Crypto (CoinGecko): liquidity, market-cap rank, supply dilution, distance from ATH, 7d/30d trend",
        "US equities (SEC EDGAR XBRL): revenue growth, net margin, EPS growth, leverage, liquidity ratios",
        "Return an explainable factor table, a directional score and a quality score",
        "Say plainly when an asset class has no fundamental coverage instead of guessing",
    ]
    inputs = ["CoinGecko /coins/markets", "SEC EDGAR company facts (when JARVIS_SEC_USER_AGENT is set)"]
    outputs = ["fundamental reports"]
    interval = 900.0
    initial_delay = 2.0
    color = "#a78bfa"
    icon = "landmark"

    async def run_cycle(self) -> None:
        insts = [i for s in self.app.settings.trading.watchlist if (i := self.app.registry.maybe(s))]
        await self.app.fundamentals.refresh_crypto([i for i in insts if i.asset_class == "crypto"], force=True)
        covered = 0
        summary = {}
        for inst in insts:
            r = await self.app.fundamentals.analyze(inst)
            covered += bool(r.get("coverage"))
            summary[inst.symbol] = {k: r.get(k) for k in ("score", "quality", "confidence", "coverage", "summary")}
        await self.memory.set("latest", summary)
        self.metrics.update(covered=covered, instruments=len(insts),
                            error=self.app.fundamentals.last_error)
        if self.app.fundamentals.last_error:
            self.log(f"fundamental refresh degraded: {self.app.fundamentals.last_error}", level="warning")
        else:
            self.log(f"fundamentals refreshed for {covered}/{len(insts)} instruments")

    async def on_analyze(self, payload: dict, msg) -> dict:
        inst = self.app.registry.get(payload["symbol"])
        if inst.asset_class == "crypto" and not self.app.fundamentals.crypto:
            await self.app.fundamentals.refresh_crypto([inst])
        r = await self.app.fundamentals.analyze(inst)
        if r.get("coverage") and "summary" not in r:
            top = sorted(r.get("factors", []), key=lambda f: -abs(f["contribution"]))[:3]
            r["summary"] = f"score {r['score']:+.2f}, quality {r['quality']:.2f}: " + "; ".join(
                f"{f['factor']} {f['value']} ({f['note'] or 'n/a'})" for f in top)
        return {"agent": "fundamental", "symbol": inst.symbol, **r}
