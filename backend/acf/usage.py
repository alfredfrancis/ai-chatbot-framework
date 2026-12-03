"""The spending ledger: one usage_events row per model call, and what a user or the company spent in a month.

Every model call goes through `acf.llm.traced`, which calls `record` once the call ends: answered, stopped
or steered midway (a cancelled stream), or broken off after the provider started answering. A call the
provider refused outright (a bad key, an unknown model, a rate limit) costs nothing and records nothing.
Each app process writes its own rows; totals are always sums over the table, never counters in a process.

Money is integer micro-dollars. A month runs from the 1st, 00:00, in the company's timezone (`org_timezone()`)
to the next 1st. Spend counts billed rows only: calls paid with the user's own key are recorded, unbilled.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, tzinfo
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select

from acf.db import ORG_ID, Organization, UsageEvent, session_scope
from acf.prices import Tokens, cost_micros, fallback_price, price_for

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from acf.llm import LLMConfig

log = logging.getLogger("acf.usage")

Purpose = Literal["turn", "compact", "subagent", "review", "title"]  # acf.llm.traced's, also on its span
Source = Literal["chat", "subagent", "task", "review", "title", "compaction"]
SOURCES: dict[Purpose, Source] = {
    "turn": "chat",  # "task" when the chat is a run of a task
    "compact": "compaction",
    "subagent": "subagent",
    "review": "review",
    "title": "title",
}


def source(purpose: Purpose, task_id: int | None) -> Source:
    return "task" if purpose == "turn" and task_id is not None else SOURCES[purpose]


def _cached(details: dict[str, Any], kind: str) -> int:
    """A cache count of input_token_details. For OpenAI's priority and flex service tiers LangChain prefixes
    the key with the tier ("priority_cache_read"). Those tiers have prices of their own, which ACF doesn't
    know: their calls are priced at the model's standard rates."""
    return sum(int(details.get(f"{tier}{kind}") or 0) for tier in ("", "priority_", "flex_"))


def reported(usage: dict[str, Any] | None) -> Tokens | None:
    """The tokens in LangChain's usage_metadata, or None when the provider reported none. LangChain counts
    cache reads and writes inside input_tokens; Anthropic may split writes by TTL instead of cache_creation."""
    if not usage or not (usage.get("input_tokens") or usage.get("output_tokens")):
        return None
    details = usage.get("input_token_details") or {}
    read = _cached(details, "cache_read")
    write = _cached(details, "cache_creation") or int(
        (details.get("ephemeral_5m_input_tokens") or 0) + (details.get("ephemeral_1h_input_tokens") or 0)
    )
    total_in = int(usage.get("input_tokens") or 0)
    return Tokens(max(total_in - read - write, 0), int(usage.get("output_tokens") or 0), read, write)


def _from_cache(db: Session, cfg: LLMConfig, estimate: Tokens) -> Tokens:
    """An estimated call's prompt, split as the provider would have: what the chat's last reported call of the
    same model sent is read from the cache, and only what came after it is new input. Without such a call
    it is all input. (Providers report usage at the end of a stream, so a call stopped, steered or cut off
    has none, and it still sent its whole prompt.)"""
    if cfg.chat_id is None:
        return estimate
    sent = db.scalar(
        select(UsageEvent.input_tokens + UsageEvent.cache_read_tokens + UsageEvent.cache_write_tokens)
        .where(
            UsageEvent.user_id == cfg.user_id,
            UsageEvent.chat_id == cfg.chat_id,
            UsageEvent.provider == cfg.provider,
            UsageEvent.model == cfg.model,
            UsageEvent.estimated.is_(False),
        )
        .order_by(UsageEvent.id.desc())
        .limit(1)
    )
    if sent is None:
        return estimate
    prompt = estimate.prompt
    return Tokens(input=max(prompt - sent, 0), output=estimate.output, cache_read=min(prompt, sent))


def _insert(cfg: LLMConfig, purpose: Purpose, tokens: Tokens, estimated: bool) -> None:
    price = price_for(f"{cfg.provider}:{cfg.model}")
    unpriced = price is None
    if unpriced and cfg.billed:
        price = fallback_price(cfg.provider)
    with session_scope() as db:
        if estimated:
            tokens = _from_cache(db, cfg, tokens)
        db.add(
            UsageEvent(
                user_id=cfg.user_id,
                source=source(purpose, cfg.task_id),
                chat_id=cfg.chat_id,
                task_id=cfg.task_id,
                provider=cfg.provider,
                model=cfg.model,
                input_tokens=tokens.input,
                output_tokens=tokens.output,
                cache_read_tokens=tokens.cache_read,
                cache_write_tokens=tokens.cache_write,
                cost_micros=cost_micros(price, tokens),
                estimated=estimated,
                billed=cfg.billed,
                unpriced=unpriced,
            )
        )


