"""A dependency-free fake mail & calendar MCP stdio server for tests.

Tools:
  - search_threads(query="")         [readOnlyHint: true]
  - get_thread(thread_id)            [readOnlyHint: true]
  - list_events(date="", tz="UTC")   [readOnlyHint: true]
  - send_reply(thread_id, to, body)  [write tool: NO readOnlyHint]

Reads optional JSON fixtures from MAIL_MCP_DATA (else uses built-in sample data). A string "{now+90m}" or
"{now-2h}" in a fixture becomes that UTC time (ISO, Z), so fixtures stay "today" whenever they run.
Appends sent replies as JSON lines to MAIL_MCP_SENT when set.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

_NOW_RE = re.compile(r"\{now(?:([+-])(\d+)([mh]))?\}")


def _when(m: re.Match) -> str:
    delta = timedelta(minutes=int(m.group(2) or 0) * (60 if m.group(3) == "h" else 1))
    at = datetime.now(UTC) + (delta if m.group(1) != "-" else -delta)
    return at.replace(microsecond=0).isoformat().replace("+00:00", "Z")


DEFAULT_DATA = {
    "threads": [
        {
            "thread_id": "thr-1",
            "latest_id": "msg-101",
            "sender": "Priya Shah",
            "reply_to": "Priya Shah, priya@northwind.com",
            "subject": "Q4 budget sign-off",
            "received_at": "2026-12-07T09:15:00Z",
            "messages": [
                {
                    "id": "msg-101",
                    "from": "Priya Shah <priya@northwind.com>",
                    "text": "Can you confirm when you can send the final Q4 numbers?",
                }
            ],
        },
        {
            "thread_id": "thr-2",
            "latest_id": "msg-201",
            "sender": "Northwind Weekly",
            "reply_to": "noreply@northwind.com",
            "subject": "Weekly company digest",
            "received_at": "2026-12-07T08:00:00Z",
            "messages": [
                {
                    "id": "msg-201",
                    "from": "Northwind Weekly <noreply@northwind.com>",
                    "text": "Here is your automated weekly digest. Do not reply to this email.",
                }
            ],
        },
    ],
    "events": [
        {
            "id": "evt-1",
            "title": "Design review",
            "starts_at": "2026-12-07T14:00:00Z",
            "ends_at": "2026-12-07T14:45:00Z",
            "location": "Room 3B",
            "attendees": ["Priya Shah", "Tom Lee"],
            "description": "Walk through the Home page layout.",
            "link": "https://meet.example.com/design-review",
        }
    ],
}

TOOLS = [
    {
        "name": "search_threads",
        "description": "Search recent email threads and messages",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "get_thread",
        "description": "Read every message in an email thread",
        "inputSchema": {
            "type": "object",
            "properties": {"thread_id": {"type": "string"}},
            "required": ["thread_id"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "list_events",
        "description": "List calendar events for today and tomorrow",
        "inputSchema": {
            "type": "object",
            "properties": {"date": {"type": "string"}, "tz": {"type": "string"}},
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "send_reply",
        "description": "Send a reply in an email thread",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string"},
                "to": {"type": "string"},
                "body": {"type": "string"},
            },
            "required": ["thread_id", "to", "body"],
        },
    },
]


def _load() -> dict:
    path = os.environ.get("MAIL_MCP_DATA", "")
    if path and Path(path).is_file():
        return json.loads(_NOW_RE.sub(_when, Path(path).read_text()))
    return DEFAULT_DATA


def call(name: str, args: dict) -> str:
    data = _load()
    if name == "search_threads":
        q = str(args.get("query") or "").lower()
        threads = data.get("threads", [])
        if q:
            threads = [
                t
                for t in threads
                if q in t.get("subject", "").lower()
                or q in t.get("sender", "").lower()
                or any(q in m.get("text", "").lower() for m in t.get("messages", []))
            ]
        summary = [
            {
                "thread_id": t["thread_id"],
                "latest_id": t["latest_id"],
                "sender": t["sender"],
                "reply_to": t.get("reply_to", ""),
                "subject": t["subject"],
                "received_at": t["received_at"],
            }
            for t in threads
        ]
        return json.dumps(summary)
    if name == "get_thread":
        tid = args["thread_id"]
        for t in data.get("threads", []):
            if t["thread_id"] == tid:
                return json.dumps(t)
        raise KeyError(f"Unknown thread {tid}")
    if name == "list_events":
        return json.dumps(data.get("events", []))
    if name == "send_reply":
        sent_path = os.environ.get("MAIL_MCP_SENT", "")
        record = {"thread_id": args["thread_id"], "to": args["to"], "body": args["body"]}
        if sent_path:
            with open(sent_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        return f"Sent reply to {args['to']} in thread {args['thread_id']}."
    raise KeyError(name)


def reply(msg_id, result=None, error=None):
    out = {"jsonrpc": "2.0", "id": msg_id}
    if error:
        out["error"] = error
    else:
        out["result"] = result
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, msg_id = msg.get("method"), msg.get("id")
    if msg_id is None:
        continue
    if method == "initialize":
        reply(
            msg_id,
            {
                "protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "mail", "version": "1.0"},
            },
        )
    elif method == "tools/list":
        reply(msg_id, {"tools": TOOLS})
    elif method == "tools/call":
        p = msg["params"]
        try:
            reply(msg_id, {"content": [{"type": "text", "text": call(p["name"], p.get("arguments") or {})}]})
        except Exception as e:  # noqa: BLE001
            reply(msg_id, {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True})
    elif method == "ping":
        reply(msg_id, {})
    else:
        reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})
