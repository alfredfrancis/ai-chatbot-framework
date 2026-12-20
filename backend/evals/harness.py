"""Runs eval cases through the production code path: the real app (create_app), a signed-up user, a chat over
ACP, the agent loop with its real system prompt and tools in a LocalSandbox, then the background review and the
chat title exactly as a user's chat triggers them. Only the model differs: the fake (offline) or the real one.

Outputs a case can check:
  reply         the agent's last message in the last turn
  replies       every agent message of every turn, joined
  error         the error of the last turn, if any
  title         the chat's title once auto-titling is done
  changed       workspace files created or changed during the case, one per line
  tools         every tool call of every turn (name and arguments as JSON), one per line
  file:<path>   that workspace file's text after the case (None if it doesn't exist)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn

LLM_VARS = ("ACF_LLM_PROVIDER", "ACF_LLM_MODEL", "ACF_LLM_API_KEY", "ACF_LLM_BASE_URL")
TURN_TIMEOUT = 600  # seconds for one turn
MAIL_MCP = str(Path(__file__).resolve().parents[1] / "tests" / "fakes" / "mail_mcp.py")


def _serve_fake_llm() -> str:
    from tests.fakes.fake_llm import app

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            return f"http://127.0.0.1:{port}"
        time.sleep(0.05)
    raise RuntimeError("fake model server did not start")


def setup(real: bool) -> Path:
    """Point AI Chatbot Framework at a fresh data dir, a local sandbox and the chosen model. Call before acf is
    used. Keeps only the ACF_LLM_* variables (real mode); the rest of a dev shell's ACF_* would change results."""
    kept = {n: os.environ[n] for n in LLM_VARS if real and os.environ.get(n)}
    if real and "ACF_LLM_API_KEY" not in kept:
        raise SystemExit("--real needs ACF_LLM_API_KEY (and ACF_LLM_PROVIDER / ACF_LLM_MODEL) in the environment")
    for name in [n for n in os.environ if n.startswith("ACF_")]:
        del os.environ[name]
    data = Path(tempfile.mkdtemp(prefix="acf-evals-"))
    os.environ.update(
        {
            "ACF_DATA_DIR": str(data),
            "ACF_SANDBOX": "local",
            "ACF_SCHEDULER": "false",
            "ACF_AUTO_TITLES": "false",
            "ACF_REVIEW_INTERVAL": "0",
            **kept,
        }
    )
    if not real:
        os.environ.update(
            {
                "ACF_LLM_PROVIDER": "anthropic",
                "ACF_LLM_BASE_URL": _serve_fake_llm(),
                "ACF_LLM_API_KEY": "test-key",
                "ACF_ALLOW_PRIVATE_HOSTS": "127.0.0.1",  # a case's Kado decision model at the fake server
            }
        )
    from acf import config, db

    config.reload_settings()
    db.init_db()
    logging.getLogger().setLevel(logging.ERROR)  # the app logs every request; a run reports its own progress
    return data


def apply_env(env: dict[str, str]) -> None:
    """A suite's settings (e.g. ACF_AUTO_TITLES=true), on top of setup()'s."""
    from acf import config

    os.environ.update({"ACF_AUTO_TITLES": "false", "ACF_REVIEW_INTERVAL": "0", **env})
    config.reload_settings()


def _snapshot(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file() and ".acf" not in p.relative_to(root).parts
    }


async def _prompt(acp, chat_id: int, text: str):
    from tests.acp_client import RpcError, Turn

    sid = str(chat_id)
    start = len(acp.notifications)
    stop_reason = error = None
    try:
        # A real model building something (an app: data, app.json, a screen) takes minutes, not the test default.
        res = await acp.request(
            "session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]}, timeout=TURN_TIMEOUT
        )
        stop_reason = res["stopReason"]
    except RpcError as e:
        error = e.message
    mine = [n for n in acp.notifications[start:] if n.get("params", {}).get("sessionId") == sid]
    updates = [n["params"]["update"] for n in mine if n["method"] == "session/update"]
    return Turn(updates, [], stop_reason, error)


class Outputs(dict):
    """Lazily reads `file:<path>` outputs from the user's workspace."""

    def __init__(self, base: dict[str, Any], user_id: int):
        super().__init__(base)
        self.user_id = user_id

    def get_output(self, name: str) -> str | None:
        if name.startswith("file:"):
            from acf import workspace

            try:
                path = workspace.resolve(self.user_id, name[5:])
            except ValueError:
                return None
            return path.read_text(errors="replace") if path.is_file() else None
        if name not in self:
            raise KeyError(f"unknown output {name!r}")
        return self[name]


