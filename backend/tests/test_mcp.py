import json
import re
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from acf import workspace
from acf.mcp_client import ConfigError, parse_config
from tests.conftest import FAKES, send


def test_parse_config_validation():
    ok = parse_config('{"mcpServers": {"a": {"command": "npx", "args": ["x"]}, "b": {"url": "https://x/mcp"}}}')
    assert ok["a"].transport == "stdio" and ok["b"].transport == "http"
    for bad, msg in [
        ("{", "Invalid JSON"),
        ('{"mcpServers": {"a": {}}}', "needs either"),
        ('{"mcpServers": {"bad name": {"command": "x"}}}', "may only use"),
        ('{"mcpServers": {"a": {"url": "ftp://x"}}}', "must start with"),
    ]:
        try:
            parse_config(bad)
        except ConfigError as e:
            assert msg in str(e)
        else:
            raise AssertionError(bad)


async def test_save_config_rejects_invalid(client, user):
    r = await client.put("/api/mcp/config", json={"config": '{"mcpServers": {"a": 1}}'})
    assert r.status_code == 400


async def setup_echo(client, user_id):
    shutil.copy(FAKES / "echo_mcp.py", workspace.workspace_dir(user_id) / "echo_mcp.py")
    cfg = {"mcpServers": {"echo": {"command": "python3", "args": ["echo_mcp.py"]}}}
    assert (await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})).status_code == 200


async def test_stdio_server_tools(client, user):
    await setup_echo(client, user["id"])
    servers = (await client.get("/api/mcp/servers")).json()["servers"]
    assert servers[0]["state"] == "connected", servers
    assert {t["name"] for t in servers[0]["tools"]} == {"echo", "add", "whereami"}

    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    call = {"server": "echo", "tool": "add", "arguments": {"a": 2, "b": 40}}
    turn = await send(client, chat_id, f"tool: mcp_call {json.dumps(call)}")
    acp_call = turn.of("tool_call")[0]
    assert acp_call["title"] == "Used echo · add" and acp_call["kind"] == "other"
    assert turn.final == "Result: 42"


def _reply(turn) -> str:
    return turn.final


async def test_app_tools_are_names_in_the_prompt_and_files_in_the_workspace(client, user):
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    # The built-in system server is always connected, so mcp_call is there before the user adds any app.
    assert _reply(await send(client, chat_id, "list tools")) == "Tools: read, write, edit, bash, agent, mcp_call"
    before = _reply(await send(client, chat_id, "show system")).splitlines()
    assert not any(line.startswith("echo:") for line in before)

    await setup_echo(client, user["id"])
    stale = workspace.workspace_dir(user["id"]) / ".acf/mcp/echo/removed_tool.json"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("{}")
    assert _reply(await send(client, chat_id, "list tools")) == "Tools: read, write, edit, bash, agent, mcp_call"
    system = _reply(await send(client, chat_id, "show system"))
    assert "echo: add, echo, whereami" in system.splitlines()
    assert "mcp_call" in system and ".acf/mcp/" in system

    definition = json.loads(workspace.read_file(user["id"], ".acf/mcp/echo/add.json"))
    assert definition == {
        "description": "Add two numbers",
        "input_schema": {
            "type": "object",
            "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
            "required": ["a", "b"],
        },
    }
    assert not stale.exists()

    result = (await send(client, chat_id, "read: .acf/mcp/echo/echo.json")).results[0]
    assert result["status"] == "completed" and "Echo the given text back" in result["text"]


async def test_unknown_app_tool_lists_the_valid_ones(client, user):
    await setup_echo(client, user["id"])
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    turn = await send(client, chat_id, 'tool: mcp_call {"server": "echo", "tool": "teleport", "arguments": {}}')
    result = turn.results[0]
    assert result["status"] == "failed"
    assert all(name in result["text"] for name in ("add", "echo", "whereami"))


async def test_read_only_app_tools_run_together(client, user):
    await setup_echo(client, user["id"])
    chat_id = (await client.post("/api/chats", json={})).json()["id"]

    def order(turn) -> list[str]:
        return ["start" if u["status"] == "in_progress" else "result" for u in turn.of("tool_call_update")]

    echo = 'tool: mcp_call {"server": "echo", "tool": "echo", "arguments": {"text": "%s"}}'
    add = 'tool: mcp_call {"server": "echo", "tool": "add", "arguments": {"a": 1, "b": 2}}'
    turn = await send(client, chat_id, f"{echo % 'one'}\n{echo % 'two'}")
    assert order(turn) == ["start", "start", "result", "result"]
    turn = await send(client, chat_id, f"{echo % 'one'}\n{add}")
    assert order(turn) == ["start", "result", "start", "result"]


