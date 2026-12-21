"""Decision models: the `decide` tool of the built-in system server and acf.decisions (docs/specs/decision-models)."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from acf import config, decisions, models, workspace
from acf.db import UsageEvent, User, session_scope
from acf.llm import LLMConfig, LLMError, make_model
from tests.conftest import send, spend

QUESTIONS = {
    "urgent": {"type": "noul", "instructions": "Does this need a reply today?"},
    "team": {
        "type": "choice",
        "instructions": "Which team handles it?",
        "criteria": {"billing": "Charges and refunds", "support": "Bugs", "general": "Anything else"},
    },
    "severity": {"type": "score", "instructions": "How bad is it?", "criteria": ["Low", "Medium", "High"]},
}
STATE = {"message": "I was charged twice on invoice 8492.", "plan": "pro"}


def _decide(**arguments) -> str:
    return "tool: mcp_call " + json.dumps({"server": "system", "tool": "decide", "arguments": arguments})


async def _chat(client) -> int:
    return (await client.post("/api/chats", json={})).json()["id"]


async def _requests(fake_llm_url: str, clear: bool = False) -> list[dict]:
    async with httpx.AsyncClient() as h:
        if clear:
            await h.delete(f"{fake_llm_url}/_requests")
            return []
        return [r for r in (await h.get(f"{fake_llm_url}/_requests")).json() if "path" in r]


def _user(user_id: int) -> User:
    with session_scope() as db:
        u = db.get(User, user_id)
        db.expunge(u)
        return u


def _rows(user_id: int) -> list[UsageEvent]:
    with session_scope() as db:
        rows = db.query(UsageEvent).filter_by(user_id=user_id, source="decision").all()
        db.expunge_all()
        return rows


async def _kado(client, fake_llm_url: str, key: str = "kado_live_decide_123") -> None:
    r = await client.put("/api/settings/providers/kado", json={"api_key": key, "base_url": f"{fake_llm_url}/v1"})
    assert r.status_code == 200, r.text


@pytest.fixture
def server_kado(monkeypatch, fake_llm_url):
    """The server's own provider is Kado, at the fake address, with the server's key."""
    monkeypatch.setenv("ACF_LLM_PROVIDER", "kado")
    monkeypatch.setenv("ACF_LLM_BASE_URL", f"{fake_llm_url}/v1")
    monkeypatch.setenv("ACF_LLM_API_KEY", "kado_live_server_key")
    config.reload_settings()
    yield
    monkeypatch.undo()
    config.reload_settings()


async def test_decide_is_not_listed_without_a_decision_model(client, user):
    system = (await send(client, await _chat(client), "show system")).final
    line = next(x for x in system.splitlines() if x.startswith("system: "))
    assert "decide" not in line and "decision model" not in system
    s = (await client.get("/api/settings")).json()
    kado = next(m for m in s["models"] if m["key"] == "kado:kado-decisions")
    assert kado["kind"] == "decision" and not kado["has_key"]


async def test_decide_reuses_the_kado_key_address_and_safety_identifier(client, user, fake_llm_url):
    await _kado(client, fake_llm_url)
    chat_id = await _chat(client)
    system = (await send(client, chat_id, "show system")).final
    assert "decide" in next(x for x in system.splitlines() if x.startswith("system: "))
    assert "ask a decision model with the system app's decide tool" in system
    definition = json.loads(workspace.read_file(user["id"], ".acf/mcp/system/decide.json"))
    assert set(definition["input_schema"]["required"]) == {"state", "questions"}
    assert "kado:kado-decisions" in definition["description"]

    await _requests(fake_llm_url, clear=True)
    turn = await send(client, chat_id, _decide(state=STATE, questions=QUESTIONS))
    assert turn.of("tool_call")[0]["title"] == "Used system · decide"
    result = json.loads(turn.results[0]["text"])
    assert result["model"] == "kado:kado-decisions"
    answers = result["answers"]
    assert answers["urgent"] == {"type": "noul", "noul": 0.85}
    assert answers["team"]["choice"] == "billing" and answers["team"]["confidence"] == 0.9
    assert set(answers["team"]["probabilities"]) == {"billing", "support", "general"}
    assert answers["severity"]["legend"] == {"0": "Low", "1": "Medium", "2": "High"}

    [req] = await _requests(fake_llm_url)
    assert req["path"] == "/v1/decisions"
    assert req["headers"]["authorization"] == "Bearer kado_live_decide_123"
    sid = LLMConfig.for_user(_user(user["id"]), "kado:kado").safety_identifier
    assert sid and req["body"]["safety_identifier"] == sid
    assert req["body"]["model"] == "kado-decisions" and req["body"]["state"] == STATE

    [row] = _rows(user["id"])
    assert (row.provider, row.model, row.billed, row.estimated) == ("kado", "kado-decisions", False, False)
    assert row.input_tokens > 0 and row.output_tokens == 3 and row.chat_id is None


@pytest.mark.parametrize(
    ("call", "says"),
    [
        (  # an object in the state left open: everything after it lands one level down
            {"arguments": {"state": {**STATE, "questions": QUESTIONS}, "server": "system", "tool": "decide"}},
            ["`server` is inside `arguments`", "`tool` is inside `arguments`", "next to `arguments`"],
        ),
        (  # `arguments` itself left open
            {"arguments": {"state": STATE, "questions": QUESTIONS, "server": "system", "tool": "decide"}},
            ["`server` is inside `arguments`", "`tool` is inside `arguments`", "next to `arguments`"],
        ),
        (  # the app and tool are right, a required argument is not
            {"server": "system", "tool": "decide", "arguments": {"state": {"case": {**STATE, "questions": QUESTIONS}}}},
            ["`questions` is inside `arguments.state.case`", "directly in `arguments`"],
        ),
    ],
)
async def test_a_misplaced_field_is_named_with_where_it_belongs(client, user, fake_llm_url, call, says):
    await _kado(client, fake_llm_url)
    turn = await send(client, await _chat(client), f"tool: mcp_call {json.dumps(call)}")
    assert turn.results[0]["status"] == "failed"
    assert all(part in turn.results[0]["text"] for part in says), turn.results[0]["text"]


async def test_a_call_without_an_app_still_lists_the_connected_ones(client, user):
    turn = await send(client, await _chat(client), 'tool: mcp_call {"arguments": {"state": "x"}}')
    assert turn.of("tool_call")[0]["title"] == "Used a connected app"
    assert turn.results[0]["text"].startswith("No connected app named ''. Connected: system")


async def test_the_servers_kado_key_answers_for_everyone(server_kado, client, user, fake_llm_url):
    await _requests(fake_llm_url, clear=True)
    turn = await send(
        client, await _chat(client), _decide(state="Is the sky blue?", questions={"q": QUESTIONS["urgent"]})
    )
    assert json.loads(turn.results[0]["text"])["answers"]["q"]["noul"] == 0.85
    req = next(r for r in await _requests(fake_llm_url) if r["path"] == "/v1/decisions")
    assert req["headers"]["authorization"] == "Bearer kado_live_server_key"
    [row] = _rows(user["id"])
    assert row.billed and row.cost_micros == 0 and not row.unpriced  # Kado Decisions is free

    # The server's key never goes to another provider: OpenRouter without the user's own key has none.
    u = _user(user["id"])
    u.llm_connections = json.dumps({"openrouter": {"api_key": "", "base_url": f"{fake_llm_url}/api/v1"}})
    with pytest.raises(decisions.DecisionError, match="needs an API key"):
        await decisions.decide(LLMConfig.for_user(u, "openrouter:typesafe/jev-latest"), "x", {"q": QUESTIONS["urgent"]})
    assert not [r for r in await _requests(fake_llm_url) if r["path"] == "/api/v1/decisions"]


@pytest.mark.parametrize(
    ("provider", "base", "path"),
    [
        ("kado", "/v1", "/v1/decisions"),
        ("openrouter", "/api/v1", "/api/v1/decisions"),
        ("typesafe", "", "/v1/systemone"),
        ("azure", "", "/providers/microsoft/v1/systemone"),
    ],
)
async def test_each_provider_is_called_at_its_own_path_with_its_own_auth(
    client, user, fake_llm_url, provider, base, path
):
    cfg = LLMConfig(
        provider=provider,
        model="m-1",
        api_key="secret-key-1",
        base_url=fake_llm_url + base,
        user_id=user["id"],
        billed=False,
        safety_identifier="sid_abcdef",
    )
    await _requests(fake_llm_url, clear=True)
    asset = {"type": "image", "format": "png", "data_base64": "aGk="}
    out = await decisions.decide(cfg, "image:a.png", {"q": QUESTIONS["urgent"]}, {"a.png": asset})
    assert out["answers"]["q"]["noul"] == 0.85
    [req] = await _requests(fake_llm_url)
    assert req["path"] == path and req["body"]["assets"] == {"a.png": asset}
    headers, body = req["headers"], req["body"]
    if provider == "azure":
        assert headers["api-key"] == "secret-key-1" and "authorization" not in headers
    else:
        assert headers["authorization"] == "Bearer secret-key-1" and "api-key" not in headers
    assert (body.get("safety_identifier"), body.get("user")) == {
        "kado": ("sid_abcdef", None),
        "openrouter": (None, "sid_abcdef"),
    }.get(provider, (None, None))
    assert (headers.get("typesafe-danger-zone-images") == "true") == (provider == "typesafe")


async def test_azure_needs_its_resource_address(user):
    cfg = LLMConfig(provider="azure", model="decision", api_key="k-123456", base_url="", user_id=user["id"])
    with pytest.raises(decisions.DecisionError, match="server address"):
        await decisions.decide(cfg, "x", {"q": QUESTIONS["urgent"]})


async def test_the_model_argument_picks_another_decision_model(client, user, fake_llm_url):
    await _kado(client, fake_llm_url)
    r = await client.put(
        "/api/settings/providers/openrouter", json={"api_key": "sk-or-1", "base_url": f"{fake_llm_url}/api/v1"}
    )
    assert r.status_code == 200, r.text
    r = await client.post("/api/settings/models", json={"provider": "openrouter", "id": "typesafe/jev-latest"})
    entry = next(m for m in r.json()["models"] if m["key"] == "openrouter:typesafe/jev-latest")
    assert entry["kind"] == "decision" and entry["enabled"] and entry["has_key"]

    chat_id = await _chat(client)
    await _requests(fake_llm_url, clear=True)
    turn = await send(
        client,
        chat_id,
        _decide(state="x", questions={"q": QUESTIONS["urgent"]}, model="openrouter:typesafe/jev-latest"),
    )
    assert json.loads(turn.results[0]["text"])["model"] == "openrouter:typesafe/jev-latest"
    [req] = await _requests(fake_llm_url)
    assert req["path"] == "/api/v1/decisions" and req["body"]["model"] == "typesafe/jev-latest"

    unknown = await send(client, chat_id, _decide(state="x", questions={"q": QUESTIONS["urgent"]}, model="kado:kado"))
    assert unknown.results[0]["status"] == "failed"
    assert "kado:kado-decisions, openrouter:typesafe/jev-latest" in unknown.results[0]["text"]

    await client.patch("/api/settings/models", json={"key": "openrouter:typesafe/jev-latest", "enabled": False})
    off = await send(
        client,
        chat_id,
        _decide(state="x", questions={"q": QUESTIONS["urgent"]}, model="openrouter:typesafe/jev-latest"),
    )
    assert off.results[0]["status"] == "failed" and "not one of your decision models" in off.results[0]["text"]


async def test_the_default_decision_model_comes_from_settings(monkeypatch, client, user, fake_llm_url):
    await _kado(client, fake_llm_url)
    await client.put("/api/settings/providers/typesafe", json={"api_key": "ts-1", "base_url": fake_llm_url})
    await client.post("/api/settings/models", json={"provider": "typesafe", "id": "jev-latest"})
    u = _user(user["id"])
    assert decisions.pick(u) == "kado:kado-decisions"  # the first one that is on
    monkeypatch.setenv("ACF_DECISION_MODEL", "typesafe:jev-latest")
    config.reload_settings()
    try:
        assert decisions.pick(u) == "typesafe:jev-latest"
    finally:
        monkeypatch.delenv("ACF_DECISION_MODEL")
        config.reload_settings()


async def test_decision_models_are_never_chat_models(client, user, fake_llm_url):
    await _kado(client, fake_llm_url)
    r = await client.put("/api/settings", json={"model": "kado:kado-decisions"})
    assert r.status_code == 400 and "decision model" in r.text
    u = _user(user["id"])
    picker = models.config_options(u)[0]["options"]
    assert "kado:kado-decisions" not in {o["value"] for o in picker}
    with pytest.raises(LLMError, match="decision model"):
        make_model(LLMConfig.for_user(u, "kado:kado-decisions"))
    with pytest.raises(LLMError):
        LLMConfig.for_user(u, "kado:kado").with_model("kado-decisions", u)
    task = await client.post(
        "/api/tasks", json={"name": "t", "prompt": "p", "schedule": "0 * * * *", "model": "kado:kado-decisions"}
    )
    assert task.status_code == 400


@pytest.mark.parametrize(
    ("state", "model", "says"),
    [
        ("fail:401", "", "key was refused"),
        ("fail:403", "", "key was refused"),
        ("fail:429", "", "rate limited"),
        ("fail:500", "", "answered with an error (500)"),
        ("fail:garbage", "", "didn't answer the questions"),
        ("fine", "missing-model", "doesn't know the model"),
    ],
)
async def test_errors_are_one_plain_sentence_without_the_providers_body(user, fake_llm_url, state, model, says):
    cfg = LLMConfig(
        provider="kado",
        model=model or "kado-decisions",
        api_key="k-123456",
        base_url=f"{fake_llm_url}/v1",
        user_id=user["id"],
    )
    with pytest.raises(decisions.DecisionError) as e:
        await decisions.decide(cfg, state, {"q": QUESTIONS["urgent"]})
    assert says in str(e.value) and "PROVIDER-SECRET" not in str(e.value)
    assert _rows(user["id"]) == []  # a refused call costs nothing


async def test_unreachable_provider_and_bad_questions(user):
    cfg = LLMConfig(provider="kado", model="kado-decisions", api_key="k-123456", base_url="http://127.0.0.1:9/v1")
    with pytest.raises(decisions.DecisionError, match="Could not reach Kado"):
        await decisions.decide(cfg, "x", {"q": QUESTIONS["urgent"]})
    for bad, says in [
        ({}, "at least one question"),
        ({"q": {"type": "choice", "instructions": "Pick", "criteria": {"one": "only"}}}, "at least two options"),
        ({"q": {"type": "score", "instructions": "Rate", "criteria": "high"}}, "ordered list"),
        ({"q": {"type": "noul"}}, "instructions"),
    ]:
        with pytest.raises(decisions.DecisionError, match=says):
            await decisions.decide(cfg, "x", bad)


async def test_a_private_own_address_is_refused(user):
    cfg = LLMConfig(
        provider="kado", model="kado-decisions", api_key="k-123456", base_url="http://10.20.30.40/v1", own_address=True
    )
    with pytest.raises(decisions.DecisionError, match="private network"):
        await decisions.decide(cfg, "x", {"q": QUESTIONS["urgent"]})


async def test_images_from_the_workspace_are_sent_as_assets(client, user, fake_llm_url):
    await _kado(client, fake_llm_url)
    png = b"\x89PNG\r\n\x1a\nfake"
    workspace.resolve(user["id"], "photos").mkdir(parents=True, exist_ok=True)
    workspace.resolve(user["id"], "photos/box.png").write_bytes(png)
    chat_id = await _chat(client)
    await _requests(fake_llm_url, clear=True)
    turn = await send(
        client,
        chat_id,
        _decide(state="Delivery photo: image:box.png", questions={"q": QUESTIONS["urgent"]}, images=["photos/box.png"]),
    )
    assert turn.results[0]["status"] == "completed", turn.results
    [req] = await _requests(fake_llm_url)
    assert req["body"]["assets"] == {
        "box.png": {"type": "image", "format": "png", "data_base64": base64.b64encode(png).decode()}
    }
    for images, says in [(["photos/none.png"], "No file"), (["notes.txt"], "png or jpeg"), (["../x.png"], "")]:
        bad = await send(client, chat_id, _decide(state="x", questions={"q": QUESTIONS["urgent"]}, images=images))
        assert bad.results[0]["status"] == "failed" and says in bad.results[0]["text"]


async def test_a_billed_decision_stops_when_the_budget_is_used(server_kado, client, user, org):
    org(default=1_000_000)
    spend(user["id"], 1_000_000)
    cfg = LLMConfig.for_user(_user(user["id"]), "kado:kado-decisions")
    assert cfg.billed
    with pytest.raises(decisions.DecisionError, match="budget"):
        await decisions.decide(cfg, "x", {"q": QUESTIONS["urgent"]})


def test_decision_models_from_the_models_file(monkeypatch, tmp_path):
    path = tmp_path / "models.json"
    path.write_text(
        json.dumps(
            [
                {"provider": "anthropic", "id": "claude-opus-5-5"},
                {"provider": "azure", "id": "my-decision", "name": "Contoso decisions"},
                {"provider": "kado", "id": "kado-decisions-2", "kind": "decision"},
            ]
        )
    )
    monkeypatch.setenv("ACF_MODELS_FILE", str(path))
    monkeypatch.setenv("ACF_LLM_PROVIDERS", "anthropic,kado,azure")
    config.reload_settings()
    try:
        kinds = {m.key: m.kind for m in models.catalogue()}
        assert kinds == {
            "anthropic:claude-opus-5-5": "chat",
            "azure:my-decision": "decision",
            "kado:kado-decisions-2": "decision",
        }
        path.write_text(json.dumps([{"provider": "kado", "id": "x", "kind": "poem"}]))
        with pytest.raises(ValueError, match="kind"):
            models.catalogue()
    finally:
        monkeypatch.undo()
        config.reload_settings()
