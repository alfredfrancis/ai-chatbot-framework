"""A scripted, deterministic model server speaking both the Anthropic Messages API and the
OpenAI Chat Completions API. Used by backend tests and the end-to-end UI tests.

Rules (applied to the latest user text):
  run: <cmd>                  -> calls bash
  remember: <fact>            -> appends a bullet to memory.md via bash
  write: <path> | <content>   -> calls write
  edit: <path> | <old> | <new>-> calls edit
  read: <path> [<path> …]     -> calls read (several paths = parallel calls; first line only, so
                                 attached-file lines after it are ignored)
  show messages               -> lists every user message it received (steering/compaction checks)
  [Review] …                  -> a background review: for the latest earlier user message
                                 "learn: <path> | <content>" (backslash-n = newline) it writes the file, else
                                 "Nothing to save."
  learn slowly: <s> <path> | <content> -> as "learn:", but when it is the latest user message the review's next
                                 step (after the write) waits <s> seconds: a review still running
  summarise the conversation… -> compaction summary
  tool: <name> <json args>    -> calls any tool by name (one per line = several calls at once); arguments that
                                 are not valid JSON are sent as they are (a model that wrote broken JSON)
  slow: <seconds> <text>      -> waits, then "Echo: <text>" (a model that is still thinking)
  cached: <read> <write> <text> -> "Echo: <text>", reporting <read> tokens read from the prompt cache and <write>
                                 written to it (OpenAI too, which then reports usage)
  typing: <text>              -> "Echo: <text>", streamed one word every 0.3 s
  think: <text>               -> thinks "Considering: <text>", then "Echo: <text>"
  [background job …          -> "Background done: <the note>" (a background command finished)
  [App: …] <event>\n<rest>     -> a message from a personal app: the rules apply to <rest>
  … [Use skill: n](path)      -> a message that calls a skill with /n (its last line): reads that SKILL.md
  reply: <text>               -> replies with <text> verbatim (newlines kept), e.g. an ```openui view
  show system                 -> replies with the system prompt
  list tools                  -> replies with the tool names it was given
  show model                  -> replies with the model the request asked for
  show effort                 -> replies with the effort the request asked for (Anthropic output_config.effort,
                                 OpenAI reasoning_effort; "none" without one)
A request for the model "missing-model" gets a 404, as a provider answers for an unknown model.
  anything else               -> "Echo: <text>"
After a tool result it replies "Result: <tool output>".
The Anthropic API reports input_tokens = request body size / 4 (OpenAI reports no usage, except for `cached:`).
Both APIs stream (SSE) when the request asks for it; text is sent word by word.
It also answers decision-model requests (Kado, OpenRouter, TypeSafe, Azure Foundry paths; see `_decisions`).

Run standalone: python -m tests.fakes.fake_llm --port 9100
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
REQUESTS: list[dict[str, Any]] = []
HOME_QUEUE: list[dict[str, Any]] = []
NEXT_QUEUE: list[dict[str, Any]] = []
_ACTIVE_HOME: dict[str, Any] = {}


LEARN = ("learn:", "learn slowly:")


def _review_delay(users: list[str]) -> float:
    """Seconds a review's step after a tool result waits: from "learn slowly:" as the latest user message."""
    if len(users) >= 2 and users[-1].startswith("[Review]") and users[-2].lower().startswith("learn slowly:"):
        return float(users[-2].split(":", 1)[1].split()[0])
    return 0