async def test_broken_server_reported(client, user):
    cfg = {"mcpServers": {"nope": {"command": "definitely-not-a-binary-xyz"}}}
    await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})
    servers = (await client.get("/api/mcp/servers")).json()["servers"]
    assert servers[0]["state"] == "error" and servers[0]["error"]
    # the agent still works and tells the user
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    turn = await send(client, chat_id, "hello")
    assert any(n.startswith("nope:") for n in turn.notices)
    assert turn.stop_reason == "end_turn"


async def test_oauth_flow(client, user, oauth_mcp_url):
    cfg = {"mcpServers": {"notes": {"url": f"{oauth_mcp_url}/mcp"}}}
    await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})
    servers = (await client.get("/api/mcp/servers")).json()["servers"]
    assert servers[0]["state"] == "needs_auth", servers

    redirect = "http://app.local/oauth/callback"
    r = await client.post("/api/mcp/servers/notes/oauth/start", json={"redirect_uri": redirect})
    assert r.status_code == 200, r.text
    auth_url = r.json()["authorize_url"]
    q = parse_qs(urlparse(auth_url).query)
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == [redirect]
    assert q["resource"] == [f"{oauth_mcp_url}/mcp"]

    # The user clicks "Allow" on the provider's page
    async with httpx.AsyncClient() as h:
        page = (await h.get(auth_url)).text
    allow = re.search(r'id="allow" href="([^"]+)"', page).group(1).replace("&amp;", "&")
    back = parse_qs(urlparse(allow).query)

    # The frontend callback page posts code + state to AI Chatbot Framework
    r = await client.post("/api/oauth/callback", json={"code": back["code"][0], "state": back["state"][0]})
    assert r.status_code == 200 and r.json()["server"] == "notes"
    replay = await client.post("/api/oauth/callback", json={"code": back["code"][0], "state": back["state"][0]})
    assert replay.status_code == 400

    servers = (await client.get("/api/mcp/servers")).json()["servers"]
    assert servers[0]["state"] == "connected" and servers[0]["signed_in"], servers
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    turn = await send(client, chat_id, 'tool: mcp_call {"server": "notes", "tool": "get_secret_note"}')
    assert "pineapple" in turn.final

    await client.delete("/api/mcp/servers/notes/oauth")
    servers = (await client.get("/api/mcp/servers")).json()["servers"]
    assert servers[0]["state"] == "needs_auth"


async def test_oauth_authorize_params(client, user, oauth_mcp_url):
    """Extra sign-in parameters reach the provider but can't replace the ones the flow depends on."""
    extra = {"access_type": "offline", "prompt": "consent", "state": "evil", "redirect_uri": "http://evil.example/cb"}
    cfg = {"mcpServers": {"notes": {"url": f"{oauth_mcp_url}/mcp", "oauth": {"authorize_params": extra}}}}
    await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})

    redirect = "http://app.local/oauth/callback"
    r = await client.post("/api/mcp/servers/notes/oauth/start", json={"redirect_uri": redirect})
    assert r.status_code == 200, r.text
    q = parse_qs(urlparse(r.json()["authorize_url"]).query)
    assert q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
    assert q["state"] != ["evil"] and q["redirect_uri"] == [redirect]


async def _signed_in_and_expired(client, user, oauth_mcp_url) -> str:
    """Sign in to the notes server, then let the access token expire. Returns the expired token."""
    import time

    from acf.db import OAuthToken, session_scope

    cfg = {"mcpServers": {"notes": {"url": f"{oauth_mcp_url}/mcp"}}}
    await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})
    r = await client.post(
        "/api/mcp/servers/notes/oauth/start", json={"redirect_uri": "http://app.local/oauth/callback"}
    )
    async with httpx.AsyncClient() as h:
        page = (await h.get(r.json()["authorize_url"])).text
    allow = re.search(r'id="allow" href="([^"]+)"', page).group(1).replace("&amp;", "&")
    back = parse_qs(urlparse(allow).query)
    await client.post("/api/oauth/callback", json={"code": back["code"][0], "state": back["state"][0]})

    with session_scope() as db:
        row = db.query(OAuthToken).filter_by(user_id=user["id"], server_name="notes").one()
        tokens = row.get("tokens_json")
        old = tokens["access_token"]
        tokens["expires_at"] = time.time() - 10
        row.put("tokens_json", tokens)
    return old