_n = iter(range(10**6))


def _transcript(turns: list) -> str:
    """Each turn's tool calls with their results, then its reply: what a judge needs to tell a tool's answer from
    one the model made up."""
    out = []
    for turn in turns:
        titles = {u["toolCallId"]: u.get("title") for u in turn.of("tool_call")}
        for r in turn.results:
            out.append(f"Tool {titles.get(r['id'], '?')} ({r['status']}):\n{r['text'][:3000]}")
        out.append(f"Reply:\n{turn.final}")
    return "\n\n".join(out)


async def _decision_model(client: httpx.AsyncClient) -> None:
    """A case with `decisions` gets Kado Decisions: the fake server's offline; with a real model, the server's
    Kado key (ACF_LLM_PROVIDER=kado) or else KADO_API_KEY. Without either the agent has no `decide` tool."""
    from acf import config

    s = config.settings
    if s.llm_provider == "anthropic" and s.llm_api_key == "test-key":  # offline: the fake model server
        body = {"api_key": "kado_live_eval", "base_url": f"{s.llm_base_url}/v1"}
    elif s.llm_provider != "kado" and os.environ.get("KADO_API_KEY"):
        body = {"api_key": os.environ["KADO_API_KEY"], "base_url": ""}
    else:
        return
    (await client.put("/api/settings/providers/kado", json=body)).raise_for_status()


async def run_case(case: dict) -> Outputs:
    import asyncio
    import sys

    from acf import workspace
    from acf.agent import review, titles
    from acf.db import Chat, session_scope
    from acf.main import create_app
    from tests.acp_client import acp_connect

    transport = httpx.ASGITransport(app=create_app())
    logging.getLogger().setLevel(logging.ERROR)  # create_app sets INFO; a run reports its own progress
    async with httpx.AsyncClient(transport=transport, base_url="http://evals", timeout=300) as client:
        email = f"eval{next(_n)}-{time.time_ns()}@example.com"
        r = await client.post("/api/auth/signup", json={"email": email, "password": "correct horse", "name": "Sam"})
        r.raise_for_status()
        uid = r.json()["user"]["id"]
        for rel, text in (case.get("files") or {}).items():
            path = workspace.resolve(uid, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        if case.get("decisions"):
            await _decision_model(client)
        root = workspace.user_root(uid)
        before = _snapshot(root)
        if case.get("home"):
            workspace.write_file(uid, "mail_data.json", json.dumps(case["home"].get("mail_data") or {}))
            mail_data_path = str(workspace.resolve(uid, "mail_data.json"))
            cfg = {
                "mcpServers": {
                    "mail": {"command": sys.executable, "args": [MAIL_MCP], "env": {"MAIL_MCP_DATA": mail_data_path}}
                }
            }
            (await client.put("/api/mcp/config", json={"config": json.dumps(cfg)})).raise_for_status()
            tz = case["home"].get("timezone", "UTC")
            (await client.post("/api/home/refresh", json={"timezone": tz})).raise_for_status()
            for _ in range(600):
                cur = (await client.get(f"/api/home?tz={tz}")).json()
                if cur["state"]["status"] != "running":
                    break
                await asyncio.sleep(0.1)
            after = _snapshot(root)
            return Outputs(
                {
                    "home": json.dumps(cur, indent=2),
                    "changed": "\n".join(sorted(p for p in after if before.get(p) != after[p])),
                    "reply": json.dumps(cur, indent=2),
                },
                uid,
            )
        chat_id = (await client.post("/api/chats", json={})).json()["id"]
        turns = []
        async with acp_connect(client) as acp:
            for message in case["messages"]:
                turns.append(await _prompt(acp, chat_id, message))
        await titles.wait(chat_id)
        await review.wait(uid)
        after = _snapshot(root)
        with session_scope() as db:
            title = db.get(Chat, chat_id).title
    last = turns[-1]
    return Outputs(
        {
            "reply": last.final,
            "replies": "\n\n".join(t for turn in turns for t in turn.texts),
            "error": last.error,
            "title": title,
            "changed": "\n".join(sorted(p for p in after if before.get(p) != after[p])),
            "tools": "\n".join(
                json.dumps({"title": u.get("title"), "input": u.get("rawInput")}, ensure_ascii=False)
                for turn in turns
                for u in turn.of("tool_call")
            ),
            "transcript": _transcript(turns),
        },
        uid,
    )