def decide(
    last_user: str | None,
    tool_result: str | None,
    system: str,
    tool_names: list[str],
    history_users: list[str] | None = None,
    model: str = "",
    effort: str = "",
) -> dict:
    """Return {"text": str} and optionally {"calls": [(name, args), ...]}."""
    if last_user is None and tool_result is not None:
        return {"text": f"Result: {tool_result[:2000]}", "delay": _review_delay(history_users or [])}
    text = (last_user or "").strip()
    low = text.lower()
    if text.startswith("[App:") and "\n" in text:
        return decide(text.split("\n", 1)[1], tool_result, system, tool_names, history_users, model, effort)
    used = re.fullmatch(r"\[Use skill: [^\]]+\]\(([^)]+)\)", text.splitlines()[-1]) if text else None
    if used:
        return {"calls": [("read", {"path": used.group(1)})], "text": ""}
    if low.startswith("summarise the conversation"):
        return {"text": f"SUMMARY of {len(history_users or [])} user messages: " + " | ".join(history_users or [])}
    if text.startswith("[Title]"):
        # A title from the first message: its first words, without a "run:"-style rule word.
        first = text.split("User:\n", 1)[-1].split("\n\nAssistant:", 1)[0].splitlines()[0]
        words = re.sub(r"^[a-z]+:\s*", "", first).split()[:5]
        return {"text": f'"{" ".join(words).capitalize()}."'}
    if text.startswith("[Review]"):
        learn = next((u for u in reversed(history_users or []) if u.lower().startswith(LEARN)), None)
        if not learn:
            return {"text": "Nothing to save."}
        rest = learn.split(":", 1)[1]
        if learn.lower().startswith("learn slowly:"):
            rest = rest.strip().partition(" ")[2]
        path, _, content = rest.partition("|")
        return {"calls": [("write", {"path": path.strip(), "content": content.strip().replace("\\n", "\n")})]}
    if low.startswith("run:"):
        return {"calls": [("bash", {"command": text[4:].strip()})], "text": "Running that now."}
    if low.startswith("remember:"):
        fact = text[9:].strip().replace("'", "")
        return {"calls": [("bash", {"command": f"printf -- '- %s\\n' '{fact}' >> memory.md"})], "text": ""}
    if low.startswith("write:"):
        path, _, content = text[6:].partition("|")
        return {"calls": [("write", {"path": path.strip(), "content": content.strip()})], "text": ""}
    if low.startswith("edit:"):
        path, old, new = (x.strip() for x in text[5:].split("|"))
        return {"calls": [("edit", {"path": path, "old_string": old, "new_string": new})], "text": ""}
    if low.startswith("read:"):
        paths = text[5:].splitlines()[0].split()
        return {"calls": [("read", {"path": p}) for p in paths], "text": ""}
    if low.startswith("tool:"):
        calls = []
        for line in text.splitlines():
            name, _, args = line.strip()[5:].strip().partition(" ")
            try:
                calls.append((name, json.loads(args or "{}")))
            except json.JSONDecodeError:
                calls.append((name, args))  # sent verbatim: the model's broken JSON
        return {"calls": calls, "text": ""}
    if low.startswith("reply:"):
        return {"text": text[6:].strip()}
    if low.startswith("typing:"):
        return {"text": f"Echo: {text[7:].strip()}", "word_delay": 0.3}
    if low.startswith("think:"):
        rest = text[6:].strip()
        return {"text": f"Echo: {rest}", "thinking": f"Considering: {rest}"}
    if low.startswith("cached:"):
        read, write, rest = (text[7:].strip().split(" ", 2) + ["", ""])[:3]
        return {"text": f"Echo: {rest}", "cache": (int(read), int(write))}
    if low.startswith("slow:"):
        secs, _, rest = text[5:].strip().partition(" ")
        return {"text": f"Echo: {rest}", "delay": float(secs)}
    if low.startswith("[background job"):
        return {"text": f"Background done: {text[:2000]}"}
    if low == "show system":
        return {"text": system}
    if low == "show model":
        return {"text": f"Model: {model}"}
    if low == "show effort":
        return {"text": f"Effort: {effort or 'none'}"}
    if low == "list tools":
        return {"text": "Tools: " + ", ".join(tool_names)}
    if low == "show messages":
        return {"text": "Messages: " + " | ".join(history_users or [])}
    return {"text": f"Echo: {text}"}


def input_tokens(body: dict) -> int:
    """What the fake 'counts' for a request: its system, tools and messages at ~4 characters a token."""
    return len(json.dumps([body.get("system"), body.get("tools"), body.get("messages")])) // 4


def _pieces(text: str) -> list[str]:
    """Split text into word-sized stream deltas (whitespace kept)."""
    return re.findall(r"\s*\S+", text) or [text]


