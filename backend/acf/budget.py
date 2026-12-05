"""Monthly budgets: what each person may spend of the company's money on AI in a month, and the check that
stops new work once it is spent.

Budgets are off until an admin sets a default budget (organizations.settings.default_budget_micros), so an
install that never sets one is unchanged. A person's budget is their own (users.budget_micros), else the
default; a month's allowance is that budget plus approved top-ups. The company may also cap what everyone
spends together (company_cap_micros). While budgets are on, people can't use their own provider keys unless
an admin allows it (allow_user_keys): a key the company doesn't pay for would be work the budget can't see.

`check` reads the spending ledger (acf.usage) every time, with no counters kept in a process, so every app
process sees the same state. It runs where new billed work starts: a turn, a task run, a sub-agent, a
background review, a chat title. Work already running finishes, and what it costs counts toward the month.
Calls paid with the user's own key (billed=False) are never stopped.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from acf import notifications, usage
from acf.db import ORG_ID, BudgetRequest, Organization, User, session_scope, utcnow

if TYPE_CHECKING:
    from acf.llm import LLMConfig

MAX_MICROS = 10**13  # $10,000,000: the most a budget or the company's cap may be
WARN_PERCENT = 80
MAX_PENDING_REQUESTS = 5  # per user per month

State = Literal["off", "ok", "warn", "blocked"]


def dollars(micros: int) -> str:
    """$12.50, $0.01; amounts that aren't whole cents keep their digits ($0.0153)."""
    if micros % 10_000 == 0:
        return f"${micros / 1_000_000:,.2f}"
    return f"${micros / 1_000_000:,.6f}".rstrip("0")


def _amount(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_MICROS:
        return None
    return value


@dataclass(frozen=True)
class Policy:
    """The company's budget settings, as stored in organizations.settings."""

    default_micros: int | None = None  # None: budgets are off
    cap_micros: int | None = None  # None: no cap
    allow_user_keys: bool = False
    auto_approve_micros: int | None = None  # None: all requests need an admin's approval

    @property
    def on(self) -> bool:
        return self.default_micros is not None or self.cap_micros is not None

    @property
    def user_keys(self) -> bool:
        """Whether people may use their own provider keys: always while budgets are off."""
        return not self.on or self.allow_user_keys

    @classmethod
    def of(cls, settings: dict[str, Any] | None) -> Policy:
        s = settings or {}
        return cls(
            _amount(s.get("default_budget_micros")),
            _amount(s.get("company_cap_micros")),
            bool(s.get("allow_user_keys")),
            _amount(s.get("auto_approve_micros")),
        )

    def settings(self) -> dict[str, Any]:
        return {
            "default_budget_micros": self.default_micros,
            "company_cap_micros": self.cap_micros,
            "allow_user_keys": self.allow_user_keys,
            "auto_approve_micros": self.auto_approve_micros,
        }


def policy(db: Session | None = None) -> Policy:
    if db is None:
        with session_scope() as s:
            return policy(s)
    org = db.get(Organization, ORG_ID)
    return Policy.of(org.settings if org else None)


def allowance(db: Session, user: User, month: datetime, pol: Policy, month_key: str | None = None) -> int | None:
    """What `user` may spend in the month that starts at `month` (naive UTC, as usage.month gives it): their
    own budget, else the company's default; None while budgets are off or only a company cap is set. Approved
    top-ups for the month add to it."""
    if not pol.on:
        return None
    base = user.budget_micros if user.budget_micros is not None else pol.default_micros
    if base is None:
        return None
    if month_key is None:
        org = db.get(Organization, ORG_ID)
        month_key, _, _ = usage.month_window(month, usage.tz_from_name(org.timezone if org else "UTC"))
    topups = int(
        db.scalar(
            select(func.coalesce(func.sum(BudgetRequest.amount_micros), 0)).where(
                BudgetRequest.user_id == user.id,
                BudgetRequest.month == month_key,
                BudgetRequest.status == "approved",
            )
        )
        or 0
    )
    return base + topups


@dataclass(frozen=True)
class Status:
    state: State
    spent_micros: int = 0
    allowance_micros: int | None = None
    company_capped: bool = False  # blocked because the company as a whole reached its cap
    month: date | None = None  # the month's first day, in the company's timezone
    resets_on: date | None = None  # the next month's first day

    @property
    def blocked(self) -> bool:
        return self.state == "blocked"

    @property
    def percent(self) -> int:
        if not self.allowance_micros:
            return 100 if self.state == "blocked" else 0
        return self.spent_micros * 100 // self.allowance_micros

    def message(self) -> str:
        if self.state == "off" or self.month is None or self.resets_on is None:
            return ""
        resets = f"It resets on {self.resets_on:%B} {self.resets_on.day}."
        if self.company_capped:
            return f"Your company has reached its AI spending limit for {self.month:%B}. {resets}"
        if self.blocked:
            return f"You've used your {dollars(self.allowance_micros or 0)} budget for {self.month:%B}. {resets}"
        if self.state == "warn":
            return f"You've used {self.percent}% of your monthly budget. {resets}"
        if self.allowance_micros is None:
            return f"You've spent {dollars(self.spent_micros)} this month. {resets}"
        spent, of = dollars(self.spent_micros), dollars(self.allowance_micros)
        return f"You've spent {spent} of your {of} budget this month. {resets}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "spent_micros": self.spent_micros,
            "allowance_micros": self.allowance_micros,
            "percent": self.percent,
            "company_capped": self.company_capped,
            "month": self.month.isoformat() if self.month else None,
            "resets_on": self.resets_on.isoformat() if self.resets_on else None,
            "message": self.message(),
        }


