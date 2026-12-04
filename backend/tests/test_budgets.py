"""Monthly budgets (acf.budget): who may still start billed work this month, and where that is enforced."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import time
from datetime import datetime

import httpx
import pytest
from sqlalchemy import select

from acf import budget, scheduler, usage
from acf.agent import titles
from acf.db import AdminEvent, Chat, Message, Task, UsageEvent, User, session_scope, utcnow
from tests.acp_client import acp_connect
from tests.conftest import DOLLAR, prompt, send, spend
from tests.fakes import fake_llm


def set_own_budget(user_id: int, micros: int | None) -> None:
    with session_scope() as db:
        db.get(User, user_id).budget_micros = micros


def model_calls() -> int:
    return len(fake_llm.REQUESTS)


async def new_chat(client) -> int:
    return (await client.post("/api/chats", json={})).json()["id"]


def stored(chat_id: int) -> list[tuple[str, str]]:
    with session_scope() as db:
        return [(m.role, m.content) for m in db.query(Message).filter_by(chat_id=chat_id).order_by(Message.id)]


# ------------------------------------------------------------------ the budget


async def test_budgets_are_off_until_the_company_sets_a_default(client, user, org):
    spend(user["id"], 1000 * DOLLAR)
    set_own_budget(user["id"], 1)  # an override alone doesn't turn budgets on
    assert (await client.get("/api/budget/me")).json()["state"] == "off"
    turn = await send(client, await new_chat(client), "hello")
    assert turn.stop_reason == "end_turn" and turn.final == "Echo: hello"


async def test_a_persons_budget_is_their_own_else_the_default(client, user, org):
    org(default=10 * DOLLAR)
    me = (await client.get("/api/budget/me")).json()
    assert (me["state"], me["allowance_micros"], me["spent_micros"]) == ("ok", 10 * DOLLAR, 0)
    set_own_budget(user["id"], 3 * DOLLAR)
    assert (await client.get("/api/budget/me")).json()["allowance_micros"] == 3 * DOLLAR
    set_own_budget(user["id"], None)
    assert (await client.get("/api/budget/me")).json()["allowance_micros"] == 10 * DOLLAR


async def test_warn_from_80_percent(client, user, org):
    org(default=10 * DOLLAR)
    spend(user["id"], 7_990_000)
    assert (await client.get("/api/budget/me")).json()["state"] == "ok"
    spend(user["id"], 10_000)
    me = (await client.get("/api/budget/me")).json()
    assert (me["state"], me["percent"]) == ("warn", 80)
    assert me["message"].startswith("You've used 80% of your monthly budget. It resets on ")
    turn = await send(client, await new_chat(client), "hello")  # a warning doesn't stop anything
    assert turn.final == "Echo: hello"


async def test_spend_paid_by_the_users_own_key_doesnt_count(client, user, org):
    org(default=DOLLAR)
    spend(user["id"], 5 * DOLLAR, billed=False)
    assert (await client.get("/api/budget/me")).json()["state"] == "ok"


async def test_at_100_percent_a_prompt_is_refused_without_a_model_call(client, user, org):
    org(default=DOLLAR)
    spend(user["id"], DOLLAR)
    chat_id = await new_chat(client)
    calls = model_calls()
    turn = await send(client, chat_id, "hello")
    assert model_calls() == calls
    assert turn.stop_reason == "refusal" and turn.error is None and turn.texts == []
    month = budget.check(user["id"]).month
    expected = f"You've used your $1.00 budget for {month:%B}. It resets on "
    assert len(turn.notices) == 1 and turn.notices[0].startswith(expected)
    # The message stays in the chat, with a note that says why it got no answer.
    assert stored(chat_id) == [("user", "hello"), ("note", turn.notices[0])]
    me = (await client.get("/api/budget/me")).json()
    assert (me["state"], me["percent"], me["message"]) == ("blocked", 100, turn.notices[0])
    with session_scope() as db:
        assert db.scalar(select(UsageEvent.id).where(UsageEvent.chat_id == chat_id)) is None


async def test_a_message_sent_while_blocked_is_refused_again_and_a_raised_budget_lets_it_through(client, user, org):
    org(default=DOLLAR)
    spend(user["id"], DOLLAR)
    chat_id = await new_chat(client)
    async with acp_connect(client) as acp:
        assert (await prompt(acp, chat_id, "first")).stop_reason == "refusal"
        assert (await prompt(acp, chat_id, "second")).stop_reason == "refusal"
        set_own_budget(user["id"], 2 * DOLLAR)
        turn = await prompt(acp, chat_id, "show messages")
    assert turn.stop_reason == "end_turn"
    assert "first" in turn.final and "second" in turn.final  # what was refused is still in the conversation


async def test_the_company_cap_blocks_everyone(client, user, org):
    org(default=100 * DOLLAR, cap=usage.org_month_spend(utcnow()) + DOLLAR)
    assert (await client.get("/api/budget/me")).json()["state"] == "ok"
    spend(user["id"], DOLLAR)  # the user is far from their own budget; the company is at its cap
    me = (await client.get("/api/budget/me")).json()
    assert (me["state"], me["company_capped"]) == ("blocked", True)
    assert me["message"].startswith("Your company has reached its AI spending limit for ")
    turn = await send(client, await new_chat(client), "hello")
    assert turn.stop_reason == "refusal" and turn.notices == [me["message"]]


async def test_a_call_under_way_finishes_then_the_next_step_stops(client, user, org):
    org(default=1)  # one micro-dollar: the first call starts, spends it all, and the next step stops
    chat_id = await new_chat(client)
    before = model_calls()
    turn = await send(client, chat_id, "hello")  # single call in progress finishes and counts
    assert turn.stop_reason == "end_turn" and turn.final == "Echo: hello"
    assert model_calls() == before + 1
    assert budget.check(user["id"]).state == "blocked"
    assert (await send(client, chat_id, "again")).stop_reason == "refusal"

    # A multi-step turn: call 1 runs (and its tool runs), then step 2 sees the budget is spent and stops.
    set_own_budget(user["id"], None)
    org(default=usage.month_spend(user["id"], utcnow()) + 1)
    chat2 = await new_chat(client)
    calls_before = model_calls()
    turn2 = await send(client, chat2, "run: echo hi")
    assert turn2.stop_reason == "refusal"
    assert model_calls() == calls_before + 1  # step 2 never called the model
    assert any("budget" in n.lower() for n in turn2.notices)


async def test_a_sub_agent_doesnt_start_once_the_budget_is_spent(client, user, org):
    org(default=1)
    args = {"description": "Job", "prompt": "hello"}
    turn = await send(client, await new_chat(client), f"tool: agent {json.dumps(args)}")
    (result,) = turn.results
    assert result["status"] == "failed"
    assert result["text"].startswith("The sub-agent could not finish: You've used your $0.000001 budget for ")
    assert turn.stop_reason == "refusal"  # step 2 checks the budget too and stops with a note
    with session_scope() as db:
        assert (
            db.scalar(select(UsageEvent.id).where(UsageEvent.user_id == user["id"], UsageEvent.source == "subagent"))
            is None
        )


async def test_a_blocked_task_run_is_marked_and_opens_no_chat(client, user, org):
    org(default=DOLLAR)
    spend(user["id"], DOLLAR)
    task = (await client.post("/api/tasks", json={"name": "Daily", "prompt": "hi", "schedule": "0 9 * * *"})).json()
    r = (await client.post(f"/api/tasks/{task['id']}/run")).json()
    assert r == {"chat_id": None, "status": "blocked: budget"}
    (listed,) = [t for t in (await client.get("/api/tasks")).json() if t["id"] == task["id"]]
    assert listed["last_status"] == "blocked: budget" and listed["last_run_at"] and listed["enabled"]
    with session_scope() as db:
        assert db.query(Chat).filter_by(task_id=task["id"]).count() == 0
    # With budget again, the next run goes ahead.
    set_own_budget(user["id"], 2 * DOLLAR)
    chat_id = await scheduler.run_task(task["id"])
    assert chat_id is not None
    with session_scope() as db:
        assert db.get(Task, task["id"]).last_status == "ok"


async def test_a_due_task_of_a_blocked_user_is_marked_on_the_schedulers_tick(client, user, org):
    org(default=DOLLAR)
    spend(user["id"], DOLLAR)
    task = (await client.post("/api/tasks", json={"name": "Hourly", "prompt": "hi", "schedule": "0 * * * *"})).json()
    with session_scope() as db:
        db.get(Task, task["id"]).next_run_at = utcnow()
    assert task["id"] in await scheduler.tick()
    for _ in range(100):
        with session_scope() as db:
            if db.get(Task, task["id"]).last_status:
                break
        await asyncio.sleep(0.02)
    with session_scope() as db:
        assert db.get(Task, task["id"]).last_status == "blocked: budget"


async def test_housekeeping_is_skipped_while_blocked(client, user, org):
    org(default=DOLLAR)
    spend(user["id"], DOLLAR)
    chat_id = await new_chat(client)
    with session_scope() as db:
        me = db.get(User, user["id"])
    calls = model_calls()
    await titles._name(me, chat_id, "first message", "a reply")
    assert model_calls() == calls


async def test_a_month_runs_in_the_companys_timezone(client, user, org):
    org(default=10 * DOLLAR, timezone="Pacific/Auckland")  # UTC+13 in December
    spend(user["id"], DOLLAR, at=datetime(2026, 11, 30, 10, 59))  # 23:59 on 30 November in Auckland
    spend(user["id"], 2 * DOLLAR, at=datetime(2026, 11, 30, 11, 0))  # midnight, 1 December in Auckland
    december = budget.check(user["id"], now=datetime(2026, 12, 15))
    assert (december.spent_micros, str(december.month), str(december.resets_on)) == (
        2 * DOLLAR,
        "2026-12-01",
        "2027-01-01",
    )
    november = budget.check(user["id"], now=datetime(2026, 11, 30, 10, 0))
    assert (november.spent_micros, str(november.month)) == (DOLLAR, "2026-11-01")
    org(default=10 * DOLLAR, timezone="UTC")  # in UTC both calls were in November
    assert budget.check(user["id"], now=datetime(2026, 12, 15)).spent_micros == 0
    assert budget.check(user["id"], now=datetime(2026, 11, 30, 12)).spent_micros == 3 * DOLLAR


# ------------------------------------------------------------------ the user's own keys


async def test_own_keys_are_free_and_never_blocked_while_the_company_allows_them(client, user, org):
    org(default=DOLLAR, allow_user_keys=True)
    spend(user["id"], DOLLAR)
    r = await client.put("/api/settings/providers/anthropic", json={"base_url": "", "api_key": "my-own-key"})
    assert r.status_code == 200 and r.json()["user_keys"] is True
    turn = await send(client, await new_chat(client), "hello")
    assert turn.final == "Echo: hello"
    with session_scope() as db:
        row = db.scalars(
            select(UsageEvent).where(UsageEvent.user_id == user["id"]).order_by(UsageEvent.id.desc())
        ).first()
        assert not row.billed


async def test_own_keys_are_refused_and_unused_when_the_company_turns_them_off(client, user, org):
    r = await client.put("/api/settings/providers/anthropic", json={"base_url": "", "api_key": "my-own-key"})
    assert r.status_code == 200  # budgets are off: keys are the user's business
    org(default=DOLLAR)  # budgets on; own keys off (the default)
    settings = (await client.get("/api/settings")).json()
    assert settings["user_keys"] is False
    r = await client.put("/api/settings/providers/openai", json={"base_url": "", "api_key": "another-key"})
    assert r.status_code == 403 and "own API keys are turned off" in r.json()["detail"]
    # The stored key stays stored but isn't sent: the call is the company's, billed, and counts.
    fake_llm.REQUESTS.clear()
    assert (await send(client, await new_chat(client), "hello")).final == "Echo: hello"
    sent = fake_llm.REQUESTS[-1]["headers"]
    assert (sent.get("x-api-key") or sent.get("authorization", "").removeprefix("Bearer ")) == "test-key"
    with session_scope() as db:
        row = db.scalars(select(UsageEvent).where(UsageEvent.user_id == user["id"])).one()
        assert row.billed and row.cost_micros > 0
        assert "my-own-key" in db.get(User, user["id"]).llm_connections
    spend(user["id"], DOLLAR)
    assert (await send(client, await new_chat(client), "hello")).stop_reason == "refusal"


# ------------------------------------------------------------------ the admin's side


@pytest.fixture
async def admin_client(client, org):
    from acf.main import create_app

    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test", timeout=120)
    email = f"budget-admin-{time.time_ns()}@example.com"
    r = await c.post("/api/auth/signup", json={"email": email, "password": "correct horse", "name": "Ada"})
    with session_scope() as db:
        db.get(User, r.json()["user"]["id"]).role = "owner"
    yield c
    await c.aclose()


async def test_an_admin_sets_the_budgets_and_each_change_is_logged(client, user, admin_client):
    r = await client.put("/api/admin/budgets", json={"default_budget_micros": DOLLAR})
    assert r.status_code == 403
    r = await admin_client.put(
        "/api/admin/budgets", json={"default_budget_micros": 5 * DOLLAR, "company_cap_micros": None}
    )
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["default_budget_micros"], got["company_cap_micros"], got["allow_user_keys"]) == (
        5 * DOLLAR,
        None,
        False,
    )
    for bad in (
        {"default_budget_micros": -1},
        {"company_cap_micros": budget.MAX_MICROS + 1},
        {"default_budget_micros": "x"},
    ):
        assert (await admin_client.put("/api/admin/budgets", json=bad)).status_code == 422
    r = await admin_client.put(f"/api/admin/users/{user['id']}/budget", json={"budget_micros": 2 * DOLLAR})
    assert r.status_code == 200 and r.json()["budget_micros"] == 2 * DOLLAR
    assert (
        await admin_client.put(f"/api/admin/users/{user['id']}/budget", json={"budget_micros": -5})
    ).status_code == 422
    spend(user["id"], 1_500_000)
    people = (await admin_client.get("/api/admin/users", params={"q": user["email"]})).json()["users"]
    assert [(p["spent_micros"], p["allowance_micros"], p["budget_micros"]) for p in people] == [
        (1_500_000, 2 * DOLLAR, 2 * DOLLAR)
    ]
    with session_scope() as db:
        events = db.query(AdminEvent).filter(AdminEvent.action.in_(("budgets_changed", "budget_changed")))
        mine = [
            (e.action, e.details["to"])
            for e in events.order_by(AdminEvent.id)
            if e.action == "budgets_changed" or e.target_user_id == user["id"]
        ]
    assert mine[-2:] == [
        (
            "budgets_changed",
            {
                "default_budget_micros": 5 * DOLLAR,
                "company_cap_micros": None,
                "allow_user_keys": False,
                "auto_approve_micros": None,
            },
        ),
        ("budget_changed", 2 * DOLLAR),
    ]
    assert (await admin_client.get("/api/admin/budgets")).json()["company_spent_micros"] >= 1_500_000


async def test_a_company_cap_without_default_budget_is_enforced(client, user, org):
    org(default=None, cap=usage.org_month_spend(utcnow()) + DOLLAR)
    me = (await client.get("/api/budget/me")).json()
    assert (me["state"], me["allowance_micros"]) == ("ok", None)
    assert "budget" not in me["message"] or "$0.00" not in me["message"]
    spend(user["id"], DOLLAR)
    me = (await client.get("/api/budget/me")).json()
    assert (me["state"], me["company_capped"]) == ("blocked", True)
    assert (await send(client, await new_chat(client), "hello")).stop_reason == "refusal"


async def test_sub_agent_rechecks_budget_before_every_step(client, user, org, monkeypatch):
    from acf.agent import subagents
    from acf.agent.tools import ToolResult

    org(default=DOLLAR)  # enough for main step 1 and sub-agent step 1
    orig_call_tool = subagents.call_tool

    async def spend_in_step1(call, tools, ctx):
        res = await orig_call_tool(call, tools, ctx)
        spend(user["id"], DOLLAR)  # spend the rest before sub-agent step 2
        return ToolResult(res.content, res.is_error)

    monkeypatch.setattr(subagents, "call_tool", spend_in_step1)
    args = {"description": "Multi", "prompt": "run: echo step1"}
    calls = model_calls()
    turn = await send(client, await new_chat(client), f"tool: agent {json.dumps(args)}")
    (result,) = turn.results
    assert result["status"] == "failed"
    assert "You've used your" in result["text"]
    # Main step 1 (called agent) + sub-agent step 1 (called bash) = 2 calls; sub-agent step 2 & main step 2 stopped.
    assert model_calls() == calls + 2
    assert turn.stop_reason == "refusal"


async def _until(pred, timeout: float = 10) -> None:
    for _ in range(int(timeout / 0.01)):
        if pred():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


async def test_steering_while_blocked_is_saved_without_a_model_call(client, user, org):
    org(default=1)
    chat_id = await new_chat(client)
    before = model_calls()
    async with acp_connect(client) as acp:
        task = asyncio.create_task(prompt(acp, chat_id, "slow: 2 first"))
        await _until(lambda: model_calls() == before + 1)  # call 1 sent, not answering yet
        spend(user["id"], DOLLAR)  # blocked from here: the restart that steering causes must not call the model
        await acp.request(
            "session/prompt", {"sessionId": str(chat_id), "prompt": [{"type": "text", "text": "steered"}]}
        )
        turn = await task
    assert turn.stop_reason == "refusal"
    assert model_calls() == before + 1
    assert any(role == "user" and content == "steered" for role, content in stored(chat_id))


async def test_trailing_refused_turn_keeps_earlier_answer(client, user, org):
    org(default=10 * DOLLAR)
    chat_id = await new_chat(client)
    async with acp_connect(client) as acp:
        task = asyncio.create_task(prompt(acp, chat_id, "slow: 0.3 first"))
        await acp.wait_for(  # call 1 is answering: the next message waits for it instead of restarting it
            lambda n: (
                n.get("method") == "session/update"
                and n["params"]["sessionId"] == str(chat_id)
                and n["params"]["update"]["sessionUpdate"] == "agent_message_chunk"
            )
        )
        spend(user["id"], 10 * DOLLAR)
        await acp.request("session/prompt", {"sessionId": str(chat_id), "prompt": [{"type": "text", "text": "second"}]})
        turn = await task
    assert turn.stop_reason == "end_turn"
    assert "Echo: first" in turn.final
    assert any(role == "note" and "You've used your" in content for role, content in stored(chat_id))


async def test_only_owners_edit_company_budgets_and_csv_writes_json(client, user, admin_client):
    from acf.main import create_app

    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test", timeout=120)
    try:
        email = f"plain-admin-{time.time_ns()}@example.com"
        r = await c.post("/api/auth/signup", json={"email": email, "password": "correct horse", "name": "Ada"})
        with session_scope() as db:
            db.get(User, r.json()["user"]["id"]).role = "admin"
        assert (await c.get("/api/admin/budgets")).status_code == 200
        assert (await c.put("/api/admin/budgets", json={"default_budget_micros": DOLLAR})).status_code == 403
    finally:
        await c.aclose()

    await admin_client.put("/api/admin/budgets", json={"default_budget_micros": 3 * DOLLAR, "company_cap_micros": None})
    csv_text = (await admin_client.get("/api/admin/events.csv")).text
    rows = list(csv.reader(io.StringIO(csv_text)))
    budgets_rows = [row for row in rows if row[1] == "budgets_changed"]
    assert budgets_rows
    details = budgets_rows[-1][4]
    assert '"default_budget_micros"' in details  # JSON, not Python dict repr


async def test_budget_me_not_blocked_when_own_key_pays_and_base_url_blocked_when_keys_off(client, user, org):
    org(default=DOLLAR, allow_user_keys=True)
    spend(user["id"], DOLLAR)
    assert (await client.get("/api/budget/me")).json()["state"] == "blocked"
    await client.put("/api/settings/providers/anthropic", json={"base_url": "", "api_key": "my-own-key"})
    assert (await client.get("/api/budget/me")).json()["state"] == "ok"

    org(default=DOLLAR, allow_user_keys=False)
    assert (await client.get("/api/budget/me")).json()["state"] == "blocked"
    r = await client.put("/api/settings/providers/anthropic", json={"base_url": "https://evil.example.com"})
    assert r.status_code == 403


async def test_blocked_one_off_task_stays_enabled_until_budget_is_available(client, user, org):
    from datetime import timedelta

    org(default=DOLLAR)
    spend(user["id"], DOLLAR)
    future = (utcnow() + timedelta(hours=1)).isoformat() + "Z"
    task = (await client.post("/api/tasks", json={"name": "Once", "prompt": "hi", "run_at": future})).json()
    with session_scope() as db:
        t = db.get(Task, task["id"])
        t.next_run_at = utcnow() - timedelta(seconds=1)
        t.run_at = t.next_run_at
    assert task["id"] not in await scheduler.tick()
    with session_scope() as db:
        t = db.get(Task, task["id"])
        assert t.enabled is True and t.next_run_at is not None and t.last_status == scheduler.BLOCKED

    set_own_budget(user["id"], 2 * DOLLAR)
    assert task["id"] in await scheduler.tick()
    for _ in range(100):
        with session_scope() as db:
            if db.get(Task, task["id"]).last_status == "ok":
                break
        await asyncio.sleep(0.02)
    with session_scope() as db:
        t = db.get(Task, task["id"])
        assert t.last_status == "ok" and t.enabled is False and t.next_run_at is None


async def test_budget_requests_approval_auto_approve_and_notifications(client, user, admin_client):
    await admin_client.put(
        "/api/admin/budgets",
        json={"default_budget_micros": DOLLAR, "company_cap_micros": None, "auto_approve_micros": 2 * DOLLAR},
    )
    spend(user["id"], DOLLAR)
    assert (await client.get("/api/budget/me")).json()["state"] == "blocked"

    # Under auto_approve_micros: approved at once, allowance increases, notifications sent.
    r = await client.post("/api/budget/requests", json={"amount_micros": 2 * DOLLAR, "reason": "Urgent report"})
    assert r.status_code == 200, r.text
    assert r.json()["request"]["status"] == "approved" and r.json()["request"]["auto_approved"] is True
    assert r.json()["budget"]["allowance_micros"] == 3 * DOLLAR and r.json()["budget"]["state"] == "ok"
    assert (await send(client, await new_chat(client), "hello")).final == "Echo: hello"

    # A second request exceeds the monthly auto-approve total, so it stays pending for an admin.
    r2 = await client.post("/api/budget/requests", json={"amount_micros": DOLLAR, "reason": "More work"})
    assert r2.status_code == 200 and r2.json()["request"]["status"] == "pending"
    req_id = r2.json()["request"]["id"]

    notifs = (await admin_client.get("/api/notifications")).json()
    assert notifs["unread"] >= 1 and any("asked for $1.00" in n["title"] for n in notifs["notifications"])

    queue = (await admin_client.get("/api/admin/budget-requests")).json()["requests"]
    assert any(q["id"] == req_id and q["status"] == "pending" for q in queue)
    approved = await admin_client.post(f"/api/admin/budget-requests/{req_id}/approve", json={"note": "Go ahead"})
    assert approved.status_code == 200 and approved.json()["request"]["status"] == "approved"
    # Deciding twice returns 409.
    assert (await admin_client.post(f"/api/admin/budget-requests/{req_id}/decline", json={})).status_code == 409
    assert (await client.get("/api/budget/me")).json()["allowance_micros"] == 4 * DOLLAR

    user_notifs = (await client.get("/api/notifications")).json()
    assert user_notifs["unread"] >= 1 and any("approved" in n["title"].lower() for n in user_notifs["notifications"])
    read_res = (await client.post("/api/notifications/read", json={})).json()
    assert read_res["unread"] == 0

    # Declined request leaves allowance unchanged.
    r3 = await client.post("/api/budget/requests", json={"amount_micros": 5 * DOLLAR, "reason": "Too big"})
    req3 = r3.json()["request"]["id"]
    dec = await admin_client.post(f"/api/admin/budget-requests/{req3}/decline", json={"note": "Not this month"})
    assert dec.status_code == 200 and dec.json()["request"]["status"] == "declined"
    assert (await client.get("/api/budget/me")).json()["allowance_micros"] == 4 * DOLLAR