def _sse(gen: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(gen, media_type="text/event-stream")


def _texts(content) -> list[str]:
    if isinstance(content, str):
        return [content]
    return [b.get("text", "") for b in content if b.get("type") == "text"]


# ------------------------------------------------------------- Anthropic


@app.post("/v1/messages")
async def messages(request: Request):
    body = await request.json()
    REQUESTS.append({"api": "anthropic", "headers": dict(request.headers), "body": body})
    if body["model"] == "missing-model":
        error = {"type": "not_found_error", "message": "model: missing-model"}
        return JSONResponse({"type": "error", "error": error}, status_code=404)
    msgs = body["messages"]
    last = msgs[-1]
    blocks = last["content"] if isinstance(last["content"], list) else [{"type": "text", "text": last["content"]}]
    results = [b for b in blocks if b.get("type") == "tool_result"]
    texts = [b.get("text", "") for b in blocks if b.get("type") == "text" and b.get("text", "").strip()]
    tool_result = None
    if results:
        c = results[-1]["content"]
        tool_result = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c)
    last_user = texts[-1] if texts else None
    users = [t for m in msgs if m["role"] == "user" for t in _texts(m["content"]) if t.strip()]
    system = body.get("system") or ""
    if isinstance(system, list):
        system = " ".join(b.get("text", "") for b in system)
    effort = (body.get("output_config") or {}).get("effort", "")
    tool_names = [t["name"] for t in body.get("tools", [])]

    if users and users[0].startswith("[Home]"):
        step_idx = sum(1 for m in msgs if m["role"] == "assistant")
        if step_idx == 0:
            cur = _ACTIVE_HOME.get("cur")
            if cur and cur.get("error") and cur.get("_left", 0) > 0:
                script = cur
            else:
                script = HOME_QUEUE.pop(0) if HOME_QUEUE else {"steps": []}
                if script.get("error") and "_left" not in script:
                    script = {**script, "_left": int(script.get("tries", 3))}
                _ACTIVE_HOME["cur"] = script
        else:
            script = _ACTIVE_HOME.get("cur") or {"steps": []}
        if script.get("delay") and step_idx == 0:
            await asyncio.sleep(float(script["delay"]))
        if script.get("error"):
            script["_left"] = max(0, int(script.get("_left", 1)) - 1)
            code = int(script["error"])
            return JSONResponse(
                {"type": "error", "error": {"type": "api_error", "message": "scripted error"}}, status_code=code
            )
        steps = script.get("steps") or []
        if steps:
            if step_idx < len(steps):
                d = decide(steps[step_idx], None, system, tool_names, users, body["model"], effort)
            else:
                d = {"text": f"Result: {tool_result or 'Done.'}"}
        elif step_idx == 0:
            d = {"calls": [("save_home", {})], "text": ""}
        else:
            d = {"text": "Done."}
    else:
        if NEXT_QUEUE and tool_result is None:
            nxt = NEXT_QUEUE.pop(0)
            if nxt.get("delay"):
                await asyncio.sleep(float(nxt["delay"]))
            if nxt.get("error"):
                return JSONResponse(
                    {"type": "error", "error": {"type": "api_error", "message": "scripted error"}},
                    status_code=int(nxt["error"]),
                )
            if nxt.get("rule"):
                last_user = nxt["rule"]
        d = decide(last_user, tool_result, system, tool_names, users, body["model"], effort)
    await asyncio.sleep(d.get("delay", 0))
    content: list[dict] = [
        {"type": "thinking", "thinking": d.get("thinking", ""), "signature": "sig-" + uuid.uuid4().hex[:8]}
    ]
    if d.get("text"):
        content.append({"type": "text", "text": d["text"]})
    for name, args in d.get("calls", []):
        block = {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:12], "name": name, "input": args}
        if isinstance(args, str):  # broken JSON: only a stream can carry it (as partial_json)
            block.update(input={}, raw_input=args)
        content.append(block)
    message = {
        "id": "msg_" + uuid.uuid4().hex[:12],
        "type": "message",
        "role": "assistant",
        "model": body["model"],
        "content": content,
        "stop_reason": "tool_use" if d.get("calls") else "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": input_tokens(body), "output_tokens": 10},
    }
    if d.get("cache"):
        read, write = d["cache"]
        message["usage"].update(cache_read_input_tokens=read, cache_creation_input_tokens=write)
    if not body.get("stream"):
        for b in content:
            b.pop("raw_input", None)
        return message
    return _sse(_anthropic_stream(message, d.get("word_delay", 0)))


