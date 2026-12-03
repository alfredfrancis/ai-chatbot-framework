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

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy.orm import Session

from acf import usage
from acf.db import ORG_ID, Organization, User, session_scope, utcnow

if TYPE_CHECKING:
    from acf.llm import LLMConfig

MAX_MICROS = 10**13  # $10,000,000: the most a budget or the company's cap may be
WARN_PERCENT = 80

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

    @property
    def on(self) -> bool:
        return self.default_micros is not None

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
        )

    def settings(self) -> dict[str, Any]:
        return {
            "default_budget_micros": self.default_micros,
            "company_cap_micros": self.cap_micros,
            "allow_user_keys": self.allow_user_keys,
        }


def policy(db: Session | None = None) -> Policy:
    if db is None:
        with session_scope() as s:
            return policy(s)
    org = db.get(Organization, ORG_ID)
    return Policy.of(org.settings if org else None)


def allowance(db: Session, user: User, month: datetime, pol: Policy) -> int | None:
    """What `user` may spend in the month that starts at `month` (naive UTC, as usage.month gives it): their
    own budget, else the company's default; None while budgets are off. Approved top-ups for the month add
    to it."""
    if not pol.on:
        return None
    return user.budget_micros if user.budget_micros is not None else pol.default_micros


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
        spent, of = dollars(self.spent_micros), dollars(self.allowance_micros or 0)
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
    the company's cap reached). Every call reads the ledger: one indexed sum for the user, one for the company
    when there is a cap."""
    now = now or utcnow()
    with session_scope() as db:
        pol, user = policy(db), db.get(User, user_id)
    if not pol.on or user is None:
        return OFF
    start, end = usage.month(now)
    with session_scope() as db:
        limit = allowance(db, user, start, pol) or 0
    spent = usage.month_spend(user_id, now)
    capped = pol.cap_micros is not None and usage.org_month_spend(now) >= pol.cap_micros
    if capped or spent >= limit:
        state: State = "blocked"
    elif spent * 100 >= limit * WARN_PERCENT:
        state = "warn"
    else:
        state = "ok"
    return Status(state, spent, limit, capped and spent < limit, local_day(start), local_day(end))


def stops(cfg: LLMConfig) -> Status | None:
    """The status that stops work with these model settings from starting, or None when it may start: the
    user's own key pays (or no user is billed), or there is budget left."""
    if not cfg.billed or cfg.user_id is None:
        return None
    status = check(cfg.user_id)
    return status if status.blocked else None


def user_keys_allowed() -> bool:
    return policy().user_keys