async def test_token_refresh(client, user, oauth_mcp_url):
    """An expired access token is refreshed transparently."""
    from acf import oauth

    old = await _signed_in_and_expired(client, user, oauth_mcp_url)
    new = await oauth.access_token(user["id"], "notes", f"{oauth_mcp_url}/mcp")
    assert new and new != old


async def test_two_refreshes_call_the_token_endpoint_once(client, user, oauth_mcp_url):
    """Two requests (or processes) find the token expired at once. The provider rotates refresh tokens, so a
    second refresh with the same one would fail and sign the user out."""
    import asyncio

    from acf import oauth
    from tests.fakes import oauth_mcp

    old = await _signed_in_and_expired(client, user, oauth_mcp_url)
    before = len(oauth_mcp.REFRESHES)
    a, b = await asyncio.gather(*(oauth.access_token(user["id"], "notes", f"{oauth_mcp_url}/mcp") for _ in "ab"))
    assert len(oauth_mcp.REFRESHES) - before == 1
    assert a and a == b and a != old


async def test_a_refresh_that_outwaits_its_turn_uses_the_token_the_other_refresh_saved(
    client, user, oauth_mcp_url, monkeypatch
):
    """Another process holds the refresh turn past the wait, but has saved a fresh token by then."""
    import asyncio
    import time

    from acf import bus, oauth
    from acf.db import OAuthToken, session_scope

    await _signed_in_and_expired(client, user, oauth_mcp_url)
    monkeypatch.setattr(oauth, "HOLD_TIMEOUT", 0.5, raising=False)
    turn = f"oauth:{user['id']}:notes"
    assert await bus.current().lock(turn)

    async def other_refresh_saves_and_lingers():
        await asyncio.sleep(0.2)
        with session_scope() as db:
            row = db.query(OAuthToken).filter_by(user_id=user["id"], server_name="notes").one()
            row.put("tokens_json", {**row.get("tokens_json"), "access_token": "fresh", "expires_at": time.time() + 600})

    try:
        got, _ = await asyncio.gather(
            oauth.access_token(user["id"], "notes", f"{oauth_mcp_url}/mcp"), other_refresh_saves_and_lingers()
        )
    finally:
        await bus.current().unlock(turn)
    assert got == "fresh"


async def test_a_refresh_that_outwaits_its_turn_is_a_passing_error_not_a_sign_out(
    client, user, oauth_mcp_url, monkeypatch
):
    from acf import bus, oauth

    await _signed_in_and_expired(client, user, oauth_mcp_url)
    monkeypatch.setattr(oauth, "HOLD_TIMEOUT", 0.3, raising=False)
    turn = f"oauth:{user['id']}:notes"
    assert await bus.current().lock(turn)
    try:
        (notes,) = (await client.get("/api/mcp/servers")).json()["servers"]
    finally:
        await bus.current().unlock(turn)
    assert notes["state"] == "error" and "try again" in notes["error"], notes
    (notes,) = (await client.get("/api/mcp/servers")).json()["servers"]
    assert notes["state"] == "connected", notes  # its turn comes: the refresh goes through


def test_the_refresh_turn_outlasts_one_refresh_request():
    """httpx's timeout applies to each phase of a request (connect, write, read, pool)."""
    from acf import oauth

    assert oauth.HOLD_TIMEOUT > 4 * oauth.TIMEOUT


async def test_unreachable_remote_server_has_friendly_error(client, user):
    cfg = {"mcpServers": {"gone": {"url": "http://127.0.0.1:1/mcp"}}}
    await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})
    servers = (await client.get("/api/mcp/servers")).json()["servers"]
    assert servers[0]["state"] == "error"
    assert servers[0]["error"] == "Could not reach 127.0.0.1:1. Check the address."


async def _config(client) -> dict:
    return json.loads((await client.get("/api/mcp/config")).json()["config"])


