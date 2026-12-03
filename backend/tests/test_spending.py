"""The spending ledger: every model call is a usage_events row with its tokens and cost (acf.usage, acf.prices)."""

import asyncio
import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, select

from acf import config, models, prices, usage
from acf.db import ModelPrice, UsageEvent, session_scope
from acf.models import Price
from acf.prices import Tokens, cost_micros
from tests.acp_client import acp_connect
from tests.conftest import prompt, send, use_model
from tests.fakes import fake_llm

OPUS = "anthropic:claude-opus-5-5"


async def new_chat(client) -> int:
    return (await client.post("/api/chats", json={})).json()["id"]


def rows(user_id: int) -> list[UsageEvent]:
    with session_scope() as db:
        found = db.scalars(select(UsageEvent).where(UsageEvent.user_id == user_id).order_by(UsageEvent.id)).all()
        db.expunge_all()
        return list(found)


async def rows_soon(user_id: int, n: int) -> list[UsageEvent]:
    """The user's rows once there are `n` (a stopped call records from its own task, just after the stop)."""
    for _ in range(100):
        found = rows(user_id)
        if len(found) >= n:
            return found
        await asyncio.sleep(0.05)
    return rows(user_id)


def tokens(r: UsageEvent) -> Tokens:
    return Tokens(r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_write_tokens)


def sources(found: list[UsageEvent]) -> list[str]:
    return [r.source for r in found]


# ------------------------------------------------------------------ recording


async def test_each_chat_model_call_is_one_row(client, user):
    chat_id = await new_chat(client)
    await send(client, chat_id, "run: echo hi")  # a tool call, then the answer: two calls
    found = rows(user["id"])
    assert sources(found) == ["chat", "chat"]
    for r in found:
        assert (r.chat_id, r.task_id, r.org_id) == (chat_id, None, 1)
        assert (r.provider, r.model) == ("anthropic", "claude-opus-5-5")
        assert r.billed and not r.estimated and r.input_tokens > 0 and r.output_tokens == 10
        assert r.cost_micros == cost_micros(models.PRICES[OPUS], tokens(r)) > 0


async def test_anthropic_cache_tokens_are_counted_apart_from_input(client, user):
    fake_llm.REQUESTS.clear()
    await send(client, await new_chat(client), "cached: 300 50 hi")
    (r,) = rows(user["id"])
    sent = fake_llm.input_tokens(fake_llm.REQUESTS[-1]["body"])  # what the fake reports as plain input
    assert (r.input_tokens, r.output_tokens, r.cache_read_tokens, r.cache_write_tokens) == (sent, 10, 300, 50)
    p = models.PRICES[OPUS]
    exact = sent * p.input + 10 * p.output + 300 * p.cache_read + 50 * p.cache_write
    assert r.cost_micros == (exact + 500_000) // 1_000_000


async def test_openai_compatible_stream_reports_usage_and_cache(client, user, fake_llm_url):
    await use_model(client, "openai:gpt-4.1-mini", base_url=f"{fake_llm_url}/v1")
    await send(client, await new_chat(client), "cached: 300 50 hi")
    (r,) = rows(user["id"])
    assert not r.estimated and (r.output_tokens, r.cache_read_tokens, r.cache_write_tokens) == (10, 300, 50)
    assert r.cost_micros == cost_micros(models.PRICES["openai:gpt-4.1-mini"], tokens(r))


async def test_a_call_without_reported_usage_is_estimated(client, user, fake_llm_url):
    await use_model(client, "openai:gpt-4.1-mini", base_url=f"{fake_llm_url}/v1")  # the fake reports no usage
    await send(client, await new_chat(client), "hello " * 40)
    (r,) = rows(user["id"])
    assert r.estimated and r.input_tokens > 60 and r.output_tokens > 0
    assert r.cache_read_tokens == r.cache_write_tokens == 0


async def test_the_users_own_key_is_recorded_unbilled(client, user):
    r = await client.put("/api/settings/providers/anthropic", json={"base_url": "", "api_key": "my-own-key"})
    assert r.status_code == 200, r.text
    await send(client, await new_chat(client), "hello")
    (row,) = rows(user["id"])
    assert not row.billed and row.cost_micros > 0
    assert usage.month_spend(user["id"], datetime.now(UTC)) == 0


async def test_a_sub_agent_call_counts_for_the_chat_that_started_it(client, user):
    chat_id = await new_chat(client)
    args = {"description": "Job", "prompt": "hello"}
    await send(client, chat_id, f"tool: agent {json.dumps(args)}")
    found = rows(user["id"])
    assert sources(found) == ["chat", "subagent", "chat"]
    assert {r.chat_id for r in found} == {chat_id}