async def record(cfg: LLMConfig, purpose: Purpose, tokens: Tokens, estimated: bool) -> None:
    """Add one call to the ledger, off the event loop. A failure is logged: it never breaks the call."""
    try:
        await asyncio.to_thread(_insert, cfg, purpose, tokens, estimated)
    except Exception:  # noqa: BLE001 - the ledger must never break a chat
        log.exception("could not record the usage of a %s call", purpose)


# ------------------------------------------------------------------ months


def org_timezone() -> tzinfo:
    """The company's timezone (organizations.timezone, an IANA name), which months are counted in. UTC when
    it is unset or not a timezone this system knows."""
    with session_scope() as db:
        name = db.scalar(select(Organization.timezone).where(Organization.id == ORG_ID))
    try:
        return ZoneInfo(name) if name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("organization timezone %r is unknown; counting months in UTC", name)
        return UTC


def month(now: datetime) -> tuple[datetime, datetime]:
    """The month `now` falls in, as naive UTC bounds [start, end) like the ledger's `at`. A naive `now` is UTC."""
    tz = org_timezone()
    local = (now if now.tzinfo else now.replace(tzinfo=UTC)).astimezone(tz)
    start = datetime(local.year, local.month, 1, tzinfo=tz)
    end = datetime(local.year + local.month // 12, local.month % 12 + 1, 1, tzinfo=tz)
    return start.astimezone(UTC).replace(tzinfo=None), end.astimezone(UTC).replace(tzinfo=None)


def _billed_in(now: datetime):
    start, end = month(now)
    return UsageEvent.billed.is_(True), UsageEvent.at >= start, UsageEvent.at < end


def month_spend(user_id: int, now: datetime) -> int:
    """What the user spent in the month of `now`, in micro-dollars (billed calls only)."""
    with session_scope() as db:
        q = select(func.coalesce(func.sum(UsageEvent.cost_micros), 0))
        return int(db.scalar(q.where(UsageEvent.user_id == user_id, *_billed_in(now))))


def month_spend_by_user(user_ids: list[int], now: datetime) -> dict[int, int]:
    """What each of these users spent in the month of `now`, in micro-dollars (billed calls only), in one query."""
    if not user_ids:
        return {}
    with session_scope() as db:
        q = select(UsageEvent.user_id, func.sum(UsageEvent.cost_micros)).where(
            UsageEvent.user_id.in_(user_ids), *_billed_in(now)
        )
        found = {u: int(c) for u, c in db.execute(q.group_by(UsageEvent.user_id))}
    return {u: found.get(u, 0) for u in user_ids}


def org_month_spend(now: datetime, org_id: int = 1) -> int:
    """What the company spent in the month of `now`, in micro-dollars (billed calls only)."""
    with session_scope() as db:
        q = select(func.coalesce(func.sum(UsageEvent.cost_micros), 0))
        return int(db.scalar(q.where(UsageEvent.org_id == org_id, *_billed_in(now))))


def month_breakdown(user_id: int, now: datetime) -> dict[str, Any]:
    """The user's billed spend in the month of `now`: in all, by source and by model ("provider:model")."""
    start, end = month(now)
    cost = func.sum(UsageEvent.cost_micros)
    mine = (UsageEvent.user_id == user_id, *_billed_in(now))
    with session_scope() as db:
        by_source = db.execute(select(UsageEvent.source, cost).where(*mine).group_by(UsageEvent.source)).all()
        by_model = db.execute(
            select(UsageEvent.provider, UsageEvent.model, cost)
            .where(*mine)
            .group_by(UsageEvent.provider, UsageEvent.model)
        ).all()
    return {
        "month_start": start.isoformat() + "Z",
        "month_end": end.isoformat() + "Z",
        "total_micros": sum(int(c) for _, c in by_source),
        "by_source": {s: int(c) for s, c in by_source},
        "by_model": {f"{p}:{m}": int(c) for p, m, c in by_model},
    }