async def test_add_edit_rename_delete_server(client, user):
    keep = {"mcpServers": {"first": {"command": "npx"}, "gh": {"url": "https://x/mcp", "oauth": {"client_id": "c"}}}}
    await client.put("/api/mcp/config", json={"config": json.dumps(keep)})

    r = await client.put(
        "/api/mcp/servers/files",
        json={"transport": "stdio", "command": " npx ", "args": ["-y", "pkg"], "env": {"TOKEN": "t"}},
    )
    assert r.status_code == 200
    cfg = await _config(client)
    assert list(cfg["mcpServers"]) == ["first", "gh", "files"]
    assert cfg["mcpServers"]["files"] == {"command": "npx", "args": ["-y", "pkg"], "env": {"TOKEN": "t"}}

    # Editing a remote server keeps keys the form doesn't know (oauth), and can disable it.
    r = await client.put(
        "/api/mcp/servers/gh",
        json={"transport": "http", "url": "https://y/mcp", "headers": {"X-Api-Key": "k"}, "enabled": False},
    )
    assert r.status_code == 200
    assert (await _config(client))["mcpServers"]["gh"] == {
        "oauth": {"client_id": "c"},
        "url": "https://y/mcp",
        "headers": {"X-Api-Key": "k"},
        "enabled": False,
    }

    # Rename keeps position; clashes and unknown sources are rejected.
    assert (
        await client.put("/api/mcp/servers/gh", json={"transport": "stdio", "command": "x", "rename_from": "first"})
    ).status_code == 409
    assert (
        await client.put("/api/mcp/servers/new", json={"transport": "stdio", "command": "x", "rename_from": "nope"})
    ).status_code == 404
    r = await client.put(
        "/api/mcp/servers/local", json={"transport": "stdio", "command": "uvx", "rename_from": "first"}
    )
    assert r.status_code == 200
    assert list((await _config(client))["mcpServers"]) == ["local", "gh", "files"]

    # Invalid entries go through the same validation as the JSON editor.
    r = await client.put("/api/mcp/servers/bad", json={"transport": "http", "url": "ftp://x"})
    assert r.status_code == 400 and "must start with" in r.json()["detail"]
    assert (
        await client.put("/api/mcp/servers/bad%20name", json={"transport": "stdio", "command": "x"})
    ).status_code == 400
    assert (await client.put("/api/mcp/servers/empty", json={"transport": "stdio"})).status_code == 400

    assert (await client.delete("/api/mcp/servers/files")).status_code == 200
    assert (await client.delete("/api/mcp/servers/files")).status_code == 404
    assert list((await _config(client))["mcpServers"]) == ["local", "gh"]


async def test_delete_server_forgets_oauth_tokens(client, user):
    from acf import oauth
    from acf.db import OAuthToken, session_scope

    await client.put("/api/mcp/servers/notes", json={"transport": "http", "url": "https://x/mcp"})
    with session_scope() as db:
        db.add(OAuthToken(user_id=user["id"], server_name="notes", server_url="https://x/mcp"))
    assert (await client.delete("/api/mcp/servers/notes")).status_code == 200
    with session_scope() as db:
        assert oauth._row(db, user["id"], "notes") is None


async def test_presets_catalog_and_add(client, user):
    presets = (await client.get("/api/mcp/presets")).json()["presets"]
    by_id = {p["id"]: p for p in presets}
    assert {"linear", "notion"} <= set(by_id)
    assert by_id["linear"]["url"] == "https://mcp.linear.app/mcp" and not by_id["linear"]["added"]
    assert all(p["url"].startswith("https://") and p["name"] and p["description"] for p in presets)

    # keeps whatever the user already configured
    cfg = {"mcpServers": {"files": {"command": "npx", "args": ["x"]}}}
    await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})
    r = await client.post("/api/mcp/presets/notion")
    assert r.status_code == 200, r.text
    servers = parse_config(r.json()["config"])
    assert servers["notion"].url == "https://mcp.notion.com/mcp" and "files" in servers
    assert (await client.get("/api/mcp/config")).json()["config"] == r.json()["config"]
    by_id = {p["id"]: p for p in (await client.get("/api/mcp/presets")).json()["presets"]}
    assert by_id["notion"]["added"] and not by_id["linear"]["added"]

    # adding twice is a no-op; a different server under the same name is a conflict
    assert (await client.post("/api/mcp/presets/notion")).status_code == 200
    cfg = {"mcpServers": {"linear": {"url": "https://example.com/other"}}}
    await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})
    r = await client.post("/api/mcp/presets/linear")
    assert r.status_code == 409 and "already" in r.json()["detail"]
    assert (await client.post("/api/mcp/presets/nope")).status_code == 404


