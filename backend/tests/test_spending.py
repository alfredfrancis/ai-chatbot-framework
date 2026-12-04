"""The spending ledger: every model call is a usage_events row with its tokens and cost (acf.usage, acf.prices)."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from langchain_openai.chat_models.base import _create_usage_metadata
from sqlalchemy import delete, inspect, select

from acf import config, models, prices, usage
from acf.db import ORG_ID, ModelPrice, Organization, UsageEvent, session_scope
from acf.llm import LLMConfig
from acf.models import LongPrice, Price
from acf.prices import Tokens, cost_micros
from tests.acp_client import acp_connect
from tests.conftest import prompt, send, use_model
from tests.fakes import fake_llm

OPUS = "anthropic:claude-opus-5-5"
HAIKU = "anthropic:claude-haiku-5-5"
FABLE = "anthropic:claude-fable-5-2"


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
    assert dropped.cache_read_tokens == 0  # nothing reported before it in this chat: all of it is input
    assert not answered.estimated and (dropped.source, answered.source) == ("chat", "chat")


async def steer(client, chat_id: int, first: str) -> None:
    """Start `first`, then send a message that restarts that call before it answers."""
    async with acp_connect(client) as acp:
        running = asyncio.create_task(prompt(acp, chat_id, first))
        await asyncio.sleep(0.5)
        await prompt(acp, chat_id, "show messages")
        await running


async def test_a_steered_call_in_a_long_cached_chat_costs_about_a_cache_read(client, user):
    chat_id = await new_chat(client)
    for i in range(3):
        await send(client, chat_id, f"cached: 30000 0 part {i} " + "padding " * 4000)
    await steer(client, chat_id, "slow: 30 one more thing")
    (dropped,) = [r for r in rows(user["id"]) if r.estimated]
    sent = dropped.input_tokens + dropped.cache_read_tokens + dropped.cache_write_tokens
    assert sent > 20_000
    p = models.PRICES[OPUS]
    cache_read_step = cost_micros(p, Tokens(cache_read=sent, output=dropped.output_tokens))
    full_input_step = cost_micros(p, Tokens(input=sent, output=dropped.output_tokens))
    assert dropped.cost_micros <= cache_read_step * 1.05
    assert dropped.cost_micros * 10 < full_input_step


async def test_a_steered_call_pays_input_only_for_what_grew_since_the_last_reported_call(client, user):
    chat_id = await new_chat(client)
    await send(client, chat_id, "hello")
    (before,) = rows(user["id"])
    await steer(client, chat_id, "slow: 30 " + "a long new message " * 2000)
    dropped = next(r for r in rows(user["id"]) if r.estimated)
    assert dropped.cache_read_tokens == before.input_tokens + before.cache_read_tokens + before.cache_write_tokens
    assert dropped.input_tokens > 5_000 and dropped.cache_write_tokens == 0


def _reported_row(user_id: int, **fields) -> None:
    row = dict(user_id=user_id, source="chat", provider="anthropic", model="claude-opus-5-5", chat_id=7)
    with session_scope() as db:
        db.add(UsageEvent(**{**row, **fields}))


async def test_an_estimate_builds_on_the_last_reported_call_of_the_same_chat_and_model(user):
    me = user["id"]
    cfg = LLMConfig("anthropic", "claude-opus-5-5", "k", "", user_id=me, chat_id=7)
    _reported_row(me, input_tokens=100, cache_read_tokens=800, cache_write_tokens=100)  # 1000 sent
    _reported_row(me, input_tokens=9000, estimated=True)  # an estimate is no basis
    _reported_row(me, input_tokens=9000, chat_id=8)  # another chat
    _reported_row(me, input_tokens=9000, model="claude-sonnet-5-5")  # another model
    await usage.record(cfg, "turn", Tokens(input=1500, output=20), estimated=True)
    assert tokens(rows(me)[-1]) == Tokens(input=500, output=20, cache_read=1000)
    await usage.record(cfg, "turn", Tokens(input=600, output=20), estimated=True)
    assert tokens(rows(me)[-1]) == Tokens(input=0, output=20, cache_read=600)
    await usage.record(replace(cfg, chat_id=9), "turn", Tokens(input=600), estimated=True)
    assert tokens(rows(me)[-1]) == Tokens(input=600)  # no reported call in that chat yet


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


@pytest.mark.parametrize("tier", ["priority", "flex"])
def test_cached_tokens_of_openai_priority_and_flex_calls_are_not_billed_as_input(tier):
    oai = {"prompt_tokens": 1000, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 600}}
    meta = _create_usage_metadata(oai, tier)  # what LangChain makes of OpenAI's usage for that service tier
    assert usage.reported(meta) == Tokens(input=400, output=7, cache_read=600)
    meta = {"input_tokens": 1000, "output_tokens": 7, "input_token_details": {f"{tier}_cache_creation": 300}}
    assert usage.reported(meta) == Tokens(input=700, output=7, cache_write=300)


async def test_stream_usage_can_be_turned_off_for_servers_that_reject_it(client, user, fake_llm_url, monkeypatch):
    monkeypatch.setattr(config.settings, "llm_stream_usage", False, raising=False)
    await use_model(client, "openai:gpt-4.1-mini", base_url=f"{fake_llm_url}/v1")
    fake_llm.REQUESTS.clear()
    await send(client, await new_chat(client), "cached: 300 50 hi")
    assert "stream_options" not in fake_llm.REQUESTS[-1]["body"]
    (r,) = rows(user["id"])
    assert r.estimated  # the server was not asked for usage, so it sent none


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
    rates = [*models.PRICES.values(), *(p.long.rates for p in models.PRICES.values() if p.long)]
    assert all(isinstance(getattr(p, k), int) for p in rates for k in ("input", "output", "cache_read", "cache_write"))


def test_haiku_costs_more_per_token_for_a_prompt_over_100k_tokens():
    haiku = models.PRICES[HAIKU]
    assert haiku.long == LongPrice(above=100_000, rates=Price(500_000, 2_500_000, 50_000, 625_000))
    at = Tokens(input=60_000, output=1000, cache_read=30_000, cache_write=10_000)  # 100,000 in the prompt
    over = Tokens(input=60_001, output=1000, cache_read=30_000, cache_write=10_000)
    base = 60_000 * 100_000 + 1000 * 500_000 + 30_000 * 10_000 + 10_000 * 125_000
    assert cost_micros(haiku, at) == (base + 500_000) // 10**6
    long = 60_001 * 500_000 + 1000 * 2_500_000 + 30_000 * 50_000 + 10_000 * 625_000
    assert cost_micros(haiku, over) == (long + 500_000) // 10**6
    assert cost_micros(models.PRICES[OPUS], over) == cost_micros(models.PRICES[OPUS], at) + 4  # no tier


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


async def test_a_billed_model_without_a_price_costs_the_dearest_price_of_its_provider(client, user):
    await use_model(client, "anthropic:claude-unpriced-1")
    await send(client, await new_chat(client), "hello")
    (r,) = rows(user["id"])
    assert r.billed and r.unpriced and r.input_tokens > 0
    assert r.cost_micros == cost_micros(models.PRICES[FABLE], tokens(r)) > 0
    assert "anthropic:claude-unpriced-1" in prices.unpriced()
    assert OPUS not in prices.unpriced()


async def test_a_model_without_a_price_on_the_users_own_key_is_flagged_and_costs_nothing(client, user):
    await use_model(client, "anthropic:claude-unpriced-1", api_key="my-own-key")
    await send(client, await new_chat(client), "hello")
    (r,) = rows(user["id"])
    assert not r.billed and r.unpriced and r.cost_micros == 0


async def test_a_priced_call_is_not_flagged_unpriced(client, user):
    await send(client, await new_chat(client), "hello")
    (r,) = rows(user["id"])
    assert not r.unpriced


def test_the_fallback_price_is_the_dearest_known_one(opus_override):
    assert prices.fallback_price("anthropic") == models.PRICES[FABLE]
    assert prices.fallback_price("openai") == models.PRICES["openai:gpt-5"]
    everyone = [*models.PRICES.values(), opus_override]
    assert prices.fallback_price("ollama") == Price(
        max(p.input for p in everyone),
        max(p.output for p in everyone),
        max(p.cache_read for p in everyone),
        max(p.cache_write for p in everyone),
    )


def test_the_company_total_has_an_index():
    with session_scope() as db:
        indexes = inspect(db.get_bind()).get_indexes("usage_events")
    assert ["org_id", "at"] in [i["column_names"] for i in indexes]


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


def test_the_company_timezone_comes_from_the_organization(acf_env):
    with session_scope() as db:
        db.get(Organization, ORG_ID).timezone = "America/New_York"
    try:
        start, _ = usage.month(datetime(2026, 12, 1, 3, 0))
        assert start == datetime(2026, 11, 1, 4, 0)
        with session_scope() as db:
            db.get(Organization, ORG_ID).timezone = "Not/AZone"
        assert usage.org_timezone() == UTC  # an unknown name falls back, it doesn't break billing
    finally:
        with session_scope() as db:
            db.get(Organization, ORG_ID).timezone = "UTC"


def _event(user_id: int, at: datetime, cost: int, billed: bool = True, org_id: int = 1) -> UsageEvent:
    row = dict(user_id=user_id, org_id=org_id, at=at, cost_micros=cost, billed=billed)
    return UsageEvent(source="chat", provider="anthropic", model="m", **row)


def test_month_spend_sums_billed_calls_inside_the_month(user):
    me, other = user["id"], user["id"] + 100_000
    with session_scope() as db:
        if db.get(Organization, 2) is None:
            db.add(Organization(id=2, name="Another company"))  # its spend must not count in this one's total
            db.flush()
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
    assert body["calls"] == len(found)
    assert body["month_start"].endswith("-01T00:00:00Z")
    assert body["models"] == [
        {
            "model": OPUS,
            "provider": "anthropic",
            "id": "claude-opus-5-5",
            "cost_micros": total,
            "calls": len(found),
            "input_tokens": sum(r.input_tokens for r in found),
            "output_tokens": sum(r.output_tokens for r in found),
            "cache_read_tokens": sum(r.cache_read_tokens for r in found),
            "cache_write_tokens": sum(r.cache_write_tokens for r in found),
        }
    ]


# ------------------------------------------------------------------ admin views & price editing


@pytest.fixture
async def owner_client(client, user):
    import time

    import httpx

    from acf.db import User
    from acf.main import create_app

    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test", timeout=120)
    email = f"spending-owner-{time.time_ns()}@example.com"
    r = await c.post("/api/auth/signup", json={"email": email, "password": "correct horse", "name": "Ada"})
    assert r.status_code == 200, r.text
    with session_scope() as db:
        db.get(User, r.json()["user"]["id"]).role = "owner"
        db.get(User, user["id"]).role = "member"
    yield c
    await c.aclose()


async def test_admin_usage_views_trend_and_csv(client, user, owner_client):
    import csv
    import io

    from acf.db import User

    # Member is blocked from admin usage endpoints.
    for path in ("/api/admin/usage", "/api/admin/usage.csv", "/api/admin/prices"):
        assert (await client.get(path)).status_code == 403

    before = (await owner_client.get("/api/admin/usage")).json()

    # Rename member with a formula-like name to test CSV injection protection.
    now = datetime.now(UTC).replace(tzinfo=None)
    prev_y, prev_m = (now.year - 1, 12) if now.month == 1 else (now.year, now.month - 1)
    prev_ym = f"{prev_y:04d}-{prev_m:02d}"
    with session_scope() as db:
        db.get(User, user["id"]).name = "=SUM(1,2)"
        # Backdate one billed event into previous month and add one current-month unpriced call.
        db.add_all(
            [
                UsageEvent(
                    org_id=ORG_ID,
                    user_id=user["id"],
                    at=datetime(prev_y, prev_m, 15, 12, 0),
                    source="chat",
                    provider="anthropic",
                    model="claude-opus-5-5",
                    input_tokens=1000,
                    output_tokens=100,
                    cost_micros=250_000,
                    billed=True,
                ),
                UsageEvent(
                    org_id=ORG_ID,
                    user_id=user["id"],
                    at=now,
                    source="chat",
                    provider="anthropic",
                    model="claude-unpriced-9",
                    input_tokens=500,
                    output_tokens=50,
                    cost_micros=100_000,
                    billed=True,
                    unpriced=True,
                ),
                UsageEvent(
                    org_id=ORG_ID,
                    user_id=user["id"],
                    at=now,
                    source="chat",
                    provider="anthropic",
                    model="claude-opus-5-5",
                    input_tokens=500,
                    output_tokens=50,
                    cost_micros=999_999,
                    billed=False,  # user's own key: never counted in admin billed totals
                ),
            ]
        )

    res = await owner_client.get("/api/admin/usage")
    assert res.status_code == 200
    body = res.json()
    assert body["total_micros"] - before["total_micros"] == 100_000
    assert body["calls"] - before["calls"] == 1
    assert body["unpriced_calls"] - before["unpriced_calls"] == 1
    assert "anthropic:claude-unpriced-9" in body["unpriced_models"]
    person = next(p for p in body["by_person"] if p["user_id"] == user["id"])
    assert person["name"] == "=SUM(1,2)" and person["cost_micros"] == 100_000
    unp_model = next(m for m in body["by_model"] if m["model"] == "anthropic:claude-unpriced-9")
    assert unp_model["unpriced"] is True and unp_model["cost_micros"] == 100_000
    assert len(body["trend"]) == 6
    assert [t["month"] for t in body["trend"][-2:]] == [prev_ym, body["month"]]
    assert body["trend"][-2]["cost_micros"] - before["trend"][-2]["cost_micros"] == 250_000
    assert body["trend"][-1]["cost_micros"] == body["total_micros"]

    # Filtering to previous month returns that month's totals.
    prev_res = await owner_client.get(f"/api/admin/usage?month={prev_ym}")
    assert prev_res.status_code == 200
    assert prev_res.json()["total_micros"] - before["trend"][-2]["cost_micros"] == 250_000
    assert any(m["model"] == OPUS for m in prev_res.json()["by_model"])

    # Invalid month returns 400.
    assert (await owner_client.get("/api/admin/usage?month=bad")).status_code == 400

    # CSV export neutralizes leading '=' formula injection and contains no chat/file content.
    csv_res = await owner_client.get("/api/admin/usage.csv")
    assert csv_res.status_code == 200
    rows_csv = list(csv.reader(io.StringIO(csv_res.text)))
    assert rows_csv[0][:4] == ["month", "kind", "name", "email_or_provider"]
    assert any(r[1] == "person" and r[2] == "'=SUM(1,2)" and r[10] == "100000" for r in rows_csv)
    assert any(r[1] == "model" and r[2] == "anthropic:claude-unpriced-9" for r in rows_csv)


async def test_admin_prices_edit_and_reset(client, user, owner_client):
    from acf.db import AdminEvent

    await use_model(client, "anthropic:claude-unpriced-2")
    await send(client, await new_chat(client), "hello")
    assert rows(user["id"])[-1].unpriced is True

    listing = await owner_client.get("/api/admin/prices")
    assert listing.status_code == 200
    by_key = {m["model"]: m for m in listing.json()["models"]}
    assert by_key["anthropic:claude-unpriced-2"]["unpriced"] is True
    assert by_key["anthropic:claude-unpriced-2"]["custom"] is False
    assert by_key[OPUS]["unpriced"] is False and by_key[OPUS]["custom"] is False

    # Set a price for the unpriced model; subsequent calls use it and are no longer flagged unpriced.
    put_res = await owner_client.put(
        "/api/admin/prices",
        json={
            "model": "anthropic:claude-unpriced-2",
            "input_micros": 100_000,
            "output_micros": 200_000,
            "cache_read_micros": 10_000,
            "cache_write_micros": 125_000,
        },
    )
    assert put_res.status_code == 200
    updated = {m["model"]: m for m in put_res.json()["models"]}["anthropic:claude-unpriced-2"]
    assert updated["unpriced"] is False and updated["custom"] is True and updated["input_micros"] == 100_000

    await send(client, await new_chat(client), "second hello")
    latest = rows(user["id"])[-1]
    assert latest.unpriced is False
    expected = cost_micros(Price(100_000, 200_000, 10_000, 125_000), tokens(latest))
    assert latest.cost_micros == expected

    # Reset removes the override cleanly and rejects resetting an unoverridden model.
    assert (await owner_client.delete("/api/admin/prices?model=anthropic:claude-unpriced-2")).status_code == 200
    assert (await owner_client.delete("/api/admin/prices?model=anthropic:claude-unpriced-2")).status_code == 404
    assert (
        await client.put(
            "/api/admin/prices",
            json={
                "model": OPUS,
                "input_micros": 1,
                "output_micros": 1,
                "cache_read_micros": 1,
                "cache_write_micros": 1,
            },
        )
    ).status_code == 403

    with session_scope() as db:
        actions = [e.action for e in db.scalars(select(AdminEvent).order_by(AdminEvent.id)).all()]
    assert actions[-2:] == ["price_changed", "price_reset"]