async def test_a_task_run_records_task_rows(client, user):
    task = (await client.post("/api/tasks", json={"name": "Calc", "prompt": "hi", "schedule": "0 * * * *"})).json()
    chat_id = (await client.post(f"/api/tasks/{task['id']}/run")).json()["chat_id"]
    found = await rows_soon(user["id"], 1)
    assert [(r.source, r.task_id, r.chat_id) for r in found] == [("task", task["id"], chat_id)]


async def test_a_review_records_review_rows(client, user, monkeypatch):
    from acf.agent import review

    monkeypatch.setattr(config.settings, "review_interval", 1)
    chat_id = await new_chat(client)
    await send(client, chat_id, "hello")
    await review.wait(user["id"])
    found = rows(user["id"])
    assert sources(found) == ["chat", "review"]
    assert found[1].chat_id == chat_id


async def test_a_title_records_a_title_row(client, user, monkeypatch):
    from acf.agent import titles

    monkeypatch.setattr(config.settings, "auto_titles", True)
    chat_id = await new_chat(client)
    await send(client, chat_id, "please summarise the sales sheet")
    await titles.wait(chat_id)
    assert [(r.source, r.chat_id) for r in rows(user["id"])] == [("chat", chat_id), ("title", chat_id)]


async def test_compaction_records_a_compaction_row(client, user, monkeypatch):
    chat_id = await new_chat(client)
    for i in range(3):
        await send(client, chat_id, f"message number {i} " + "padding " * 60)
    monkeypatch.setattr(config.settings, "compact_tokens", 200)
    monkeypatch.setattr(config.settings, "compact_keep_tokens", 1)
    await send(client, chat_id, "show messages")
    assert sources(rows(user["id"])) == ["chat"] * 3 + ["compaction", "chat"]


async def test_a_stopped_stream_still_records_once(client, user):
    chat_id = await new_chat(client)
    async with acp_connect(client) as acp:
        running = asyncio.create_task(prompt(acp, chat_id, "typing: one two three four five six seven eight"))
        await acp.wait_for(lambda n: len(acp.updates(str(chat_id))) >= 3)
        await acp.notify("session/cancel", {"sessionId": str(chat_id)})
        assert (await asyncio.wait_for(running, 10)).stop_reason == "cancelled"
    (r,) = await rows_soon(user["id"], 1)
    await asyncio.sleep(0.3)
    assert len(rows(user["id"])) == 1
    # LangChain gives Anthropic's counts only at the end of the stream: these are estimates.
    assert r.estimated and r.input_tokens > 0 and r.output_tokens > 0 and r.cost_micros > 0


async def test_a_call_dropped_by_steering_before_it_answered_still_records(client, user):
    chat_id = await new_chat(client)
    async with acp_connect(client) as acp:
        first = asyncio.create_task(prompt(acp, chat_id, "slow: 30 first thought"))
        await asyncio.sleep(0.5)
        await prompt(acp, chat_id, "show messages")  # restarts the call with this message added
        await first
    dropped, answered = rows(user["id"])
    assert dropped.estimated and dropped.output_tokens == 0 and dropped.input_tokens > 0
    assert not answered.estimated and (dropped.source, answered.source) == ("chat", "chat")


async def test_a_call_the_provider_refuses_records_nothing(client, user):
    await use_model(client, "anthropic:missing-model")
    turn = await send(client, await new_chat(client), "hello")
    assert "404" in turn.error and rows(user["id"]) == []


async def test_a_failing_ledger_write_does_not_break_the_turn(client, user, monkeypatch):
    def broken(*_):
        raise RuntimeError("database is down")

    monkeypatch.setattr(usage, "_insert", broken)
    turn = await send(client, await new_chat(client), "hello")
    assert turn.final == "Echo: hello" and rows(user["id"]) == []


def test_reported_tokens_split_out_the_cache():
    meta = {
        "input_tokens": 1000,
        "output_tokens": 7,
        "input_token_details": {"cache_read": 600, "cache_creation": 0, "ephemeral_5m_input_tokens": 300},
    }
    assert usage.reported(meta) == Tokens(input=100, output=7, cache_read=600, cache_write=300)
    assert usage.reported({"input_tokens": 0, "output_tokens": 0}) is None and usage.reported(None) is None


# ------------------------------------------------------------------ prices


def test_cost_is_whole_micro_dollars_rounded_half_up_once_per_call():
    p = Price(input=400_000, output=400_000, cache_read=0, cache_write=0)  # $0.40 per million tokens
    assert cost_micros(p, Tokens(input=1)) == 0  # 0.4 micro-dollars
    assert cost_micros(p, Tokens(input=1, output=1)) == 1  # 0.8 for the call, not 0 + 0
    assert cost_micros(Price(500_000, 0, 0, 0), Tokens(input=1)) == 1  # 0.5 rounds up
    assert cost_micros(Price(499_999, 0, 0, 0), Tokens(input=1)) == 0
    assert cost_micros(Price(1_500_000, 0, 0, 0), Tokens(input=1)) == 2
    big = Tokens(input=1_000_000, output=1_000_000, cache_read=1_000_000, cache_write=1_000_000)
    assert cost_micros(models.PRICES[OPUS], big) == 4_000_000 + 20_000_000 + 200_000 + 5_000_000
    assert cost_micros(None, big) == 0
    assert isinstance(cost_micros(models.PRICES[OPUS], Tokens(input=123_457)), int)


