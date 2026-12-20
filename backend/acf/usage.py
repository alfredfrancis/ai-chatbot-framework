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
import csv
import io
import logging
import re
from datetime import UTC, datetime, tzinfo
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from acf import prices
from acf.db import ORG_ID, Organization, SpendMonth, UsageEvent, User, session_scope, utcnow
from acf.prices import Tokens, cost_micros, fallback_price, price_for

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from acf.llm import LLMConfig

log = logging.getLogger("acf.usage")

# acf.llm.traced's, also on its span; "decision" is acf.decisions
Purpose = Literal["turn", "compact", "subagent", "review", "title", "home", "decision"]
Source = Literal["chat", "subagent", "task", "review", "title", "compaction", "home", "decision"]
SOURCES: dict[Purpose, Source] = {
    "turn": "chat",  # "task" when the chat is a run of a task
    "compact": "compaction",
    "subagent": "subagent",
    "review": "review",
    "title": "title",
    "home": "home",
    "decision": "decision",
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
    cost = cost_micros(price, tokens)
    now = utcnow()
    with session_scope() as db:
        if estimated:
            tokens = _from_cache(db, cfg, tokens)
            cost = cost_micros(price, tokens)
        event = UsageEvent(
            user_id=cfg.user_id,
            at=now,
            source=source(purpose, cfg.task_id),
            chat_id=cfg.chat_id,
            task_id=cfg.task_id,
            provider=cfg.provider,
            model=cfg.model,
            input_tokens=tokens.input,
            output_tokens=tokens.output,
            cache_read_tokens=tokens.cache_read,
            cache_write_tokens=tokens.cache_write,
            cost_micros=cost,
            estimated=estimated,
            billed=cfg.billed,
            unpriced=unpriced,
        )
        db.add(event)
        if cfg.billed and cfg.user_id is not None and cost:
            tz_name = db.scalar(select(Organization.timezone).where(Organization.id == ORG_ID))
            month_key, _, _ = month_window(now, tz_from_name(tz_name))
            upsert_spend_month(db, ORG_ID, cfg.user_id, month_key, cost)


def record_event(db: Session, event: UsageEvent, tz: tzinfo | None = None) -> None:
    """Persist one ledger row and, when billed, update `spend_months` in the same transaction.
    During a rolling deploy from the release before `spend_months`, pods on the old release write
    `usage_events` only; once all pods are updated every billed call updates both."""
    db.add(event)
    if not event.billed or not event.cost_micros or event.user_id is None:
        return
    org_id = event.org_id or ORG_ID
    if tz is None:
        tz_name = db.scalar(select(Organization.timezone).where(Organization.id == org_id))
        tz = tz_from_name(tz_name)
    month_key, _, _ = month_window(event.at or utcnow(), tz)
    upsert_spend_month(db, org_id, event.user_id, month_key, event.cost_micros)


def upsert_spend_month(db: Session, org_id: int, user_id: int, month_key: str, delta_micros: int) -> None:
    """Add `delta_micros` to (user_id, month_key) in spend_months in one atomic upsert."""
    if not delta_micros:
        return
    dialect = db.get_bind().dialect.name
    ins = pg_insert if dialect == "postgresql" else sqlite_insert
    stmt = ins(SpendMonth).values(org_id=org_id, user_id=user_id, month=month_key, cost_micros=delta_micros)
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "month"],
        set_={"cost_micros": SpendMonth.cost_micros + stmt.excluded.cost_micros},
    )
    db.execute(stmt)


def rebuild_spend_months(db: Session, org_id: int = ORG_ID) -> None:
    """Recompute spend_months for `org_id` from usage_events in its current timezone."""
    tz_name = db.scalar(select(Organization.timezone).where(Organization.id == org_id))
    tz = tz_from_name(tz_name)
    db.execute(delete(SpendMonth).where(SpendMonth.org_id == org_id))
    rows = db.execute(
        select(UsageEvent.user_id, UsageEvent.at, UsageEvent.cost_micros).where(
            UsageEvent.org_id == org_id, UsageEvent.billed.is_(True)
        )
    ).all()
    totals: dict[tuple[int, str], int] = {}
    for uid, at, cost in rows:
        key, _, _ = month_window(at, tz)
        totals[(uid, key)] = totals.get((uid, key), 0) + int(cost or 0)
    for (uid, key), total in totals.items():
        if total:
            upsert_spend_month(db, org_id, uid, key, total)


