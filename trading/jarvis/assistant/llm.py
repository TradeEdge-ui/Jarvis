"""Optional language-model layer (Anthropic Claude via the official SDK).

The model never makes trading decisions: trades come from the deterministic agent pipeline and the risk engine.
The model narrates decisions, writes briefings, and powers free-form conversation in the voice assistant, where it
can *read* platform state through tools and *propose* actions that the owner must confirm.

Requests opt into server-side refusal fallback (beta ``server-side-fallback-2026-07-01`` with ``fallbacks="default"``).
"""
from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable

log = logging.getLogger("jarvis.llm")
FALLBACK_BETA = "server-side-fallback-2026-07-01"

NARRATE_SYSTEM = (
    "You are the narrator for JARVIS, a multi-agent paper-trading platform. You explain decisions that were already "
    "made by deterministic agents and a rule-based risk engine; you do not change or second-guess the numbers. "
    "Write 3-5 plain sentences for a trader reading on a phone: what was decided and why, the key risk numbers, and "
    "what would invalidate the idea. Use only facts present in the input. No markdown headings. Never give "
    "personalised financial advice; this is paper trading.")

BRIEFING_SYSTEM = (
    "You write a short spoken-style briefing (at most 120 words) for the owner of a paper-trading command centre, "
    "using only the facts provided. Lead with what matters most (risk, emergency state, P&L), then market context "
    "and upcoming events. No markdown.")


class LLMError(RuntimeError):
    pass


class AnthropicLLM:
    def __init__(self, api_key: str, model: str, effort: str = "low", timeout: float = 60.0, client=None):
        if client is None:
            from anthropic import AsyncAnthropic
            client = AsyncAnthropic(api_key=api_key, timeout=timeout, max_retries=2)
        self.client = client
        self.model = model
        self.effort = effort
        self.calls = 0
        self.errors = 0
        self.refusals = 0
        self.last_error: str | None = None
        self.last_latency_ms: float | None = None
        self.input_tokens = 0
        self.output_tokens = 0

    def status(self) -> dict:
        return {"available": True, "provider": "anthropic", "model": self.model, "effort": self.effort,
                "calls": self.calls, "errors": self.errors, "refusals": self.refusals, "last_error": self.last_error,
                "last_latency_ms": self.last_latency_ms, "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens}

    async def create(self, *, system: str, messages: list, tools: list | None = None, max_tokens: int = 4096):
        import anthropic

        kwargs = dict(model=self.model, max_tokens=max_tokens, system=system, messages=messages,
                      output_config={"effort": self.effort}, betas=[FALLBACK_BETA], fallbacks="default")
        if tools:
            kwargs["tools"] = tools
        t0 = time.perf_counter()
        self.calls += 1
        try:
            resp = await self.client.beta.messages.create(**kwargs)
        except anthropic.AuthenticationError as e:
            self._fail(e)
            raise LLMError("language model rejected the API key") from e
        except anthropic.RateLimitError as e:
            self._fail(e)
            raise LLMError("language model rate limit reached — try again shortly") from e
        except anthropic.BadRequestError as e:
            self._fail(e)
            raise LLMError(f"language model rejected the request: {e.message}") from e
        except anthropic.APIStatusError as e:
            self._fail(e)
            raise LLMError(f"language model error {e.status_code}") from e
        except anthropic.APIConnectionError as e:
            self._fail(e)
            raise LLMError("cannot reach the language model") from e
        self.last_latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        usage = getattr(resp, "usage", None)
        if usage is not None:
            self.input_tokens += getattr(usage, "input_tokens", 0) or 0
            self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        if resp.stop_reason == "refusal":
            self.refusals += 1
        self.last_error = None
        return resp

    def _fail(self, e: Exception) -> None:
        self.errors += 1
        self.last_error = f"{type(e).__name__}: {str(e)[:200]}"
        log.warning("LLM call failed: %s", self.last_error)

    @staticmethod
    def text_of(resp) -> str:
        return "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text").strip()

    async def complete(self, system: str, prompt: str, max_tokens: int = 2000) -> str:
        resp = await self.create(system=system, messages=[{"role": "user", "content": prompt}], max_tokens=max_tokens)
        if resp.stop_reason == "refusal":
            return ""
        return self.text_of(resp)

    async def narrate_decision(self, decision: dict) -> str:
        facts = {k: decision.get(k) for k in ("symbol", "action", "status", "strategy", "confidence", "score",
                                             "entry_price", "stop_loss", "take_profit", "quantity", "notional",
                                             "risk_amount", "rationale", "mode")}
        facts["risk_checks_failed"] = [c for c in (decision.get("risk") or {}).get("checks", []) if not c.get("passed")]
        return await self.complete(NARRATE_SYSTEM, "Decision record (JSON):\n" + json.dumps(facts, default=str), 800)

    async def briefing(self, facts: str) -> str:
        return await self.complete(BRIEFING_SYSTEM, facts, 600)

    async def converse(self, system: str, history: list[dict], user_text: str, tools: list[dict],
                       execute_tool: Callable[[str, dict], Awaitable[dict]], max_steps: int = 6) -> dict:
        """Manual tool-use loop. Returns {"text", "tool_calls": [...], "stop_reason"}."""
        messages = list(history) + [{"role": "user", "content": user_text}]
        calls: list[dict] = []
        for _ in range(max_steps):
            resp = await self.create(system=system, messages=messages, tools=tools, max_tokens=4096)
            if resp.stop_reason == "refusal":
                return {"text": "I can't help with that one.", "tool_calls": calls, "stop_reason": "refusal"}
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            if resp.stop_reason == "tool_use":
                messages.append({"role": "assistant", "content": resp.content})
                results = []
                for block in resp.content:
                    if getattr(block, "type", "") != "tool_use":
                        continue
                    args = block.input if isinstance(block.input, dict) else {}
                    try:
                        out = await execute_tool(block.name, args)
                        is_err = isinstance(out, dict) and "error" in out
                    except Exception as e:  # tool failures go back to the model, not to the user as a crash
                        out, is_err = {"error": f"{type(e).__name__}: {e}"}, True
                    calls.append({"tool": block.name, "input": args, "error": out.get("error") if is_err else None})
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": json.dumps(out, default=str)[:30000], "is_error": is_err})
                messages.append({"role": "user", "content": results})
                continue
            text = self.text_of(resp)
            if resp.stop_reason == "max_tokens":
                text += " …(answer truncated)"
            return {"text": text, "tool_calls": calls, "stop_reason": resp.stop_reason}
        return {"text": "I ran out of steps while looking that up — please ask a narrower question.",
                "tool_calls": calls, "stop_reason": "max_steps"}