def test_every_built_in_model_has_a_price():
    assert {m.key for m in models.BUILTIN} <= set(models.PRICES)
    assert all(isinstance(v, int) for p in models.PRICES.values() for v in vars(p).values())


@pytest.fixture
def opus_override():
    with session_scope() as db:
        db.add(ModelPrice(model=OPUS, input_micros=1, output_micros=2, cache_read_micros=3, cache_write_micros=4))
    yield Price(1, 2, 3, 4)
    with session_scope() as db:
        db.execute(delete(ModelPrice).where(ModelPrice.model == OPUS))


async def test_an_admins_price_beats_the_default(client, user, opus_override):
    assert prices.price_for(OPUS) == opus_override
    await send(client, await new_chat(client), "hello")
    (r,) = rows(user["id"])
    assert r.cost_micros == cost_micros(opus_override, tokens(r)) < cost_micros(models.PRICES[OPUS], tokens(r))


async def test_a_model_without_a_price_costs_nothing_and_is_listed(client, user):
    await use_model(client, "anthropic:claude-unpriced-1")
    await send(client, await new_chat(client), "hello")
    (r,) = rows(user["id"])
    assert r.cost_micros == 0 and r.input_tokens > 0
    assert "anthropic:claude-unpriced-1" in prices.unpriced()
    assert OPUS not in prices.unpriced()


# ------------------------------------------------------------------ months


def test_a_month_runs_from_the_first_to_the_next_first():
    assert usage.month(datetime(2026, 12, 31, 23, 59, 59)) == (datetime(2026, 12, 1), datetime(2027, 1, 1))
    assert usage.month(datetime(2026, 1, 1)) == (datetime(2026, 1, 1), datetime(2026, 2, 1))
    aware = datetime(2026, 3, 1, 0, 30, tzinfo=ZoneInfo("Europe/Paris"))  # still February in UTC
    assert usage.month(aware) == (datetime(2026, 2, 1), datetime(2026, 3, 1))


def test_months_follow_the_company_timezone(monkeypatch):
    monkeypatch.setattr(usage, "org_timezone", lambda: ZoneInfo("America/New_York"))
    # 03:00 UTC on 1 December is still 30 November in New York; DST ended on 1 November.
    start, end = usage.month(datetime(2026, 12, 1, 3, 0))
    assert (start, end) == (datetime(2026, 11, 1, 4, 0), datetime(2026, 12, 1, 5, 0))


def _event(user_id: int, at: datetime, cost: int, billed: bool = True, org_id: int = 1) -> UsageEvent:
    row = dict(user_id=user_id, org_id=org_id, at=at, cost_micros=cost, billed=billed)
    return UsageEvent(source="chat", provider="anthropic", model="m", **row)


def test_month_spend_sums_billed_calls_inside_the_month(user):
    me, other = user["id"], user["id"] + 100_000
    with session_scope() as db:
        db.add_all(
            [
                _event(me, datetime(2001, 1, 31, 23, 59, 59), 1),  # the month before
                _event(me, datetime(2001, 2, 1), 10),  # the first instant counts
                _event(me, datetime(2001, 2, 28, 23, 59, 59), 20),
                _event(me, datetime(2001, 2, 15), 40, billed=False),  # the user's own key
                _event(other, datetime(2001, 2, 15), 80),
                _event(other, datetime(2001, 2, 15), 160, org_id=2),
                _event(me, datetime(2001, 3, 1), 320),  # the next month starts
            ]
        )
    feb = datetime(2001, 2, 10, tzinfo=UTC)
    assert usage.month_spend(me, feb) == 30
    assert usage.org_month_spend(feb) == 30 + 80
    assert usage.month_spend(me, datetime(2001, 3, 1)) == 320


async def test_my_usage_this_month_by_source_and_model(client, user):
    chat_id = await new_chat(client)
    await send(client, chat_id, f"tool: agent {json.dumps({'description': 'Job', 'prompt': 'hello'})}")
    found = rows(user["id"])
    body = (await client.get("/api/usage/me")).json()
    total = sum(r.cost_micros for r in found)
    assert body["total_micros"] == total > 0
    assert body["by_source"] == {
        "chat": sum(r.cost_micros for r in found if r.source == "chat"),
        "subagent": sum(r.cost_micros for r in found if r.source == "subagent"),
    }
    assert body["by_model"] == {OPUS: total}
    assert body["month_start"].endswith("-01T00:00:00Z")
