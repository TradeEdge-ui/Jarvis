"""Fundamental data: CoinGecko market structure for crypto; SEC EDGAR XBRL company facts for US equities.

Scores are explainable factor sums (each factor listed with its contribution). FX/metals have no free fundamental
feed wired in; the agent reports "no coverage" with zero confidence rather than inventing a view.
"""
from __future__ import annotations

import logging
import math
import time

from jarvis.market.instruments import Instrument
from jarvis.market.providers.base import HttpClient

log = logging.getLogger("jarvis.fundamentals")
GECKO = "https://api.coingecko.com/api/v3"
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
SEC_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"


def _clamp(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def score_crypto(m: dict) -> dict:
    factors: list[dict] = []

    def add(name, value, contribution, note):
        factors.append({"factor": name, "value": value, "contribution": round(contribution, 3), "note": note})

    mcap, vol = m.get("market_cap") or 0, m.get("total_volume") or 0
    if mcap > 0 and vol > 0:
        ratio = vol / mcap
        c = _clamp((math.log10(ratio) + 2) / 1.5) * 0.2
        add("liquidity (24h volume / market cap)", round(ratio, 4), c,
            "deep, actively traded" if ratio > 0.05 else "thin relative to size" if ratio < 0.01 else "normal")
    rank = m.get("market_cap_rank")
    if rank:
        c = 0.25 if rank <= 10 else 0.1 if rank <= 50 else 0.0 if rank <= 200 else -0.2
        add("market-cap rank", rank, c, "large-cap" if rank <= 10 else "mid-cap" if rank <= 50 else "small-cap")
    circ, mx, fdv = m.get("circulating_supply"), m.get("max_supply"), m.get("fully_diluted_valuation")
    if circ and mx:
        r = circ / mx
        c = 0.15 if r >= 0.9 else 0.0 if r >= 0.5 else -0.15
        add("supply issued (circulating / max)", round(r, 3), c, "little dilution ahead" if r >= 0.9 else
            "significant future issuance" if r < 0.5 else "moderate future issuance")
    elif fdv and mcap:
        r = fdv / mcap
        c = -0.15 if r > 1.5 else 0.0
        add("dilution overhang (FDV / market cap)", round(r, 3), c, "large unlock overhang" if r > 1.5 else "limited")
    ath = m.get("ath_change_percentage")
    if ath is not None:
        c = 0.1 if ath > -20 else -0.2 if ath < -80 else 0.0
        add("distance from all-time high (%)", round(ath, 1), c,
            "near highs" if ath > -20 else "deep drawdown" if ath < -80 else "mid-cycle")
    p30 = m.get("price_change_percentage_30d_in_currency")
    if p30 is not None:
        c = _clamp(p30 / 30) * 0.25
        add("30-day price change (%)", round(p30, 2), c, "uptrend" if p30 > 5 else "downtrend" if p30 < -5 else "flat")
    p7 = m.get("price_change_percentage_7d_in_currency")
    if p7 is not None:
        c = _clamp(p7 / 15) * 0.1
        add("7-day price change (%)", round(p7, 2), c, "")
    score = _clamp(sum(f["contribution"] for f in factors))
    quality = _clamp(0.5 + sum(f["contribution"] for f in factors if f["factor"].startswith(("liquidity", "market-cap",
                                                                                          "supply", "dilution"))), 0, 1)
    return {"score": round(score, 3), "quality": round(quality, 3), "confidence": round(min(0.7, 0.1 * len(factors)), 2),
            "factors": factors}


def _annual(facts: dict, *tags: str) -> list[tuple[str, float]]:
    """Fiscal-year 10-K values for the first matching tag, de-duplicated by period end, ascending."""
    g = facts.get("facts", {}).get("us-gaap", {})
    for tag in tags:
        node = g.get(tag)
        if not node:
            continue
        unit = next(iter(node["units"]))
        vals = {}
        for x in node["units"][unit]:
            if x.get("form") == "10-K" and x.get("fp") == "FY":
                start, end = x.get("start"), x.get("end")
                if start and end:   # flow items: keep ~12-month periods only
                    from datetime import date
                    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
                    if not 330 <= (d1 - d0).days <= 380:
                        continue
                vals[end] = float(x["val"])
        if vals:
            return sorted(vals.items())
    return []


def score_equity(facts: dict) -> dict:
    factors: list[dict] = []

    def add(name, value, contribution, note):
        factors.append({"factor": name, "value": value, "contribution": round(contribution, 3), "note": note})

    rev = _annual(facts, "RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet")
    ni = _annual(facts, "NetIncomeLoss")
    eps = _annual(facts, "EarningsPerShareDiluted", "EarningsPerShareBasic")
    liab = _annual(facts, "Liabilities")
    eq = _annual(facts, "StockholdersEquity")
    ca, cl = _annual(facts, "AssetsCurrent"), _annual(facts, "LiabilitiesCurrent")
    if len(rev) >= 2 and rev[-2][1] > 0:
        g = rev[-1][1] / rev[-2][1] - 1
        add("revenue growth YoY", f"{g * 100:.1f}%", _clamp(g / 0.2) * 0.3, f"FY ending {rev[-1][0]}")
    if rev and ni and rev[-1][1] > 0:
        m = ni[-1][1] / rev[-1][1]
        add("net margin", f"{m * 100:.1f}%", _clamp(m / 0.2) * 0.25, "")
    if len(eps) >= 2 and eps[-2][1] != 0:
        g = eps[-1][1] / abs(eps[-2][1]) - (1 if eps[-2][1] > 0 else -1)
        add("diluted EPS growth", f"{g * 100:.1f}%", _clamp(g / 0.25) * 0.2, f"{eps[-2][1]} → {eps[-1][1]}")
    if liab and eq and eq[-1][1] > 0:
        de = liab[-1][1] / eq[-1][1]
        add("liabilities / equity", round(de, 2), 0.1 if de < 1 else -0.15 if de > 3 else 0.0, "")
    if ca and cl and cl[-1][1] > 0:
        cr = ca[-1][1] / cl[-1][1]
        add("current ratio", round(cr, 2), 0.1 if cr > 1.5 else -0.1 if cr < 1 else 0.0, "")
    score = _clamp(sum(f["contribution"] for f in factors))
    return {"score": round(score, 3), "quality": round(_clamp(0.5 + score / 2, 0, 1), 3),
            "confidence": round(min(0.7, 0.14 * len(factors)), 2), "factors": factors,
            "entity": facts.get("entityName")}


class FundamentalsService:
    def __init__(self, user_agent: str, sec_user_agent: str | None):
        self.gecko = HttpClient(user_agent, timeout=20)
        self.sec = HttpClient(sec_user_agent, timeout=30) if sec_user_agent else None
        self.crypto: dict[str, dict] = {}
        self.crypto_at: float | None = None
        self._ciks: dict[str, int] | None = None
        self._facts: dict[str, tuple[float, dict]] = {}
        self.last_error: str | None = None

    async def refresh_crypto(self, insts: list[Instrument], force: bool = False) -> None:
        ids = sorted({i.coingecko_id for i in insts if i.coingecko_id})
        if not ids or (not force and self.crypto_at and time.time() - self.crypto_at < 900):
            return
        try:
            rows = await self.gecko.get_json(f"{GECKO}/coins/markets", params={
                "vs_currency": "usd", "ids": ",".join(ids), "price_change_percentage": "7d,30d"})
            self.crypto = {r["id"]: r for r in rows}
            self.crypto_at = time.time()
            self.last_error = None
        except Exception as e:
            self.last_error = f"CoinGecko: {type(e).__name__}: {e}"[:200]
            log.warning("coingecko refresh failed: %s", e)

    async def equity_facts(self, ticker: str) -> dict | None:
        if self.sec is None:
            return None
        cached = self._facts.get(ticker)
        if cached and time.time() - cached[0] < 86400:
            return cached[1]
        if self._ciks is None:
            data = await self.sec.get_json(SEC_TICKERS)
            self._ciks = {v["ticker"].upper(): int(v["cik_str"]) for v in data.values()}
        cik = self._ciks.get(ticker.upper())
        if cik is None:
            return None
        facts = await self.sec.get_json(SEC_FACTS.format(cik=cik))
        self._facts[ticker] = (time.time(), facts)
        return facts

    async def analyze(self, inst: Instrument) -> dict:
        if inst.asset_class == "crypto":
            m = self.crypto.get(inst.coingecko_id or "")
            if not m:
                return {"score": 0.0, "confidence": 0.0, "coverage": False,
                        "summary": "No CoinGecko data yet" + (f" ({self.last_error})" if self.last_error else "")}
            r = score_crypto(m)
            r.update(coverage=True, source="CoinGecko", metrics={k: m.get(k) for k in (
                "market_cap", "market_cap_rank", "total_volume", "circulating_supply", "max_supply",
                "fully_diluted_valuation", "ath", "ath_change_percentage", "price_change_percentage_7d_in_currency",
                "price_change_percentage_30d_in_currency", "last_updated")})
            return r
        if inst.asset_class == "equity" and inst.sec_ticker:
            if self.sec is None:
                return {"score": 0.0, "confidence": 0.0, "coverage": False,
                        "summary": "SEC fundamentals disabled: set JARVIS_SEC_USER_AGENT ('App contact@domain')"}
            try:
                facts = await self.equity_facts(inst.sec_ticker)
            except Exception as e:
                return {"score": 0.0, "confidence": 0.0, "coverage": False, "summary": f"SEC EDGAR error: {e}"[:200]}
            if not facts:
                return {"score": 0.0, "confidence": 0.0, "coverage": False, "summary": "ticker not found in SEC EDGAR"}
            r = score_equity(facts)
            r.update(coverage=True, source="SEC EDGAR")
            return r
        return {"score": 0.0, "confidence": 0.0, "coverage": False,
                "summary": f"No fundamental data source for {inst.asset_class} instruments in this configuration"}

    async def close(self) -> None:
        await self.gecko.aclose()
        if self.sec:
            await self.sec.aclose()
