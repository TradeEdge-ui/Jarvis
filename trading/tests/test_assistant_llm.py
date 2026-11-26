"""Claude integration: the manual tool-use loop, refusal handling and request shape, using a scripted fake client
(no network, no key). Model-proposed actions must still require the owner's confirmation."""
import json
from types import SimpleNamespace

import httpx
import pytest

from jarvis.assistant.llm import FALLBACK_BETA, AnthropicLLM, LLMError
from tests.conftest import start_runtime


def block(type, **kw):
    return SimpleNamespace(type=type, **kw)


def resp(content, stop):
    return SimpleNamespace(content=content, stop_reason=stop, usage=SimpleNamespace(input_tokens=120, output_tokens=30))


class FakeMessages:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def fake_llm(script):
    msgs = FakeMessages(script)
    client = SimpleNamespace(beta=SimpleNamespace(messages=msgs))
    return AnthropicLLM("unused", "claude-opus-5-5", "low", client=client), msgs


async def test_tool_loop_executes_tools_and_returns_text():
    llm, msgs = fake_llm([
        resp([block("thinking", thinking=""), block("tool_use", id="tu_1", name="get_portfolio", input={})], "tool_use"),
        resp([block("text", text="Equity is $100,000 with no open positions.")], "end_turn"),
    ])
    seen = []

    async def tool(name, args):
        seen.append(name)
        return {"equity": 100000.0, "open_positions": 0}
    out = await llm.converse("system prompt", [], "how is my account?", [{"name": "get_portfolio", "input_schema": {"type": "object"}}], tool)
    assert out["text"].startswith("Equity is $100,000") and seen == ["get_portfolio"]
    first = msgs.calls[0]
    assert first["model"] == "claude-opus-5-5" and first["betas"] == [FALLBACK_BETA] and first["fallbacks"] == "default"
    assert first["output_config"] == {"effort": "low"} and "temperature" not in first and "thinking" not in first
    second = msgs.calls[1]["messages"]
    assert second[1]["role"] == "assistant" and second[2]["role"] == "user"
    result = second[2]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "tu_1" and not result["is_error"]
    assert json.loads(result["content"])["equity"] == 100000.0
    assert llm.status()["input_tokens"] == 240


async def test_tool_errors_are_returned_to_the_model_not_raised():
    llm, msgs = fake_llm([
        resp([block("tool_use", id="tu_9", name="get_decision", input={"decision_id": 999})], "tool_use"),
        resp([block("text", text="I couldn't find that decision.")], "end_turn"),
    ])

    async def tool(name, args):
        raise KeyError("no such decision")
    out = await llm.converse("s", [], "explain decision 999", [], tool)
    assert "couldn't find" in out["text"]
    assert msgs.calls[1]["messages"][-1]["content"][0]["is_error"] is True


async def test_refusal_and_connection_errors():
    llm, _ = fake_llm([resp([], "refusal")])
    out = await llm.converse("s", [], "x", [], None)
    assert out["stop_reason"] == "refusal" and "can't help" in out["text"]
    import anthropic
    llm2, _ = fake_llm([anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))])
    with pytest.raises(LLMError):
        await llm2.complete("s", "p")
    assert llm2.status()["errors"] == 1


async def test_llm_proposed_action_requires_owner_confirmation(app):
    await start_runtime(app)
    llm, _ = fake_llm([
        resp([block("tool_use", id="tu_2", name="propose_action", input={"action": "emergency_stop", "flatten": False})], "tool_use"),
        resp([block("text", text="I've prepared an emergency stop. Please confirm.")], "end_turn"),
    ])
    app.llm = llm
    from jarvis.security.auth import AuthContext
    ctx = AuthContext(user_id=1, username="owner", role="admin", session_id=1, csrf_token="x", totp_enabled=False)
    r = await app.assistant.handle(ctx, "the market looks dangerous, can you stop everything?")
    assert r["source"] == "llm" and r["confirm"]["action"] == "emergency_stop"
    assert not app.settings.emergency.engaged                      # nothing happened yet
    r2 = await app.assistant.confirm(ctx, r["confirm"]["id"], True)
    assert "Emergency stop engaged" in r2["text"] and app.settings.emergency.engaged


async def test_viewer_cannot_have_actions_proposed(app):
    await start_runtime(app)
    from jarvis.security.auth import AuthContext
    viewer = AuthContext(user_id=1, username="guest", role="viewer", session_id=1, csrf_token="x", totp_enabled=False)
    out = app.assistant._proposal_from_tool(viewer, {"action": "flatten_all"})
    assert "error" in out
    r = await app.assistant.handle(viewer, "emergency stop")
    assert "can't" in r["text"] and not r.get("confirm")
