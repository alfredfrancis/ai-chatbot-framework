"""Managing people: roles, deactivation, password resets, deletion, and the admin log that records each change.

Roles rank member < admin < owner. Admins manage members; owners manage everyone, and only owners grant or
remove the admin and owner roles. There is always at least one active owner: demoting, deactivating or
deleting the last one is refused. Each change runs with change(): in its own transaction, which takes the
organization row's write lock before it reads anything, so two owners demoting each other at once can't leave none.
change() blocks while it waits for that lock, so routes run it in a worker thread, never on the event loop.

Admins see metadata only (names, emails, roles, status, when someone was last active), never chats or files.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import re
import secrets
import shutil
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, or_, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from acf import budget, usage, workspace
from acf.auth import Role, allowed_domains, hash_password, rank, sign_out_everywhere, signup_mode
from acf.db import ORG_ID, AcpToken, AdminEvent, Organization, User, session_scope, utcnow

log = logging.getLogger("acf.admin")

Action = Literal[
    "role_changed",
    "deactivated",
    "reactivated",
    "password_reset",
    "signed_out",
    "deleted",
    "invite_created",
    "invite_revoked",
    "invite_accepted",
    "signup_domains_changed",
    "budgets_changed",
    "budget_changed",
]


class Refused(Exception):
    """An admin action that isn't allowed: `status` is the HTTP status to answer with (403 or 409)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() + "Z" if dt else None


def person(u: User) -> dict[str, Any]:
    """What admins see about an account: metadata only."""
    return {
        "id": u.id,
        "email": u.email,
        "name": u.name,
        "role": u.role,
        "status": "deactivated" if u.disabled_at else "active",
        "created_at": _iso(u.created_at),
        "last_active_at": _iso(u.last_seen_at),
        "must_change_password": u.must_change_password,
        "budget_micros": u.budget_micros,  # their own monthly budget; null = the company's default
    }


def search(db: Session, q: str, offset: int, limit: int) -> dict[str, Any]:
    """A page of accounts, by name then email, whose name or email contains `q` (any case), each with what they
    spent this month and what they may spend (null while budgets are off)."""
    query = db.query(User)
    if q.strip():
        like = "%" + q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.filter(or_(func.lower(User.name).like(like, escape="\\"), User.email.like(like, escape="\\")))
    total = query.count()
    rows = query.order_by(func.lower(User.name), User.email).offset(offset).limit(limit).all()
    now = utcnow()
    pol, (start, _) = budget.policy(db), usage.month(now)
    spent = usage.month_spend_by_user([u.id for u in rows], now)
    users = [
        {**person(u), "spent_micros": spent[u.id], "allowance_micros": budget.allowance(db, u, start, pol)}
        for u in rows
    ]
    return {"users": users, "total": total, "offset": offset, "limit": limit}


# ------------------------------------------------------------------ rules


LOCK_TIMEOUT_S = 5