async def _anthropic_stream(message: dict, word_delay: float) -> AsyncIterator[str]:
    def ev(data: dict) -> str:
        return f"event: {data['type']}\ndata: {json.dumps(data)}\n\n"

    start = {**message, "content": [], "stop_reason": None, "usage": {**message["usage"], "output_tokens": 1}}
    yield ev({"type": "message_start", "message": start})
    for i, block in enumerate(message["content"]):
        kind = block["type"]
        empty = {
            "thinking": {"type": "thinking", "thinking": "", "signature": ""},
            "text": {"type": "text", "text": ""},
        }
        raw = block.pop("raw_input", None)
        first = empty.get(kind) or {**block, "input": {}}
        yield ev({"type": "content_block_start", "index": i, "content_block": first})
        if kind == "thinking":
            if block["thinking"]:
                yield ev(
                    {
                        "type": "content_block_delta",
                        "index": i,
                        "delta": {"type": "thinking_delta", "thinking": block["thinking"]},
                    }
                )
            yield ev(
                {
                    "type": "content_block_delta",
                    "index": i,
                    "delta": {"type": "signature_delta", "signature": block["signature"]},
                }
            )
        elif kind == "text":
            for piece in _pieces(block["text"]):
                await asyncio.sleep(word_delay)
                yield ev({"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": piece}})
        else:
            partial = raw if raw is not None else json.dumps(block["input"])
            yield ev(
                {
                    "type": "content_block_delta",
                    "index": i,
                    "delta": {"type": "input_json_delta", "partial_json": partial},
                }
            )
        yield ev({"type": "content_block_stop", "index": i})
    delta = {"stop_reason": message["stop_reason"], "stop_sequence": None}
    yield ev({"type": "message_delta", "delta": delta, "usage": message["usage"]})
    yield ev({"type": "message_stop"})


# ------------------------------------------------------------- OpenAI


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    body = await request.json()
    REQUESTS.append({"api": "openai", "headers": dict(request.headers), "body": body})
    msgs = body["messages"]
    last = msgs[-1]
    system = next((m["content"] for m in msgs if m["role"] == "system"), "")
    if isinstance(system, list):
        system = " ".join(_texts(system))
    tool_result = last["content"] if last["role"] == "tool" else None
    last_user = " ".join(_texts(last["content"])) if last["role"] == "user" else None
    users = [" ".join(_texts(m["content"])) for m in msgs if m["role"] == "user"]
    tool_names = [t["function"]["name"] for t in body.get("tools", [])]
    d = decide(
        last_user, tool_result, system, tool_names, users, body.get("model", ""), body.get("reasoning_effort", "")
    )
    await asyncio.sleep(d.get("delay", 0))
    message: dict[str, Any] = {"role": "assistant", "content": d.get("text") or None}
    if d.get("calls"):
        message["tool_calls"] = [
            {
                "id": "call_" + uuid.uuid4().hex[:12],
                "type": "function",
                "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)},
            }
            for name, args in d["calls"]
        ]
    finish = "tool_calls" if d.get("calls") else "stop"
    usage = None
    if d.get("cache"):  # OpenAI counts cached tokens inside prompt_tokens; cache_write_tokens is OpenRouter's
        read, write = d["cache"]
        details = {"cached_tokens": read, "cache_write_tokens": write}
        usage = {"prompt_tokens": input_tokens(body) + read + write, "completion_tokens": 10}
        usage.update(total_tokens=usage["prompt_tokens"] + 10, prompt_tokens_details=details)
    if body.get("stream"):
        wants = (body.get("stream_options") or {}).get("include_usage")
        return _sse(_openai_stream(message, finish, d.get("word_delay", 0), usage if wants else None))
    reply = {
        "id": "chatcmpl-x",
        "object": "chat.completion",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
    }
    return {**reply, "usage": usage} if usage else reply


async def _openai_stream(
    message: dict, finish: str, word_delay: float, usage: dict | None = None
) -> AsyncIterator[str]:
    def chunk(delta: dict, reason: str | None = None) -> str:
        data = {
            "id": "chatcmpl-x",
            "object": "chat.completion.chunk",
            "model": "fake",
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
        }
        return f"data: {json.dumps(data)}\n\n"

    yield chunk({"role": "assistant", "content": ""})
    for piece in _pieces(message["content"]) if message["content"] else []:
        await asyncio.sleep(word_delay)
        yield chunk({"content": piece})
    for i, call in enumerate(message.get("tool_calls", [])):
        yield chunk({"tool_calls": [{"index": i, **call}]})
    yield chunk({}, finish)
    if usage:
        data = {"id": "chatcmpl-x", "object": "chat.completion.chunk", "model": "fake", "choices": [], "usage": usage}
        yield f"data: {json.dumps(data)}\n\n"
    yield "data: [DONE]\n\n"