async def test_preset_from_file_signs_in(client, user, oauth_mcp_url, tmp_path, monkeypatch):
    from acf import config

    extra = tmp_path / "presets.json"
    notes = {"id": "notes", "name": "Notes", "description": "Test notes", "url": f"{oauth_mcp_url}/mcp"}
    extra.write_text(json.dumps([notes]))
    monkeypatch.setenv("ACF_MCP_PRESETS_FILE", str(extra))
    config.reload_settings()
    try:
        ids = [p["id"] for p in (await client.get("/api/mcp/presets")).json()["presets"]]
        assert "notes" in ids and "linear" in ids
        assert (await client.post("/api/mcp/presets/notes")).status_code == 200
        servers = (await client.get("/api/mcp/servers")).json()["servers"]
        assert servers[0]["name"] == "notes" and servers[0]["state"] == "needs_auth"
        r = await client.post("/api/mcp/servers/notes/oauth/start", json={"redirect_uri": "http://app.local/cb"})
        assert r.status_code == 200 and "code_challenge" in r.json()["authorize_url"]
    finally:
        monkeypatch.delenv("ACF_MCP_PRESETS_FILE")
        config.reload_settings()


async def test_parallel_preset_takes_an_optional_key(client, user):
    by_id = {p["id"]: p for p in (await client.get("/api/mcp/presets")).json()["presets"]}
    parallel = by_id["parallel"]
    assert parallel["url"] == "https://mcp.parallel.ai/mcp"
    assert parallel["token_header"] == "Authorization" and parallel["token_label"]
    assert "token_prefix" not in parallel  # how the key is sent stays on the server
    assert by_id["linear"]["token_header"] == ""

    # without a key: just the URL
    r = await client.post("/api/mcp/presets/parallel", json={})
    assert r.status_code == 200, r.text
    assert json.loads(r.json()["config"])["mcpServers"]["parallel"] == {"url": "https://mcp.parallel.ai/mcp"}

    # with a key: sent as a bearer token; adding again with a new key replaces it, an empty key keeps it
    r = await client.post("/api/mcp/presets/parallel", json={"token": "  k-1  "})
    assert parse_config(r.json()["config"])["parallel"].headers == {"Authorization": "Bearer k-1"}
    r = await client.post("/api/mcp/presets/parallel", json={"token": "k-2"})
    assert parse_config(r.json()["config"])["parallel"].headers == {"Authorization": "Bearer k-2"}
    r = await client.post("/api/mcp/presets/parallel", json={"token": ""})
    assert parse_config(r.json()["config"])["parallel"].headers == {"Authorization": "Bearer k-2"}
    by_id = {p["id"]: p for p in (await client.get("/api/mcp/presets")).json()["presets"]}
    assert by_id["parallel"]["added"]

    # apps that take no key refuse one; keys are bounded
    r = await client.post("/api/mcp/presets/linear", json={"token": "x"})
    assert r.status_code == 400 and "key" in r.json()["detail"]
    assert (await client.post("/api/mcp/presets/parallel", json={"token": "x" * 5000})).status_code == 422


async def test_floo_preset_takes_an_optional_key(client, user):
    by_id = {p["id"]: p for p in (await client.get("/api/mcp/presets")).json()["presets"]}
    floo = by_id["floo"]
    assert floo["name"] == "Floo"
    assert floo["url"] == "https://api.getfloo.com/mcp"
    assert floo["token_header"] == "Authorization" and floo["token_label"] == "Floo API key"
    assert "token_prefix" not in floo  # how the key is sent stays on the server

    # without a key: just the URL (OAuth sign-in happens on the Connections page)
    r = await client.post("/api/mcp/presets/floo", json={})
    assert r.status_code == 200, r.text
    assert json.loads(r.json()["config"])["mcpServers"]["floo"] == {"url": "https://api.getfloo.com/mcp"}

    # with a key: sent as a bearer token
    r = await client.post("/api/mcp/presets/floo", json={"token": "  k-1  "})
    assert parse_config(r.json()["config"])["floo"].headers == {"Authorization": "Bearer k-1"}
    by_id = {p["id"]: p for p in (await client.get("/api/mcp/presets")).json()["presets"]}
    assert by_id["floo"]["added"]


