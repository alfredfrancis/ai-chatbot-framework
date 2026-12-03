"""Kado Managed Free provider: config, opaque per-user safety_identifier, default base URL, and chat flow."""

from __future__ import annotations

import httpx

from acf import config, logs, models
from acf.db import User
from acf.llm import KADO_BASE_URL, NO_KEY, LLMConfig, make_model
from tests.conftest import send, use_model
from tests.fakes import fake_llm


async def _new_chat(client) -> int:
    return (await client.post("/api/chats", json={})).json()["id"]


async def test_kado_is_offered_in_settings_and_disabled_without_key(client, user):
    s = (await client.get("/api/settings")).json()
    assert "kado" in s["allowed_providers"]
    provider = next(p for p in s["providers"] if p["id"] == "kado")
    assert provider["name"] == "Kado" and not provider["has_api_key"]
    kado_model = next(m for m in s["models"] if m["key"] == "kado:kado")
    assert kado_model["name"] == "Kado" and not kado_model["enabled"] and not kado_model["has_key"]

    r = await client.put("/api/settings/providers/kado", json={"api_key": "kado_live_abc12345"})
    assert r.status_code == 200
    kado_model = next(m for m in r.json()["models"] if m["key"] == "kado:kado")
    assert kado_model["enabled"] and kado_model["has_key"]


def test_kado_model_defaults_base_url_and_sets_opaque_safety_identifier():
    u1 = User(id=101, email="alice@example.com", name="Alice", llm_provider="kado", llm_model="kado")
    u1.llm_connections = '{"kado": {"api_key": "kado_live_user1", "base_url": ""}}'
    u2 = User(id=102, email="bob@example.com", name="Bob", llm_provider="kado", llm_model="kado")
    u2.llm_connections = '{"kado": {"api_key": "kado_live_user2", "base_url": ""}}'

    c1 = LLMConfig.for_user(u1)
    c2 = LLMConfig.for_user(u2)
    assert c1.provider == "kado" and c1.model == "kado"
    assert c1.safety_identifier and c1.safety_identifier == LLMConfig.for_user(u1).safety_identifier
    assert c1.safety_identifier != c2.safety_identifier
    for pii in ("alice", "example.com", "Alice", "101"):
        assert pii not in c1.safety_identifier

    chat_model = make_model(c1)
    assert chat_model.openai_api_base == KADO_BASE_URL
    assert chat_model.extra_body == {"safety_identifier": c1.safety_identifier}
    assert c1.with_model("fast").safety_identifier == c1.safety_identifier


async def test_kado_chat_and_subagent_send_safety_identifier_and_plain_system(client, user, fake_llm_url):
    await use_model(client, "kado:kado", base_url=f"{fake_llm_url}/v1", api_key="kado_live_secret_123")
    async with httpx.AsyncClient() as h:
        await h.delete(f"{fake_llm_url}/_requests")

    chat_id = await _new_chat(client)
    turn = await send(client, chat_id, "run: echo kado-ok")
    assert "kado-ok" in turn.final

    async with httpx.AsyncClient() as h:
        reqs = (await h.get(f"{fake_llm_url}/_requests")).json()
    assert len(reqs) == 2
    first = reqs[0]
    assert first["api"] == "openai"
    assert first["headers"]["authorization"] == "Bearer kado_live_secret_123"
    body = first["body"]
    assert body["model"] == "kado"
    expected_sid = LLMConfig.for_user(User(id=user["id"]), model="kado:kado").safety_identifier
    assert expected_sid and body["safety_identifier"] == expected_sid
    assert isinstance(body["messages"][0]["content"], str)  # plain string system message, no cache_control

    # Sub-agents inherit the Kado safety_identifier and plain system message too.
    fake_llm.REQUESTS.clear()
    sub = await send(client, chat_id, 'tool: agent {"description": "check", "prompt": "show model"}')
    assert "Model: kado" in sub.final
    assert any(r["body"].get("safety_identifier") == expected_sid for r in fake_llm.REQUESTS)


def test_kado_env_key_and_server_default(monkeypatch):
    monkeypatch.setenv("ACF_LLM_PROVIDER", "kado")
    monkeypatch.setenv("KADO_API_KEY", "kado_live_server_key")
    monkeypatch.delenv("ACF_LLM_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    s = config.Settings()
    assert s.llm_api_key == "kado_live_server_key"
    monkeypatch.setattr(config, "settings", s)
    assert models.server_default() == "kado:kado"

    # Server key never goes to a custom address.
    u = User(
        id=5,
        llm_provider="kado",
        llm_model="kado",
        llm_effort="",
        llm_connections='{"kado": {"base_url": "https://other.example/v1"}}',
    )
    assert LLMConfig.for_user(u).api_key == NO_KEY


def test_kado_keys_are_redacted_in_logs():
    assert "kado_live_abcdef123456" not in logs.redact("error using kado_live_abcdef123456")