def lock(db: Session) -> None:
    """Take turns on changes to who is an owner: a write to the organization row, held until the transaction
    ends. A write, not SELECT FOR UPDATE, because that is a no-op on SQLite. Call it before reading anything the
    change depends on. It blocks while another change holds it: never call it on the event loop."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_S}s'"))  # a stuck holder fails us, not hangs us
    db.execute(update(Organization).where(Organization.id == ORG_ID).values(id=Organization.id))


def change[T](actor_id: int, target_id: int, fn: Callable[[Session, User, User], T]) -> tuple[T, dict[str, Any]]:
    """Run one change to an account, in its own transaction under lock(), with the actor and target read after
    the lock (so a role changed meanwhile counts). Returns fn's result and the target as admins see it.
    Blocking: run it in a worker thread."""
    try:
        with session_scope() as db:
            lock(db)
            actor, target = db.get(User, actor_id), db.get(User, target_id)
            if actor is None or actor.disabled_at is not None or rank(actor.role) < rank("admin"):
                raise Refused(403, "You can no longer manage people.")
            if target is None:
                raise Refused(404, "Person not found")
            result = fn(db, actor, target)
            return result, person(target)
    except OperationalError as e:
        if getattr(e.orig, "sqlstate", None) == "55P03":  # lock_timeout: another change holds the lock
            raise Refused(503, "Someone else is changing people right now. Try again.") from e
        raise


def _may_manage(actor: User, target: User) -> None:
    if actor.role != "owner" and rank(target.role) >= rank(actor.role):
        raise Refused(403, "Only an owner can change an admin or an owner.")


def _keep_an_owner(db: Session, target: User) -> None:
    """Refuse to take away the last active owner."""
    if target.role != "owner" or target.disabled_at is not None:
        return
    owners = db.query(func.count(User.id)).filter(User.role == "owner", User.disabled_at.is_(None)).scalar()
    if owners <= 1:
        raise Refused(409, "This is the only owner. Make someone else an owner first.")


def record(db: Session, actor: User | None, action: Action, target: User | str | None, **details: Any) -> None:
    """`target` is the account changed, or the email address of someone without one (an invite)."""
    account = target if isinstance(target, User) else None
    db.add(
        AdminEvent(
            org_id=ORG_ID,
            actor_id=actor.id if actor else None,
            action=action,
            target_user_id=account.id if account else None,
            details={
                "actor": actor.email if actor else None,
                "target": account.email if account else target,
                **details,
            },
        )
    )


def revoke_token(db: Session, user_id: int) -> None:
    """Delete the access token external apps use (they sign in again with the new password)."""
    db.query(AcpToken).filter(AcpToken.user_id == user_id).delete(synchronize_session=False)


# ------------------------------------------------------------------ changes (run them with change())


def set_role(db: Session, actor: User, target: User, role: Role) -> None:
    if actor.role != "owner":
        raise Refused(403, "Only an owner can change roles.")
    if target.role == role:
        return
    if role != "owner":
        _keep_an_owner(db, target)
    record(db, actor, "role_changed", target, **{"from": target.role, "to": role})
    target.role = role


def deactivate(db: Session, actor: User, target: User) -> None:
    _may_manage(actor, target)
    if target.disabled_at is not None:
        return
    _keep_an_owner(db, target)
    target.disabled_at = utcnow()
    sign_out_everywhere(db, target.id)
    record(db, actor, "deactivated", target)


def reactivate(db: Session, actor: User, target: User) -> None:
    _may_manage(actor, target)
    if target.disabled_at is None:
        return
    target.disabled_at = None
    record(db, actor, "reactivated", target)


def reset_password(db: Session, actor: User, target: User) -> str:
    """Set a temporary password, returned once; the user must choose a new one at their next sign-in."""
    _may_manage(actor, target)
    password = "-".join(secrets.token_hex(2) for _ in range(4))  # 16 hex digits in 4 groups: easy to read out
    target.password_hash = hash_password(password)
    target.must_change_password = True
    sign_out_everywhere(db, target.id)
    revoke_token(db, target.id)
    record(db, actor, "password_reset", target)
    return password


def sign_out(db: Session, actor: User, target: User) -> None:
    """End every session, and the access token external apps use."""
    _may_manage(actor, target)
    sign_out_everywhere(db, target.id)
    revoke_token(db, target.id)
    record(db, actor, "signed_out", target)


def delete(db: Session, actor: User, target: User, confirm: str) -> None:
    """Remove the account and everything in the database that is theirs. Their files go with forget()."""
    _may_manage(actor, target)
    if confirm.strip().lower() != target.email:
        raise Refused(409, "Type the person's email address to confirm.")
    _keep_an_owner(db, target)
    record(db, actor, "deleted", target, name=target.name)
    db.delete(target)


# ------------------------------------------------------------------ sign-in settings

# A domain name in lower case: dot-separated labels of letters, digits and inner hyphens (punycode for others).
DOMAIN = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9][a-z0-9-]{0,61}[a-z0-9]")
MAX_DOMAINS = 50  # the API takes no more


def signin(db: Session) -> dict[str, Any]:
    from acf import mailer

    domains = allowed_domains(db)
    return {"signup": signup_mode(domains), "allowed_domains": domains, "email": mailer.configured()}


def set_allowed_domains(db: Session, actor: User, raw: list[str]) -> None:
    """Exact domains only (no wildcards): "acme.com" lets a@acme.com sign up, not a@eu.acme.com."""
    domains: list[str] = []
    for item in raw:
        d = item.strip().lower().removeprefix("@")
        if not DOMAIN.fullmatch(d):
            raise Refused(400, f"“{item.strip()[:100]}” isn't a domain. Enter one like example.com.")
        if d not in domains:
            domains.append(d)
    lock(db)
    org = db.get(Organization, ORG_ID)
    assert org is not None
    before = allowed_domains(db)
    if before == domains:
        return
    org.settings = {**(org.settings or {}), "allowed_domains": domains}  # a new dict: JSON columns track assignment
    record(db, actor, "signup_domains_changed", None, **{"from": ", ".join(before), "to": ", ".join(domains)})


def set_budgets(db: Session, actor: User, new: budget.Policy) -> None:
    """The company's default budget, its cap, and whether people may use their own keys."""
    lock(db)
    org = db.get(Organization, ORG_ID)
    assert org is not None
    old = budget.Policy.of(org.settings)
    if new == old:
        return
    org.settings = {**(org.settings or {}), **new.settings()}  # a new dict: the ORM doesn't see changes inside one
    record(db, actor, "budgets_changed", None, **{"from": old.settings(), "to": new.settings()})