async def record(cfg: LLMConfig, purpose: Purpose, tokens: Tokens, estimated: bool) -> None:
    """Add one call to the ledger, off the event loop. A failure is logged: it never breaks the call."""
    try:
        await asyncio.to_thread(_insert, cfg, purpose, tokens, estimated)
    except Exception:  # noqa: BLE001 - the ledger must never break a chat
        log.exception("could not record the usage of a %s call", purpose)


# ------------------------------------------------------------------ months


def tz_from_name(name: str | None) -> tzinfo:
    """Resolve an IANA timezone name, falling back to UTC when unset or unknown."""
    try:
        return ZoneInfo(name) if name else UTC
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("organization timezone %r is unknown; counting months in UTC", name)
        return UTC


def org_timezone() -> tzinfo:
    """The company's timezone (organizations.timezone, an IANA name), which months are counted in. UTC when
    it is unset or not a timezone this system knows."""
    with session_scope() as db:
        name = db.scalar(select(Organization.timezone).where(Organization.id == ORG_ID))
    return tz_from_name(name)


def _ym_window(year: int, month_num: int, tz: tzinfo) -> tuple[str, datetime, datetime]:
    start = datetime(year, month_num, 1, tzinfo=tz)
    end = datetime(year + month_num // 12, month_num % 12 + 1, 1, tzinfo=tz)
    return (
        f"{year:04d}-{month_num:02d}",
        start.astimezone(UTC).replace(tzinfo=None),
        end.astimezone(UTC).replace(tzinfo=None),
    )


def month_window(now: datetime, tz: tzinfo) -> tuple[str, datetime, datetime]:
    """('YYYY-MM' in `tz`, naive UTC start, naive UTC end) for the month containing `now`."""
    local = (now if now.tzinfo else now.replace(tzinfo=UTC)).astimezone(tz)
    return _ym_window(local.year, local.month, tz)


def parse_month(month_str: str | None, tz: tzinfo, now: datetime) -> tuple[str, datetime, datetime]:
    """Parse 'YYYY-MM' in `tz` or default to the current month."""
    if not month_str:
        return month_window(now, tz)
    m = _MONTH_RE.fullmatch(month_str.strip())
    if m is None:
        raise ValueError("Month must be YYYY-MM.")
    return _ym_window(int(m.group(1)), int(m.group(2)), tz)


def _prev_ym(year: int, month_num: int, steps_back: int) -> tuple[int, int]:
    total = year * 12 + (month_num - 1) - steps_back
    return total // 12, total % 12 + 1


def month(now: datetime) -> tuple[datetime, datetime]:
    """The month `now` falls in, as naive UTC bounds [start, end) like the ledger's `at`. A naive `now` is UTC."""
    _, start, end = month_window(now, org_timezone())
    return start, end


def _billed_in(now: datetime):
    start, end = month(now)
    return UsageEvent.billed.is_(True), UsageEvent.at >= start, UsageEvent.at < end


def rollup_user_spend(db: Session, user_id: int, month_key: str) -> int:
    """Fast monthly billed spend from spend_months for a single user."""
    val = db.scalar(select(SpendMonth.cost_micros).where(SpendMonth.user_id == user_id, SpendMonth.month == month_key))
    return int(val or 0)


def rollup_spend_by_user(db: Session, user_ids: list[int], month_key: str) -> dict[int, int]:
    """Fast monthly billed spend from spend_months for a list of users, in one query."""
    if not user_ids:
        return {}
    rows = db.execute(
        select(SpendMonth.user_id, SpendMonth.cost_micros).where(
            SpendMonth.user_id.in_(user_ids), SpendMonth.month == month_key
        )
    ).all()
    found = {u: int(c) for u, c in rows}
    return {u: found.get(u, 0) for u in user_ids}


def rollup_org_spend(db: Session, month_key: str, org_id: int = ORG_ID) -> int:
    """Fast company monthly billed spend from spend_months."""
    val = db.scalar(
        select(func.coalesce(func.sum(SpendMonth.cost_micros), 0)).where(
            SpendMonth.org_id == org_id, SpendMonth.month == month_key
        )
    )
    return int(val or 0)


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


def month_breakdown(user_id: int, now: datetime, month_str: str | None = None) -> dict[str, Any]:
    """The user's billed spend in the chosen month (default: month of `now`): total, calls, by source, and by model."""
    with session_scope() as db:
        org = db.get(Organization, ORG_ID)
        tz = tz_from_name(org.timezone if org else "UTC")
        month_key, start, end = parse_month(month_str, tz, now)
        cost = func.sum(UsageEvent.cost_micros)
        mine = (UsageEvent.user_id == user_id, UsageEvent.billed.is_(True), UsageEvent.at >= start, UsageEvent.at < end)
        by_source = db.execute(select(UsageEvent.source, cost).where(*mine).group_by(UsageEvent.source)).all()
        by_model_rows = db.execute(
            select(
                UsageEvent.provider,
                UsageEvent.model,
                cost,
                func.count(UsageEvent.id),
                func.sum(UsageEvent.input_tokens),
                func.sum(UsageEvent.output_tokens),
                func.sum(UsageEvent.cache_read_tokens),
                func.sum(UsageEvent.cache_write_tokens),
            )
            .where(*mine)
            .group_by(UsageEvent.provider, UsageEvent.model)
        ).all()
    models_list = [
        {
            "model": f"{p}:{m}",
            "provider": p,
            "id": m,
            "cost_micros": int(c or 0),
            "calls": int(cnt or 0),
            "input_tokens": int(inp or 0),
            "output_tokens": int(out or 0),
            "cache_read_tokens": int(cr or 0),
            "cache_write_tokens": int(cw or 0),
        }
        for p, m, c, cnt, inp, out, cr, cw in by_model_rows
    ]
    models_list.sort(key=lambda x: (-x["cost_micros"], x["model"]))
    return {
        "month": month_key,
        "month_start": start.isoformat() + "Z",
        "month_end": end.isoformat() + "Z",
        "total_micros": sum(int(c or 0) for _, c in by_source),
        "calls": sum(m["calls"] for m in models_list),
        "by_source": {s: int(c or 0) for s, c in by_source},
        "by_model": {m["model"]: m["cost_micros"] for m in models_list},
        "models": models_list,
    }


def admin_usage(db: Session, month_str: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Company-wide billed usage for one month (by person, by model, by source) plus a 6-month trend."""
    now = now or utcnow()
    org = db.get(Organization, ORG_ID)
    tz_name = org.timezone if org else "UTC"
    tz = tz_from_name(tz_name)
    month_key, start, end = parse_month(month_str, tz, now)
    year, month_num = int(month_key[:4]), int(month_key[5:7])
    window = (UsageEvent.org_id == ORG_ID, UsageEvent.billed.is_(True), UsageEvent.at >= start, UsageEvent.at < end)

    by_person_rows = db.execute(
        select(
            UsageEvent.user_id,
            func.sum(UsageEvent.cost_micros),
            func.count(UsageEvent.id),
            func.sum(UsageEvent.input_tokens),
            func.sum(UsageEvent.output_tokens),
            func.sum(UsageEvent.cache_read_tokens),
            func.sum(UsageEvent.cache_write_tokens),
        )
        .where(*window)
        .group_by(UsageEvent.user_id)
    ).all()
    uids = [u for u, *_ in by_person_rows]
    users_by_id = {u.id: u for u in db.scalars(select(User).where(User.id.in_(uids)))} if uids else {}

    by_person = []
    for uid, c, cnt, inp, out, cr, cw in by_person_rows:
        u = users_by_id.get(uid)
        by_person.append(
            {
                "user_id": uid,
                "name": u.name if u and u.name else (u.email if u else f"Deleted account #{uid}"),
                "email": u.email if u else "",
                "role": u.role if u else "member",
                "status": ("deactivated" if u.disabled_at else "active") if u else "deleted",
                "cost_micros": int(c or 0),
                "calls": int(cnt or 0),
                "input_tokens": int(inp or 0),
                "output_tokens": int(out or 0),
                "cache_read_tokens": int(cr or 0),
                "cache_write_tokens": int(cw or 0),
            }
        )
    by_person.sort(key=lambda x: (-x["cost_micros"], x["email"] or str(x["user_id"])))

    by_model_rows = db.execute(
        select(
            UsageEvent.provider,
            UsageEvent.model,
            func.sum(UsageEvent.cost_micros),
            func.count(UsageEvent.id),
            func.sum(UsageEvent.input_tokens),
            func.sum(UsageEvent.output_tokens),
            func.sum(UsageEvent.cache_read_tokens),
            func.sum(UsageEvent.cache_write_tokens),
            func.sum(case((UsageEvent.unpriced.is_(True), 1), else_=0)),
        )
        .where(*window)
        .group_by(UsageEvent.provider, UsageEvent.model)
    ).all()
    unpriced_set = set(prices.unpriced())
    by_model = []
    for p, m, c, cnt, inp, out, cr, cw, unp_cnt in by_model_rows:
        key = f"{p}:{m}"
        by_model.append(
            {
                "model": key,
                "provider": p,
                "id": m,
                "cost_micros": int(c or 0),
                "calls": int(cnt or 0),
                "input_tokens": int(inp or 0),
                "output_tokens": int(out or 0),
                "cache_read_tokens": int(cr or 0),
                "cache_write_tokens": int(cw or 0),
                "unpriced_calls": int(unp_cnt or 0),
                "unpriced": key in unpriced_set,
            }
        )
    by_model.sort(key=lambda x: (-x["cost_micros"], x["model"]))

    by_source = {
        s: int(c or 0)
        for s, c in db.execute(
            select(UsageEvent.source, func.sum(UsageEvent.cost_micros)).where(*window).group_by(UsageEvent.source)
        )
    }

    unpriced_calls = int(
        db.scalar(
            select(func.count(UsageEvent.id)).where(
                UsageEvent.org_id == ORG_ID,
                UsageEvent.at >= start,
                UsageEvent.at < end,
                UsageEvent.unpriced.is_(True),
            )
        )
        or 0
    )

    # 6-month trend ending at the selected month (or current month if inspecting an older month? Let's anchor
    # on current month if selected month is in the last 6 months so the dropdown stays consistent, else selected).
    cur_key, _, _ = month_window(now, tz)
    cur_y, cur_m = int(cur_key[:4]), int(cur_key[5:7])
    recent_keys = {_prev_ym(cur_y, cur_m, i) for i in range(6)}
    anchor_y, anchor_m = (cur_y, cur_m) if (year, month_num) in recent_keys else (year, month_num)
    trend = []
    for back in range(5, -1, -1):
        ty, tm = _prev_ym(anchor_y, anchor_m, back)
        tkey, tstart, tend = _ym_window(ty, tm, tz)
        tc, tcnt = db.execute(
            select(func.coalesce(func.sum(UsageEvent.cost_micros), 0), func.count(UsageEvent.id)).where(
                UsageEvent.org_id == ORG_ID,
                UsageEvent.billed.is_(True),
                UsageEvent.at >= tstart,
                UsageEvent.at < tend,
            )
        ).one()
        trend.append({"month": tkey, "cost_micros": int(tc or 0), "calls": int(tcnt or 0)})

    return {
        "month": month_key,
        "month_start": start.isoformat() + "Z",
        "month_end": end.isoformat() + "Z",
        "timezone": tz_name,
        "total_micros": sum(p["cost_micros"] for p in by_person),
        "calls": sum(p["calls"] for p in by_person),
        "unpriced_calls": unpriced_calls,
        "unpriced_models": sorted(unpriced_set),
        "by_person": by_person,
        "by_model": by_model,
        "by_source": by_source,
        "trend": trend,
    }


def admin_usage_csv(db: Session, month_str: str | None = None, now: datetime | None = None) -> str:
    """Export one month's billed usage by person and model as CSV (spreadsheet formula-safe, metadata only)."""
    from acf.admin import _cell

    report = admin_usage(db, month_str, now)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(
        [
            "month",
            "kind",
            "name",
            "email_or_provider",
            "calls",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "cost_usd",
            "cost_micros",
        ]
    )
    for row in report["by_person"]:
        w.writerow(
            [
                _cell(x)
                for x in (
                    report["month"],
                    "person",
                    row["name"],
                    row["email"],
                    row["calls"],
                    row["input_tokens"],
                    row["output_tokens"],
                    row["cache_read_tokens"],
                    row["cache_write_tokens"],
                    f"{row['cost_micros'] / 1_000_000:.6f}",
                    row["cost_micros"],
                )
            ]
        )
    for row in report["by_model"]:
        w.writerow(
            [
                _cell(x)
                for x in (
                    report["month"],
                    "model",
                    row["model"],
                    row["provider"],
                    row["calls"],
                    row["input_tokens"],
                    row["output_tokens"],
                    row["cache_read_tokens"],
                    row["cache_write_tokens"],
                    f"{row['cost_micros'] / 1_000_000:.6f}",
                    row["cost_micros"],
                )
            ]
        )
    return out.getvalue()
