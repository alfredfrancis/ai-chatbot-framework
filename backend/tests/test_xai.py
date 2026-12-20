"""xAI (Grok): offered in Settings, reached through xAI's OpenAI-compatible API, its own key, prices, effort."""

from __future__ import annotations

import httpx

from acf import config, logs, models, prices
from acf.db import User
from acf.llm import NO_KEY, XAI_BASE_URL, LLMConfig, make_model
from acf.prices import Tokens
from tests.conftest import send, use_model
from tests.fakes import fake_llm


async def test_xai_is_offered_in_settings_with_grok_models(client, user):
    s = (await client.get("/api/settings")).json()
    assert "xai" in s["allowed_providers"]
    provider = next(p for p in s["providers"] if p["id"] == "xai")
    assert provider["name"] == "xAI" and not provider["has_api_key"]
    grok = next(m for m in s["models"] if m["key"] == "xai:grok-4.7")
    assert grok["name"] == "Grok 4.7" and not grok["enabled"] and not grok["has_key"]
    assert any(m["key"] == "xai:grok-4.3" for m in s["models"])

    r = await client.put("/api/settings/providers/xai", json={"api_key": "xai-userkey12345"})
    assert r.status_code == 200
    grok = next(m for m in r.json()["models"] if m["key"] == "xai:grok-4.7")
    assert grok["enabled"] and grok["has_key"]


def test_xai_model_uses_openai_client_at_xai_address_with_effort():
    u = User(id=7, llm_provider="xai", llm_model="grok-4.7", llm_effort="high")
    u.llm_connections = '{"xai": {"api_key": "xai-userkey12345", "base_url": ""}}'
    cfg = LLMConfig.for_user(u)
    assert (cfg.provider, cfg.model, cfg.effort, cfg.api_key) == ("xai", "grok-4.7", "high", "xai-userkey12345")
    assert cfg.context_window == 500_000
    chat_model = make_model(cfg)
    assert type(chat_model).__name__ == "ChatOpenAI"
    assert chat_model.openai_api_base == XAI_BASE_URL
    assert chat_model.reasoning_effort == "high"
    assert chat_model.openai_api_key.get_secret_value() == "xai-userkey12345"
    # "fast" sub-agents get Grok's small model, on the same address and key.
    fast = cfg.with_model("fast")
    assert (fast.provider, fast.model, fast.api_key) == ("xai", "grok-4.3", "xai-userkey12345")
    assert fast.effort == "low"  # grok-4.3 has no "high": its own default


def test_grok_effort_levels():
    assert models.info("xai:grok-4.7").efforts == ["low", "medium", "high", "xhigh"]
    assert models.info("xai:grok-4.6").efforts == ["low", "medium", "high", "xhigh"]  # added by hand: its family
    assert models.resolve_effort("xai:grok-4.3", "xhigh") == "low"


def test_grok_prices_and_long_prompt_rate():
    grok = models.PRICES["xai:grok-4.7"]
    assert prices.cost_micros(grok, Tokens(input=100_000, output=100_000)) == 800_000  # $2 in + $6 out per 1M
    # A prompt that reaches 200K tokens bills every token at the higher rate ($4 in).
    assert prices.cost_micros(grok, Tokens(input=200_000)) == 800_000
    assert prices.cost_micros(grok, Tokens(input=199_999)) == 399_998


async def test_grok_chat_sends_plain_system_effort_and_bearer_key(client, user, fake_llm_url):
    await use_model(client, "xai:grok-4.7", base_url=f"{fake_llm_url}/v1", api_key="xai-secret-key-123")
    async with httpx.AsyncClient() as h:
        await h.delete(f"{fake_llm_url}/_requests")
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    turn = await send(client, chat_id, "run: echo grok-ok")
    assert "grok-ok" in turn.final

    first = fake_llm.REQUESTS[0]
    assert first["api"] == "openai"
    assert first["headers"]["authorization"] == "Bearer xai-secret-key-123"
    body = first["body"]
    assert body["model"] == "grok-4.7" and body["reasoning_effort"] == "medium"
    assert isinstance(body["messages"][0]["content"], str)  # no cache_control blocks for xAI
    assert body["stream_options"] == {"include_usage": True}


def test_xai_env_key_and_server_default(monkeypatch):
    monkeypatch.setenv("ACF_LLM_PROVIDER", "xai")
    monkeypatch.setenv("XAI_API_KEY", "xai-server-key-123")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-for-xai")
    monkeypatch.delenv("ACF_LLM_API_KEY", raising=False)
    s = config.Settings()
    assert s.llm_api_key == "xai-server-key-123"
    monkeypatch.setattr(config, "settings", s)
    assert models.server_default() == "xai:grok-4.7"

    # Without XAI_API_KEY, another provider's key is never used for xAI.
    monkeypatch.delenv("XAI_API_KEY")
    assert config.Settings().llm_api_key == ""

    # The server key never goes to a custom address.
    u = User(id=5, llm_provider="xai", llm_model="grok-4.7", llm_effort="")
    u.llm_connections = '{"xai": {"base_url": "https://other.example/v1"}}'
    assert LLMConfig.for_user(u).api_key == NO_KEY


def test_xai_keys_are_redacted_in_logs():
    assert "xai-abcdef123456" not in logs.redact("error using xai-abcdef123456")
