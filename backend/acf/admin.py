"""Managing people: roles, deactivation, password resets, deletion, and the admin log that records each change.

Roles rank member < admin < owner. Admins manage members; owners manage everyone, and only owners grant or
remove the admin and owner roles. There is always at least one active owner: demoting, deactivating or
deleting the last one is refused. Each change takes the organization row's lock first, so two owners demoting
each other at once can't leave none.

Admins see metadata only (names, emails, roles, status, when someone was last active), never chats or files.
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import logging
import secrets
import shutil
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from acf import workspace
from acf.auth import Role, hash_password, rank, sign_out_everywhere
from acf.db import ORG_ID, AcpToken, AdminEvent, Organization, User, utcnow

log = logging.getLogger("acf.admin")

Action = Literal["role_changed", "deactivated", "reactivated", "password_reset", "signed_out", "deleted"]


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
    }


def search(db: Session, q: str, offset: int, limit: int) -> dict[str, Any]:
    """A page of accounts, by name then email, whose name or email contains `q` (any case)."""
    query = db.query(User)
    if q.strip():
        like = "%" + q.strip().lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.filter(or_(func.lower(User.name).like(like, escape="\\"), User.email.like(like, escape="\\")))
    total = query.count()
    rows = query.order_by(func.lower(User.name), User.email).offset(offset).limit(limit).all()
    return {"users": [person(u) for u in rows], "total": total, "offset": offset, "limit": limit}


# ------------------------------------------------------------------ rules


def _lock(db: Session) -> None:
    """Take turns on role and status changes (PostgreSQL row lock; SQLite has one writer anyway)."""
    db.query(Organization).filter(Organization.id == ORG_ID).with_for_update().one_or_none()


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


def record(db: Session, actor: User | None, action: Action, target: User | None, **details: Any) -> None:
    db.add(
        AdminEvent(
            org_id=ORG_ID,
            actor_id=actor.id if actor else None,
            action=action,
            target_user_id=target.id if target else None,
            details={"actor": actor.email if actor else None, "target": target.email if target else None, **details},
        )
    )


# ------------------------------------------------------------------ changes (the caller commits)


def set_role(db: Session, actor: User, target: User, role: Role) -> None:
    if actor.role != "owner":
        raise Refused(403, "Only an owner can change roles.")
    _lock(db)
    db.refresh(target)
    if target.role == role:
        return
    if role != "owner":
        _keep_an_owner(db, target)
    record(db, actor, "role_changed", target, **{"from": target.role, "to": role})
    target.role = role


def deactivate(db: Session, actor: User, target: User) -> None:
    _may_manage(actor, target)
    _lock(db)
    db.refresh(target)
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
    record(db, actor, "password_reset", target)
    return password


def sign_out(db: Session, actor: User, target: User) -> None:
    """End every session, and the access token external apps use."""
    _may_manage(actor, target)
    sign_out_everywhere(db, target.id)
    db.query(AcpToken).filter(AcpToken.user_id == target.id).delete(synchronize_session=False)
    record(db, actor, "signed_out", target)


def delete(db: Session, actor: User, target: User, confirm: str) -> None:
    """Remove the account and everything in the database that is theirs. Their files go with forget()."""
    _may_manage(actor, target)
    if confirm.strip().lower() != target.email:
        raise Refused(409, "Type the person's email address to confirm.")
    _lock(db)
    db.refresh(target)
    _keep_an_owner(db, target)
    record(db, actor, "deleted", target, name=target.name)
    db.delete(target)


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
    """After deleting an account: throw its sandbox away and delete its folder (workspace, skills, apps)."""
    from acf import sandbox

    sbx = sandbox.get_sandbox(user_id)
    with contextlib.suppress(Exception):
        async with sbx.locked():
            await sbx.reset()
    await asyncio.to_thread(shutil.rmtree, workspace.user_root(user_id), True)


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
