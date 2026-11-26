from __future__ import annotations

import math

import numpy as np

from jarvis.agents.base import Agent
from jarvis.trading import strategies as S

ANALYST_WEIGHTS = {"technical": 0.25, "sentiment": 0.10, "news": 0.10, "fundamental": 0.10}
STRATEGY_WEIGHT = 0.45


class TradingStrategyAgent(Agent):
    name = "strategy"
    title = "Trading Strategy Agent"
    role = "Turns signals and analyst reports into concrete trade proposals with stop and target."
    responsibilities = [
        "Run the strategy library (EMA trend, RSI reversion, Donchian breakout, MACD momentum) on closed bars",
        "Apply the evidence gate: only strategies whose walk-forward out-of-sample results pass may open trades",
        "Blend strategy votes (45%) with technical (25%), sentiment, news and fundamental (10% each) evidence",
        "Apply vetoes (strongly negative news against a long, poor asset quality) and propose exits",
        "Weight strategies by their latest out-of-sample performance from the Backtesting agent",
    ]
    inputs = ["closed candles", "analyst reports", "backtest.evaluation"]
    outputs = ["trade proposals (buy / sell / close / hold)", "strategy.weights"]
    interval = 600.0
    initial_delay = 30.0
    subscriptions = ("backtest.evaluation",)
    concurrency = 2
    color = "#34d399"
    icon = "git-branch"

    # ------------------------------------------------------------------ evidence
    def weight_for(self, symbol: str, strategy: str) -> tuple[float, str]:
        ts = self.app.settings.trading
        if ts.evidence_gate_pf <= 0:
            return 1.0, "evidence gate disabled"
        ev = (self.memory.get("evaluation") or {}).get(symbol, {}).get(strategy)
        if not ev:
            return 0.0, "not yet evaluated by the Backtesting agent"
        oos = ev.get("out_of_sample") or {}
        pf, n = oos.get("profit_factor"), oos.get("trades") or 0
        if pf is None or n < ts.evidence_min_trades:
            return 0.0, f"out-of-sample evidence too thin ({n} trades, min {ts.evidence_min_trades})"
        if pf < ts.evidence_gate_pf:
            return 0.0, f"out-of-sample profit factor {pf:.2f} < gate {ts.evidence_gate_pf}"
        w = (0.4 + 0.6 * min(1.0, (pf - ts.evidence_gate_pf) / 0.75)) * min(1.0, n / max(1, 2 * ts.evidence_min_trades))
        return round(max(0.1, w), 3), f"out-of-sample PF {pf:.2f} over {n} trades"

    async def on_backtest_evaluation(self, payload: dict, msg) -> None:
        await self.memory.set("evaluation", payload.get("results", {}))
        weights = {sym: {st: self.weight_for(sym, st)[0] for st in strats}
                   for sym, strats in payload.get("results", {}).items()}
        await self.memory.set("weights", weights)
        eligible = sum(1 for strats in weights.values() for w in strats.values() if w > 0)
        total = sum(len(s) for s in weights.values())
        self.metrics.update(eligible_pairs=eligible, evaluated_pairs=total)
        self.log(f"strategy weights updated from walk-forward evaluation: {eligible}/{total} symbol×strategy pairs "
                 f"pass the evidence gate", level="decision", data={"weights": weights})
        await self.publish("strategy.weights", {"weights": weights, "eligible": eligible, "total": total})

    async def run_cycle(self) -> None:
        w = self.memory.get("weights") or {}
        self.metrics["eligible_pairs"] = sum(1 for s in w.values() for v in s.values() if v > 0)

    # ------------------------------------------------------------------ proposals
    async def on_propose(self, payload: dict, msg) -> dict:
        sym = payload["symbol"]
        ts = self.app.settings.trading
        tf = payload.get("timeframe") or ts.timeframe
        reports: dict = payload.get("reports") or {}
        position: dict | None = payload.get("position")
        bars = await self.app.market.candles(sym, tf, 600, closed_only=True)
        hold = lambda reason, **kw: {"action": "hold", "symbol": sym, "direction": 0, "confidence": 0.0,
                                     "composite": kw.pop("composite", 0.0), "reasons": [reason], **kw}
        if len(bars) < S.WARMUP:
            return hold(f"insufficient history: {len(bars)} closed {tf} bars (< {S.WARMUP})")
        arr = np.array([b.to_list() for b in bars])
        enabled = [n for n, c in ts.strategies.items() if c.enabled and n in S.FUNCS]
        if not enabled:
            return hold("no strategies enabled")
        sigs = {n: S.compute(n, arr, ts.strategies[n].params) for n in enabled}
        price = self.app.market.price(sym) or float(arr[-1, 4])
        atr = next((float(s.features["atr"][-1]) for s in sigs.values() if "atr" in s.features
                    and np.isfinite(s.features["atr"][-1])), None)
        atr_pct = atr / price * 100 if atr else None
        biases = {n: round(float(s.bias[-1]), 3) for n, s in sigs.items()}

        def analyst(name):
            r = reports.get(name) or {}
            return float(r.get("score") or 0.0), float(r.get("confidence") or 0.0)

        analyst_part = sum(w * analyst(n)[0] * analyst(n)[1] for n, w in ANALYST_WEIGHTS.items())
        bar_ts = int(arr[-1, 0])

        # ---------------------------------------------------------- exits for an open position
        if position:
            d = 1 if position["qty"] > 0 else -1
            strat = position.get("strategy")
            def exit_fired(n):
                return bool(sigs[n].exit_long[-1]) if d > 0 else bool(sigs[n].exit_short[-1])
            own = strat in sigs and exit_fired(strat)
            votes = [n for n in enabled if exit_fired(n)]
            against = -d * (analyst_part / sum(ANALYST_WEIGHTS.values()))
            reasons = []
            if own:
                reasons.append(f"{S.SPECS[strat].title} exit rule fired")
            if strat not in sigs and len(votes) >= math.ceil(len(enabled) / 2):
                reasons.append(f"majority of strategies signal exit ({', '.join(votes)})")
            if against >= 0.6:
                reasons.append(f"analyst consensus strongly against the position ({against:+.2f})")
            if reasons:
                return {"action": "close", "symbol": sym, "direction": -d, "confidence": 0.8, "composite": -d * 1.0,
                        "strategy": strat, "reasons": reasons, "entry_ref": price, "atr": atr, "atr_pct": atr_pct,
                        "biases": biases, "bar_ts": bar_ts}
            return hold("position open; no exit condition", biases=biases, bar_ts=bar_ts)

        # ---------------------------------------------------------- entries
        fired = [(n, int(sigs[n].entry[-1]), float(sigs[n].strength[-1])) for n in enabled if sigs[n].entry[-1] != 0]
        if not fired:
            return hold("no fresh strategy signal on the last closed bar", biases=biases, bar_ts=bar_ts,
                        composite=round(analyst_part, 4))
        gated, blocked = [], []
        for n, d, s in fired:
            w, why = self.weight_for(sym, n)
            (gated if w > 0 else blocked).append((n, d, s, w, why))
        evidence = {n: why for n, _, _, _, why in gated + blocked}
        if not gated:
            return hold("evidence gate: " + "; ".join(f"{S.SPECS[n].title} {'long' if d > 0 else 'short'} signal blocked — {why}"
                                                      for n, d, _, _, why in blocked),
                        biases=biases, bar_ts=bar_ts, evidence=evidence, triggered=[b[0] for b in blocked])
        vote = sum(w * d * max(0.3, s) for n, d, s, w, _ in gated) / sum(w for *_, w, _ in gated)
        direction = int(np.sign(vote))
        if direction == 0:
            return hold("conflicting fresh signals cancel out", biases=biases, bar_ts=bar_ts, evidence=evidence)
        composite = STRATEGY_WEIGHT * vote + analyst_part
        avail = [(n, analyst(n)[0]) for n in ANALYST_WEIGHTS if analyst(n)[1] > 0.05]
        agree = sum(1 for _, v in avail if np.sign(v) == direction) / len(avail) if avail else 0.5
        confidence = float(np.clip(abs(composite) / (STRATEGY_WEIGHT + sum(ANALYST_WEIGHTS.values())) * 1.6
                                   * (0.6 + 0.4 * agree), 0, 1))
        reasons = [f"{S.SPECS[n].title}: fresh {'long' if d > 0 else 'short'} signal (strength {s:.2f}, weight {w}, {why})"
                   for n, d, s, w, why in gated]
        for n in ANALYST_WEIGHTS:
            r = reports.get(n) or {}
            if r:
                reasons.append(f"{n}: {r.get('summary', '')}"[:240])
        vetoes = []
        news_s, news_c = analyst("news")
        if direction > 0 and news_s < -0.5 and news_c >= 0.3:
            vetoes.append(f"news strongly negative ({news_s:+.2f})")
        if direction < 0 and news_s > 0.5 and news_c >= 0.3:
            vetoes.append(f"news strongly positive ({news_s:+.2f})")
        fq = (reports.get("fundamental") or {}).get("quality")
        if direction > 0 and fq is not None and (reports.get("fundamental") or {}).get("coverage") and fq < 0.2:
            vetoes.append(f"fundamental quality {fq:.2f} too low for a long")
        lead = max(gated, key=lambda t: t[3] * max(0.3, t[2]) * (1 if t[1] == direction else 0))
        if lead[1] != direction:
            return hold("lead strategy disagrees with the vote", biases=biases, bar_ts=bar_ts, evidence=evidence)
        stop_d, tp_d = float(sigs[lead[0]].stop_dist[-1]), float(sigs[lead[0]].tp_dist[-1])
        base = {"symbol": sym, "direction": direction, "composite": round(composite, 4), "confidence": round(confidence, 3),
                "strategy": lead[0], "triggered": [g[0] for g in gated], "blocked": [b[0] for b in blocked],
                "biases": biases, "evidence": evidence, "atr": atr, "atr_pct": atr_pct, "entry_ref": price,
                "bar_ts": bar_ts, "reasons": reasons, "vetoes": vetoes, "timeframe": tf}
        if vetoes:
            return {**base, "action": "hold", "reasons": ["veto: " + "; ".join(vetoes)] + reasons}
        if abs(composite) < ts.min_score or np.sign(composite) != direction:
            return {**base, "action": "hold",
                    "reasons": [f"composite score {composite:+.2f} below the {ts.min_score} threshold"] + reasons}
        if not (np.isfinite(stop_d) and stop_d > 0):
            return {**base, "action": "hold", "reasons": ["no valid stop distance (ATR unavailable)"] + reasons}
        inst = self.app.registry.get(sym)
        stop = inst.round_price(price - direction * stop_d)
        tp = inst.round_price(price + direction * tp_d) if np.isfinite(tp_d) and tp_d > 0 else None
        return {**base, "action": "buy" if direction > 0 else "sell", "stop_loss": stop, "take_profit": tp}

    async def on_weights(self, payload: dict, msg) -> dict:
        return {"weights": self.memory.get("weights") or {}, "evaluation": self.memory.get("evaluation") or {}}