async def test_preset_with_key_from_file_connects_without_sign_in(client, user, oauth_mcp_url, tmp_path, monkeypatch):
    from acf import config
    from tests.fakes.oauth_mcp import API_KEY

    extra = tmp_path / "presets.json"
    notes = {
        "id": "notes-key",
        "name": "Notes",
        "description": "Test notes",
        "url": f"{oauth_mcp_url}/mcp",
        "token_header": "Authorization",
        "token_prefix": "Bearer ",
        "token_label": "Notes API key",
    }
    extra.write_text(json.dumps([notes]))
    monkeypatch.setenv("ACF_MCP_PRESETS_FILE", str(extra))
    config.reload_settings()
    try:
        by_id = {p["id"]: p for p in (await client.get("/api/mcp/presets")).json()["presets"]}
        assert by_id["notes-key"]["token_label"] == "Notes API key"
        assert (await client.post("/api/mcp/presets/notes-key", json={"token": API_KEY})).status_code == 200
        servers = (await client.get("/api/mcp/servers")).json()["servers"]
        assert servers[0]["name"] == "notes-key" and servers[0]["state"] == "connected", servers
    finally:
        monkeypatch.delenv("ACF_MCP_PRESETS_FILE")
        config.reload_settings()


def test_bad_preset_token_header_is_reported(tmp_path, monkeypatch):
    from acf import config, mcp_presets

    bad = tmp_path / "p.json"
    bad.write_text('[{"id": "x", "name": "X", "url": "https://x/mcp", "token_header": "Bad Header:"}]')
    monkeypatch.setenv("ACF_MCP_PRESETS_FILE", str(bad))
    config.reload_settings()
    try:
        try:
            mcp_presets.presets()
        except ValueError as e:
            assert "token_header" in str(e)
        else:
            raise AssertionError("expected ValueError")
    finally:
        monkeypatch.delenv("ACF_MCP_PRESETS_FILE")
        config.reload_settings()


async def test_presets_carry_their_icon(client, user):
    by_id = {p["id"]: p for p in (await client.get("/api/mcp/presets")).json()["presets"]}
    assert by_id["linear"]["icon"] == "linear" and by_id["canva"]["icon"] == ""


def test_builtin_preset_icons_are_bundled():
    from acf import mcp_presets

    bundled = Path(__file__).resolve().parents[2] / "frontend" / "public" / "connections"
    icons = [p.icon for p in mcp_presets.BUILTIN if p.icon]
    assert icons and all((bundled / f"{icon}.svg").is_file() for icon in icons)


def test_presets_file_icon(tmp_path, monkeypatch):
    from acf import config, mcp_presets

    extra = tmp_path / "p.json"
    monkeypatch.setenv("ACF_MCP_PRESETS_FILE", str(extra))
    try:
        extra.write_text('[{"id": "acme", "name": "Acme", "url": "https://acme.example/mcp", "icon": "acme-logo"}]')
        config.reload_settings()
        assert mcp_presets.get("acme").icon == "acme-logo"
        extra.write_text('[{"id": "acme", "name": "Acme", "url": "https://acme.example/mcp", "icon": "../x.svg"}]')
        with pytest.raises(ValueError, match="invalid icon"):
            mcp_presets.presets()
    finally:
        monkeypatch.delenv("ACF_MCP_PRESETS_FILE")
        config.reload_settings()


def test_bad_presets_file_is_reported(tmp_path, monkeypatch):
    from acf import config, mcp_presets

    bad = tmp_path / "p.json"
    bad.write_text('[{"id": "x y", "name": "X", "url": "ftp://x"}]')
    monkeypatch.setenv("ACF_MCP_PRESETS_FILE", str(bad))
    config.reload_settings()
    try:
        try:
            mcp_presets.presets()
        except ValueError as e:
            assert "x y" in str(e)
        else:
            raise AssertionError("expected ValueError")
    finally:
        monkeypatch.delenv("ACF_MCP_PRESETS_FILE")
        config.reload_settings()