OFF = Status("off")


def local_day(naive_utc: datetime) -> date:
    return naive_utc.replace(tzinfo=UTC).astimezone(usage.org_timezone()).date()


def check(user_id: int, now: datetime | None = None) -> Status:
    """Where the user stands this month: ok, warn (80% of their allowance or more), or blocked (all of it, or
    the company's cap reached). Reads the organization row once and hits the `spend_months` rollup."""
    now = now or utcnow()
    with session_scope() as db:
        org = db.get(Organization, ORG_ID)
        pol = Policy.of(org.settings if org else None)
        if not pol.on:
            return OFF
        user = db.get(User, user_id)
        if user is None:
            return OFF
        month_key, start, end = usage.month_window(now, usage.tz_from_name(org.timezone if org else "UTC"))
        limit = allowance(db, user, start, pol, month_key)
        spent = usage.rollup_user_spend(db, user_id, month_key)
        org_spent = usage.rollup_org_spend(db, month_key, ORG_ID) if pol.cap_micros is not None else 0
    capped = pol.cap_micros is not None and org_spent >= pol.cap_micros
    over = limit is not None and spent >= limit
    warn = limit is not None and spent * 100 >= limit * WARN_PERCENT
    if capped or over:
        state: State = "blocked"
    elif warn:
        state = "warn"
    else:
        state = "ok"
    return Status(state, spent, limit, capped and not over, local_day(start), local_day(end))


def for_user(user: User, now: datetime | None = None) -> Status:
    """The status for `/budget/me`: reports blocked only when the user's next call on their default model
    would actually be stopped (their own key isn't stopped when own keys are allowed)."""
    from acf.llm import LLMConfig

    status = check(user.id, now)
    if status.blocked and not LLMConfig.for_user(user).billed:
        return replace(status, state="ok", company_capped=False)
    return status


def stops(cfg: LLMConfig) -> Status | None:
    """The status that stops work with these model settings from starting, or None when it may start: the
    user's own key pays (or no user is billed), or there is budget left."""
    if not cfg.billed or cfg.user_id is None:
        return None
    status = check(cfg.user_id)
    return status if status.blocked else None


def user_keys_allowed() -> bool:
    return policy().user_keys


# ------------------------------------------------------------------ budget increase requests


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() + "Z" if dt else None


