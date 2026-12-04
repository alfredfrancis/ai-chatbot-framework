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
import json
import logging
import os
import re
import secrets
import shutil
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlparse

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
    "sso_changed",
    "sso_joined",
    "sso_linked",
    "budgets_changed",
    "budget_changed",
    "budget_requested",
    "budget_approved",
    "budget_declined",
    "price_changed",
    "price_reset",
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
    org = db.get(Organization, ORG_ID)
    pol = budget.Policy.of(org.settings if org else None)
    month_key, start, _ = usage.month_window(now, usage.tz_from_name(org.timezone if org else "UTC"))
    spent = usage.month_spend_by_user([u.id for u in rows], now)
    users = [
        {**person(u), "spent_micros": spent[u.id], "allowance_micros": budget.allowance(db, u, start, pol, month_key)}
        for u in rows
    ]
    return {"users": users, "total": total, "offset": offset, "limit": limit, "budgets_on": pol.on}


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
    if rank(role) < rank(target.role):
        lost = "an admin" if role == "member" else "an owner"
        _revoke_invites(db, actor, target, f"the person who invited them is no longer {lost}", role)
    target.role = role


def _revoke_invites(db: Session, actor: User, inviter: User, reason: str, role: Role | None = None) -> None:
    from acf import invites

    invites.revoke_made_by(db, actor, inviter, reason, role)


def deactivate(db: Session, actor: User, target: User) -> None:
    _may_manage(actor, target)
    if target.disabled_at is not None:
        return
    _keep_an_owner(db, target)
    target.disabled_at = utcnow()
    sign_out_everywhere(db, target.id)
    record(db, actor, "deactivated", target)
    _revoke_invites(db, actor, target, "the person who invited them was deactivated")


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
    _revoke_invites(db, actor, target, "the person who invited them was deleted")
    db.delete(target)


# ------------------------------------------------------------------ sign-in settings

# A domain name in lower case: dot-separated labels of letters, digits and inner hyphens (punycode for others).
DOMAIN = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9][a-z0-9-]{0,61}[a-z0-9]")
MAX_DOMAINS = 50
NEEDS_EMAIL = (
    "Set up email first (ACF_SMTP_HOST and ACF_SMTP_FROM): people who sign up with a company address confirm it "
    "with a link sent to that address."
)


def signin(db: Session) -> dict[str, Any]:
    from acf import config, mailer, oidc

    domains = allowed_domains(db)
    sso_on_only = oidc.sso_only(db)
    return {
        "signup": "closed" if sso_on_only else signup_mode(domains),
        "allowed_domains": domains,
        "email": mailer.configured(),
        "allow_signup": config.settings.allow_signup,
        "sso": oidc.admin_view(db),
    }


def _domain(raw: str) -> str:
    """Exact domains only (no wildcards): "acme.com" lets a@acme.com sign up, not a@eu.acme.com."""
    d = raw.strip().lower().removeprefix("@")
    if not DOMAIN.fullmatch(d):
        raise Refused(400, f"“{raw.strip()[:100]}” isn't a domain. Enter one like example.com.")
    return d


def _set_domains(db: Session, actor: User, change: Callable[[list[str]], list[str]]) -> None:
    """Apply `change` to the list as it is under lock(), so two admins changing it at once both count."""
    lock(db)
    org = db.get(Organization, ORG_ID)
    assert org is not None
    before = allowed_domains(db)
    after = change(before)
    if after == before:
        return
    org.settings = {**(org.settings or {}), "allowed_domains": after}  # a new dict: JSON columns track assignment
    record(db, actor, "signup_domains_changed", None, **{"from": ", ".join(before), "to": ", ".join(after)})


def add_domain(db: Session, actor: User, raw: str) -> None:
    from acf import mailer

    d = _domain(raw)
    if not mailer.configured():
        raise Refused(409, NEEDS_EMAIL)

    def add(domains: list[str]) -> list[str]:
        if d in domains:
            return domains
        if len(domains) >= MAX_DOMAINS:
            raise Refused(409, f"You can list up to {MAX_DOMAINS} domains.")
        return [*domains, d]

    _set_domains(db, actor, add)


def remove_domain(db: Session, actor: User, raw: str) -> None:
    """Removing one that isn't listed (another admin just did) changes nothing."""
    d = raw.strip().lower().removeprefix("@")
    _set_domains(db, actor, lambda domains: [x for x in domains if x != d])


def set_sso(
    db: Session,
    actor: User,
    issuer: str,
    client_id: str,
    client_secret: str | None,
    name: str,
    sso_only: bool,
) -> None:
    """Configure OIDC single sign-on for the organization (owner-only). Passing an empty issuer disables SSO."""
    lock(db)
    db.refresh(actor)
    if actor.disabled_at is not None or actor.role != "owner":
        raise Refused(403, "Only an owner can configure single sign-on.")
    org = db.get(Organization, ORG_ID)
    assert org is not None
    clean_issuer = issuer.strip().rstrip("/")
    if not clean_issuer:
        if not org.oidc_issuer and not (org.settings or {}).get("sso_only"):
            return
        org.oidc_issuer = None
        org.oidc_client_id = None
        org.oidc_client_secret = None
        org.oidc_name = None
        org.settings = {**(org.settings or {}), "sso_only": False}
        record(db, actor, "sso_changed", None, enabled=False)
        return
    parsed = urlparse(clean_issuer)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise Refused(400, "Enter an issuer URL starting with https:// or http://.")
    clean_id = client_id.strip()
    if not clean_id:
        raise Refused(400, "Enter the OIDC client ID.")
    org.oidc_issuer = clean_issuer
    org.oidc_client_id = clean_id
    if client_secret is not None:
        org.oidc_client_secret = client_secret.strip() or None
    org.oidc_name = name.strip() or None
    org.settings = {**(org.settings or {}), "sso_only": bool(sso_only)}
    record(db, actor, "sso_changed", None, enabled=True, issuer=clean_issuer, sso_only=bool(sso_only))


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
        extra = "; ".join(f"{k}={json.dumps(v) if isinstance(v, dict | list) else v}" for k, v in sorted(d.items()))
        w.writerow([_cell(x) for x in (_iso(e.at), e.action, by, target, extra)])
    return out.getvalue()