# ------------------------------------------------------------- Decision models


def _decision_answer(q: dict[str, Any]) -> dict[str, Any]:
    """noul: 0.85; choice: the first option, 0.9; score: the top level, 0.7 (the rest share what is left)."""
    kind, criteria = q.get("type"), q.get("criteria")
    if kind == "choice" and isinstance(criteria, dict):
        names = list(criteria)
        rest = round(0.1 / max(len(names) - 1, 1), 6)
        probs = {n: (0.9 if i == 0 else rest) for i, n in enumerate(names)}
        return {"type": "choice", "choice": names[0], "confidence": 0.9, "probabilities": probs}
    if kind == "score" and isinstance(criteria, list):
        top = len(criteria) - 1
        rest = round(0.3 / max(top, 1), 6)
        probs = {str(i): (0.7 if i == top else rest) for i in range(len(criteria))}
        legend = {str(i): str(c) for i, c in enumerate(criteria)}
        score = sum(i * p for i, p in enumerate(probs.values()))
        return {"type": "score", "score": score, "confidence": 0.7, "legend": legend, "probabilities": probs}
    return {"type": "noul", "noul": 0.85}


async def _decisions(request: Request, api: str):
    """Kado (/v1/decisions), OpenRouter (/api/v1/decisions), TypeSafe (/v1/systemone) and Azure Foundry
    (/providers/microsoft/v1/systemone) share one request and answer shape. A state holding "fail:<status>"
    answers with that status and a body the app must not pass on; "fail:garbage" answers 200 without answers;
    the model "missing-model" gets a 404."""
    body = await request.json()
    REQUESTS.append({"api": api, "path": request.url.path, "headers": dict(request.headers), "body": body})
    state = json.dumps(body.get("state"))
    found = re.search(r"fail:(\w+)", state)
    failure = "404" if body.get("model") == "missing-model" else found.group(1) if found else ""
    if failure == "garbage":
        return {"model": body.get("model"), "result": "not what you asked for"}
    if failure:
        error = {"message": "PROVIDER-SECRET-BODY upstream detail", "type": "error", "code": "x"}
        return JSONResponse({"error": error}, status_code=int(failure))
    answers = {name: _decision_answer(q) for name, q in (body.get("questions") or {}).items()}
    usage = {"input_tokens": len(json.dumps(body)) // 4, "output_tokens": len(answers)}
    return {"model": body.get("model"), "answers": answers, "usage": usage}


@app.post("/v1/decisions")
async def kado_decisions(request: Request):
    return await _decisions(request, "kado")


@app.post("/api/v1/decisions")
async def openrouter_decisions(request: Request):
    return await _decisions(request, "openrouter")


@app.post("/v1/systemone")
async def typesafe_decisions(request: Request):
    return await _decisions(request, "typesafe")


@app.post("/providers/microsoft/v1/systemone")
async def azure_decisions(request: Request):
    return await _decisions(request, "azure")


@app.get("/_requests")
def requests_log():
    return REQUESTS


@app.delete("/_requests")
def clear_requests():
    REQUESTS.clear()
    return {"ok": True}


@app.post("/_fake/home")
async def push_home_script(request: Request):
    HOME_QUEUE.append(await request.json())
    return {"ok": True, "queued": len(HOME_QUEUE)}


@app.delete("/_fake/home")
def clear_home_scripts():
    HOME_QUEUE.clear()
    _ACTIVE_HOME.clear()
    return {"ok": True}


@app.post("/_fake/next")
async def push_next_script(request: Request):
    NEXT_QUEUE.append(await request.json())
    return {"ok": True, "queued": len(NEXT_QUEUE)}


@app.delete("/_fake/next")
def clear_next_scripts():
    NEXT_QUEUE.clear()
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn

    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=9100)
    args = p.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