def request_view(
    r: BudgetRequest,
    names: dict[int, tuple[str, str, str]] | None = None,
    spent: dict[int, int] | None = None,
    allowances: dict[int, int | None] | None = None,
) -> dict[str, Any]:
    uname, uemail, urole = (names or {}).get(r.user_id, ("", "", "member"))
    decider = (names or {}).get(r.decided_by) if r.decided_by else None
    return {
        "id": r.id,
        "user_id": r.user_id,
        "user_name": uname or uemail,
        "user_email": uemail,
        "user_role": urole,
        "month": r.month,
        "amount_micros": r.amount_micros,
        "reason": r.reason,
        "status": r.status,
        "auto_approved": r.auto_approved,
        "decided_by": (decider[0] or decider[1]) if decider else ("Auto-approved" if r.auto_approved else None),
        "decided_at": _iso(r.decided_at),
        "decision_note": r.decision_note,
        "created_at": _iso(r.created_at),
        "spent_micros": (spent or {}).get(r.user_id),
        "allowance_micros": (allowances or {}).get(r.user_id),
    }


def submit_request(
    db: Session, user_id: int, amount_micros: int, reason: str, now: datetime | None = None
) -> BudgetRequest:
    """Submit a request for extra budget this month, auto-approving when under auto_approve_micros.
    Runs under admin.lock() so concurrent auto-approvals or policy changes serialize cleanly."""
    from acf import admin

    admin.lock(db)
    now = now or utcnow()
    org = db.get(Organization, ORG_ID)
    pol = Policy.of(org.settings if org else None)
    user = db.get(User, user_id)
    if not pol.on or user is None:
        raise admin.Refused(409, "Budgets are off on this server.")
    month_key, start, _ = usage.month_window(now, usage.tz_from_name(org.timezone if org else "UTC"))
    if allowance(db, user, start, pol, month_key) is None:
        raise admin.Refused(409, "You don't have a personal budget limit to raise.")
    if pol.cap_micros is not None and usage.rollup_org_spend(db, month_key, ORG_ID) >= pol.cap_micros:
        raise admin.Refused(409, "Your company has reached its AI spending limit for this month.")
    pending_count = int(
        db.scalar(
            select(func.count(BudgetRequest.id)).where(
                BudgetRequest.user_id == user_id,
                BudgetRequest.month == month_key,
                BudgetRequest.status == "pending",
            )
        )
        or 0
    )
    if pending_count >= MAX_PENDING_REQUESTS:
        raise admin.Refused(429, "You already have several pending budget requests this month.")

    auto_used = int(
        db.scalar(
            select(func.coalesce(func.sum(BudgetRequest.amount_micros), 0)).where(
                BudgetRequest.user_id == user_id,
                BudgetRequest.month == month_key,
                BudgetRequest.status == "approved",
                BudgetRequest.auto_approved.is_(True),
            )
        )
        or 0
    )
    can_auto = pol.auto_approve_micros is not None and auto_used + amount_micros <= pol.auto_approve_micros
    clean_reason = reason.strip()[:500]
    req = BudgetRequest(
        org_id=ORG_ID,
        user_id=user.id,
        month=month_key,
        amount_micros=amount_micros,
        reason=clean_reason,
        status="approved" if can_auto else "pending",
        auto_approved=can_auto,
        decided_at=now if can_auto else None,
        created_at=now,
    )
    db.add(req)
    db.flush()
    who = user.name or user.email
    admin.record(db, user, "budget_requested", user, amount_micros=amount_micros, month=month_key, reason=clean_reason)
    if can_auto:
        admin.record(db, None, "budget_approved", user, by="auto", amount_micros=amount_micros, month=month_key)
        notifications.push(
            db,
            user.id,
            "budget_approved",
            f"Budget increase approved ({dollars(amount_micros)})",
            f"Added {dollars(amount_micros)} to your budget for {month_key} automatically.",
            "/settings/usage",
        )
        notifications.notify_admins(
            db,
            "budget_approved",
            f"{who} received {dollars(amount_micros)} extra budget (auto-approved)",
            clean_reason,
            "/settings/workspace/budgets",
            exclude_user_id=user.id,
        )
    else:
        notifications.notify_admins(
            db,
            "budget_requested",
            f"{who} asked for {dollars(amount_micros)} more budget",
            clean_reason,
            "/settings/workspace/budgets",
            exclude_user_id=user.id,
        )
    return req


