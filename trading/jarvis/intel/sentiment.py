"""Headline sentiment: VADER (rule-based, MIT) extended with a finance/crypto lexicon.

VADER's general-purpose lexicon misses market vocabulary ("plunge", "rally", "hack", "outflows"...). The additions
below use VADER's −4…+4 valence scale. Output is VADER's normalised compound score in [−1, 1].
"""
from __future__ import annotations

import html
import re

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

FINANCE_LEXICON = {
    "surge": 2.4, "surges": 2.4, "surged": 2.4, "soar": 2.6, "soars": 2.6, "soared": 2.6, "rally": 2.2,
    "rallies": 2.2, "rallied": 2.2, "jump": 1.6, "jumps": 1.6, "jumped": 1.6, "gain": 1.4, "gains": 1.4,
    "rise": 1.1, "rises": 1.1, "rising": 1.0, "climb": 1.3, "climbs": 1.3, "rebound": 1.8, "rebounds": 1.8,
    "recovery": 1.4, "recovers": 1.5, "bullish": 2.5, "bull": 1.5, "breakout": 1.6, "outperform": 1.8,
    "outperforms": 1.8, "beat": 1.4, "beats": 1.6, "upgrade": 1.6, "upgrades": 1.6, "upgraded": 1.6,
    "approval": 1.8, "approves": 1.8, "approved": 1.6, "inflows": 1.6, "inflow": 1.5, "adoption": 1.4,
    "accumulate": 1.2, "accumulation": 1.2, "record": 0.8, "high": 0.3, "highs": 0.8, "optimism": 1.8,
    "profit": 1.4, "profits": 1.4, "profitable": 1.6, "partnership": 1.2, "launches": 0.8, "easing": 0.8,
    "cut": 0.2, "cuts": 0.2, "stimulus": 1.2, "boost": 1.6, "boosts": 1.6, "strong": 1.2, "strength": 1.2,
    "plunge": -2.8, "plunges": -2.8, "plunged": -2.8, "crash": -3.0, "crashes": -3.0, "crashed": -3.0,
    "slump": -2.2, "slumps": -2.2, "tumble": -2.2, "tumbles": -2.2, "tumbled": -2.2, "drop": -1.4,
    "drops": -1.5, "dropped": -1.5, "fall": -1.3, "falls": -1.4, "fell": -1.4, "slide": -1.5, "slides": -1.6,
    "sink": -1.8, "sinks": -1.8, "selloff": -2.4, "sell-off": -2.4, "dump": -2.0, "dumps": -2.0,
    "liquidation": -2.0, "liquidations": -2.0, "liquidated": -2.2, "bearish": -2.5, "bear": -1.5,
    "hack": -3.0, "hacked": -3.0, "exploit": -2.8, "exploited": -2.8, "breach": -2.4, "stolen": -2.6,
    "lawsuit": -2.0, "sues": -2.0, "sued": -2.0, "charges": -1.6, "fraud": -3.2, "scam": -3.0,
    "bankruptcy": -3.2, "bankrupt": -3.2, "insolvent": -3.0, "insolvency": -3.0, "downgrade": -2.0,
    "downgrades": -2.0, "downgraded": -2.0, "miss": -1.2, "misses": -1.6, "missed": -1.4, "underperform": -1.8,
    "rejects": -1.8, "rejected": -1.8, "rejection": -1.6, "ban": -2.2, "bans": -2.2, "banned": -2.2,
    "crackdown": -2.2, "outflows": -1.6, "outflow": -1.5, "recession": -2.4, "inflation": -0.8,
    "layoffs": -2.0, "delisting": -2.4, "delist": -2.4, "delisted": -2.4, "halt": -1.6, "halts": -1.6,
    "halted": -1.6, "volatile": -0.6, "volatility": -0.5, "fears": -1.8, "fear": -1.6, "uncertainty": -1.2,
    "losses": -1.8, "loss": -1.4, "warning": -1.4, "warns": -1.5, "weak": -1.2, "weakness": -1.3,
    "probe": -1.4, "investigation": -1.4, "default": -1.6, "tariff": -0.8, "tariffs": -0.8, "sanctions": -1.2,
    "hike": -0.6, "hikes": -0.6, "hawkish": -1.0, "dovish": 0.8, "capitulation": -2.4, "panic": -2.6,
}

_TAGS = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def clean_text(text: str) -> str:
    return _WS.sub(" ", html.unescape(_TAGS.sub(" ", text or ""))).strip()


class SentimentScorer:
    def __init__(self) -> None:
        self._vader = SentimentIntensityAnalyzer()
        self._vader.lexicon.update(FINANCE_LEXICON)

    def score(self, title: str, summary: str = "") -> float:
        """Compound sentiment in [-1, 1]; the headline counts double (summaries are often boilerplate)."""
        t = clean_text(title)
        s = clean_text(summary)[:400]
        ct = self._vader.polarity_scores(t)["compound"] if t else 0.0
        if not s:
            return ct
        cs = self._vader.polarity_scores(s)["compound"]
        return round((2 * ct + cs) / 3, 4)