def set_budget(db: Session, actor: User, target: User, micros: int | None) -> None:
    """A person's own monthly budget; None goes back to the company's default."""
    _may_manage(actor, target)
    if target.budget_micros == micros:
        return
    record(db, actor, "budget_changed", target, **{"from": target.budget_micros, "to": micros})
    target.budget_micros = micros


def budgets(db: Session) -> dict[str, Any]:
    """The company's budget settings, and what everyone spent together this month."""
    now = utcnow()
    org = db.get(Organization, ORG_ID)
    start, end = usage.month(now)
    return {
        **budget.Policy.of(org.settings if org else None).settings(),
        "company_spent_micros": usage.org_month_spend(now),
        "timezone": org.timezone if org else "UTC",
        "month": budget.local_day(start).isoformat(),
        "resets_on": budget.local_day(end).isoformat(),
        "max_micros": budget.MAX_MICROS,
    }


# ------------------------------------------------------------------ effects (after the change is committed)


async def cut_off(user_id: int) -> None:
    """Stop everything running for the user, in every app process: their runs and background commands,
    their open chat connections, and their sandbox."""
    from acf import acp, sandbox
    from acf.agent import loop as agent

    await agent.stop_user(user_id)
    await acp.sign_out(user_id)
    sbx = sandbox.get_sandbox(user_id)
    try:
        async with sbx.locked():
            await sbx.stop()
    except Exception:  # noqa: BLE001 - the account is off either way; an idle sweep stops the sandbox later
        log.exception("could not stop the sandbox of user %s", user_id)


async def forget(user_id: int) -> None:
    """After deleting an account: throw its sandbox away and delete its folder (workspace, skills, apps).
    The folder is first moved aside in one rename, so a later account given the same id (SQLite reuses the
    highest one) never starts with the deleted person's files, even if the delete below fails part way."""
    from acf import sandbox

    sbx = sandbox.get_sandbox(user_id)
    try:
        async with sbx.locked():
            await sbx.reset()
    except Exception:  # noqa: BLE001 - the folder goes below either way
        log.exception("could not reset the sandbox of deleted user %s", user_id)
    await asyncio.to_thread(_remove_folder, user_id)


def _remove_folder(user_id: int) -> None:
    root = workspace.user_root(user_id)
    if not root.exists():
        return
    gone = root.with_name(f".deleted-{user_id}-{secrets.token_hex(4)}")
    try:
        root.rename(gone)
    except OSError:
        log.exception("could not move aside the folder of deleted user %s: %s is left", user_id, root)
        return

    def retry_writable(func, path, _exc) -> None:  # read-only folders (e.g. a Go module cache)
        os.chmod(os.path.dirname(path), 0o700)
        if os.path.isdir(path) and not os.path.islink(path):
            os.chmod(path, 0o700)
        func(path)

    try:
        shutil.rmtree(gone, onexc=retry_writable)
    except OSError:
        log.exception("could not delete the files of deleted user %s: %s is left", user_id, gone)


# ------------------------------------------------------------------ the admin log


def event(e: AdminEvent, names: dict[int, str]) -> dict[str, Any]:
    d = dict(e.details or {})
    return {
        "id": e.id,
        "at": _iso(e.at),
        "action": e.action,
        "actor_id": e.actor_id,
        "actor": d.pop("actor", None),
        "actor_name": names.get(e.actor_id) if e.actor_id else None,
        "target_user_id": e.target_user_id,
        "target": d.pop("target", None),
        "target_name": names.get(e.target_user_id) if e.target_user_id else None,
        "details": d,
    }


def events(db: Session, offset: int, limit: int) -> dict[str, Any]:
    q = db.query(AdminEvent).filter(AdminEvent.org_id == ORG_ID)
    total = q.count()
    rows = q.order_by(AdminEvent.at.desc(), AdminEvent.id.desc()).offset(offset).limit(limit).all()
    ids = {i for e in rows for i in (e.actor_id, e.target_user_id) if i}
    names = dict(db.query(User.id, User.name).filter(User.id.in_(ids)).all()) if ids else {}
    return {"events": [event(e, names) for e in rows], "total": total, "offset": offset, "limit": limit}


def _cell(value: Any) -> str:
    """A CSV cell a spreadsheet won't run as a formula (names and emails are typed by users)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def events_csv(db: Session) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["at", "action", "by", "person", "details"])
    rows = db.query(AdminEvent).filter(AdminEvent.org_id == ORG_ID).order_by(AdminEvent.at, AdminEvent.id)
    for e in rows.yield_per(500):
        d = dict(e.details or {})
        by, target = d.pop("actor", None) or "server", d.pop("target", None)
        extra = "; ".join(f"{k}={v}" for k, v in sorted(d.items()))
        w.writerow([_cell(x) for x in (_iso(e.at), e.action, by, target, extra)])
    return out.getvalue()