def user_requests(db: Session, user_id: int, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or utcnow()
    org = db.get(Organization, ORG_ID)
    month_key, _, _ = usage.month_window(now, usage.tz_from_name(org.timezone if org else "UTC"))
    rows = (
        db.query(BudgetRequest)
        .filter(BudgetRequest.user_id == user_id, BudgetRequest.month == month_key)
        .order_by(BudgetRequest.created_at.desc(), BudgetRequest.id.desc())
        .limit(20)
        .all()
    )
    return [request_view(r) for r in rows]


def admin_requests(db: Session, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or utcnow()
    org = db.get(Organization, ORG_ID)
    pol = Policy.of(org.settings if org else None)
    month_key, start, _ = usage.month_window(now, usage.tz_from_name(org.timezone if org else "UTC"))
    pending = (
        db.query(BudgetRequest)
        .filter(BudgetRequest.org_id == ORG_ID, BudgetRequest.status == "pending")
        .order_by(BudgetRequest.created_at.asc(), BudgetRequest.id.asc())
        .limit(100)
        .all()
    )
    recent = (
        db.query(BudgetRequest)
        .filter(BudgetRequest.org_id == ORG_ID, BudgetRequest.status != "pending")
        .order_by(BudgetRequest.decided_at.desc(), BudgetRequest.id.desc())
        .limit(30)
        .all()
    )
    rows = pending + recent
    uids = {r.user_id for r in rows} | {r.decided_by for r in rows if r.decided_by}
    users = db.query(User).filter(User.id.in_(uids)).all() if uids else []
    by_id = {u.id: u for u in users}
    names = {u.id: (u.name, u.email, u.role) for u in users}
    spent = {uid: usage.rollup_user_spend(db, uid, month_key) for uid in {r.user_id for r in rows}}
    allowances = {
        uid: allowance(db, by_id[uid], start, pol, month_key) if uid in by_id else None
        for uid in {r.user_id for r in rows}
    }
    return [request_view(r, names, spent, allowances) for r in rows]


def decide_request(db: Session, actor_id: int, request_id: int, approve: bool, note: str = "") -> BudgetRequest:
    from acf import admin
    from acf.auth import rank

    admin.lock(db)
    actor = db.get(User, actor_id)
    if actor is None or actor.disabled_at is not None or rank(actor.role) < rank("admin"):
        raise admin.Refused(403, "You can no longer manage people.")
    req = db.get(BudgetRequest, request_id)
    if req is None:
        raise admin.Refused(404, "Request not found.")
    if req.status != "pending":
        raise admin.Refused(409, "This request has already been decided.")
    requester = db.get(User, req.user_id)
    if requester is None:
        raise admin.Refused(404, "Person not found.")
    if actor.role != "owner" and rank(requester.role) >= rank(actor.role):
        raise admin.Refused(403, "Only an owner can decide a request from an admin or owner.")

    clean_note = note.strip()[:500]
    req.status = "approved" if approve else "declined"
    req.decided_by = actor.id
    req.decided_at = utcnow()
    req.decision_note = clean_note
    action: Any = "budget_approved" if approve else "budget_declined"
    admin.record(
        db,
        actor,
        action,
        requester,
        amount_micros=req.amount_micros,
        month=req.month,
        note=clean_note,
    )
    if approve:
        notifications.push(
            db,
            requester.id,
            "budget_approved",
            f"Budget increase approved ({dollars(req.amount_micros)})",
            clean_note or f"Added {dollars(req.amount_micros)} to your budget for {req.month}.",
            "/",
        )
    else:
        notifications.push(
            db,
            requester.id,
            "budget_declined",
            f"Budget request declined ({dollars(req.amount_micros)})",
            clean_note or f"Your request for {dollars(req.amount_micros)} extra in {req.month} was declined.",
            "/settings/usage",
        )
    return req
