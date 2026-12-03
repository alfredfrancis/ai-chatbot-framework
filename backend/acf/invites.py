"""Invite links. An admin invites one email address as a member, or an owner invites an admin; the link creates
that account once, with that address, until it expires. Invites work whatever ACF_ALLOW_SIGNUP and the allowed
domains say: they are how a closed server takes people in.

Only the token's SHA-256 is stored, so a link is shown once (and emailed, when ACF_SMTP_* is set). An address
gets a new link by a new invite, which revokes its pending ones. Rows stay after use so an old link can say
what became of it. Trying links is rate limited through the bus, so the limits hold across app processes.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from acf import bus, config, mailer
from acf.admin import Refused, record
from acf.auth import hash_password
from acf.db import ORG_ID, Invite, Organization, User, session_scope, utcnow

Status = Literal["pending", "accepted", "revoked", "expired"]
InviteRole = Literal["member", "admin"]  # never owner
DAYS = 7  # how long a link works, unless the admin chooses
MAX_DAYS = 30
WINDOW = 600.0  # seconds: the rate limits below count within this window
TOKEN_TRIES = 10  # requests with one token
ADDRESS_FAILURES = 20  # bad links from one client address; past it, that address is refused (good links never count)
TOO_MANY = "Too many tries. Wait a few minutes, then try again."
NOT_VALID = "This invite link isn't valid. Check that you copied all of it, or ask an admin for a new one."
REFUSAL: dict[Status, str] = {
    "accepted": "This invite has already been used. Sign in with its email address instead.",
    "revoked": "This invite was cancelled. Ask an admin for a new one.",
    "expired": "This invite has expired. Ask an admin for a new one.",
}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() + "Z" if dt else None


def status(inv: Invite, now: datetime) -> Status:
    if inv.accepted_at is not None:
        return "accepted"
    if inv.revoked_at is not None:
        return "revoked"
    return "expired" if inv.expires_at <= now else "pending"


def link(token: str) -> str:
    """In the fragment, so the token stays out of server logs and Referer headers."""
    return f"{config.settings.public_url}/invite#{token}"


def _pending(db: Session):
    return db.query(Invite).filter(
        Invite.accepted_at.is_(None), Invite.revoked_at.is_(None), Invite.expires_at > utcnow()
    )


def view(inv: Invite, names: dict[int, str]) -> dict[str, Any]:
    """What admins see about an invite (never its token)."""
    return {
        "id": inv.id,
        "email": inv.email,
        "role": inv.role,
        "created_at": _iso(inv.created_at),
        "expires_at": _iso(inv.expires_at),
        "emailed_at": _iso(inv.emailed_at),
        "invited_by": names.get(inv.created_by) if inv.created_by else None,
    }


def pending(db: Session) -> list[dict[str, Any]]:
    rows = _pending(db).order_by(Invite.created_at.desc(), Invite.id.desc()).limit(500).all()
    ids = {i.created_by for i in rows if i.created_by}
    people = db.query(User.id, User.name, User.email).filter(User.id.in_(ids))
    names = {uid: name or email for uid, name, email in people}
    return [view(i, names) for i in rows]


# ------------------------------------------------------------------ admins (the caller commits)


def create(db: Session, actor: User, email: str, role: InviteRole, days: int) -> tuple[Invite, str]:
    """A new invite and its token (256 random bits), which is not kept."""
    if role == "admin" and actor.role != "owner":
        raise Refused(403, "Only an owner can invite an admin.")
    if db.query(User.id).filter(User.email == email).first():
        raise Refused(409, f"{email} already has an account.")
    now = utcnow()
    for old in _pending(db).filter(Invite.email == email):
        old.revoked_at = now
        record(db, actor, "invite_revoked", email, reason="replaced by a new invite")
    token = secrets.token_urlsafe(32)
    inv = Invite(
        org_id=ORG_ID,
        token_hash=_hash(token),
        email=email,
        role=role,
        created_by=actor.id,
        created_at=now,
        expires_at=now + timedelta(days=days),
    )
    db.add(inv)
    db.flush()
    record(db, actor, "invite_created", email, role=role, expires_at=_iso(inv.expires_at))
    return inv, token


def revoke(db: Session, actor: User, invite_id: int) -> None:
    """Any admin may revoke any pending invite: it only takes access away."""
    inv = db.get(Invite, invite_id)
    if inv is None:
        raise Refused(404, "Invite not found.")
    if status(inv, utcnow()) != "pending":
        raise Refused(409, "This invite is no longer pending.")
    inv.revoked_at = utcnow()
    record(db, actor, "invite_revoked", inv.email, role=inv.role)


async def send(inv: Invite, token: str, inviter: User) -> str | None:
    """Email the link (best-effort, in a worker thread). Returns None once sent, else why it wasn't."""
    by = " ".join((inviter.name or inviter.email).split())  # no line breaks in the subject
    team = await asyncio.to_thread(_team_name)
    expires = f"{inv.expires_at.day} {inv.expires_at:%B %Y, %H:%M} UTC"
    body = (
        f"{by} invited you to join {team} on AI Chatbot Framework"
        f"{' as an admin' if inv.role == 'admin' else ''}.\n\n"
        f"Open this link to choose your name and password:\n{link(token)}\n\n"
        f"The link works once, for {inv.email}, until {expires}.\n"
        "If you weren't expecting this, you can ignore this email.\n"
    )
    error = await mailer.send(inv.email, f"{by} invited you to AI Chatbot Framework", body)
    if error is None:
        await asyncio.to_thread(_mark_emailed, inv.id)
    return error


def _team_name() -> str:
    with session_scope() as db:
        org = db.get(Organization, ORG_ID)
        return org.name if org and org.name else "their team"


def _mark_emailed(invite_id: int) -> None:
    with session_scope() as db:
        db.query(Invite).filter(Invite.id == invite_id).update({Invite.emailed_at: utcnow()})


# ------------------------------------------------------------------ the person invited


def find(db: Session, token: str) -> Invite:
    """The pending invite for `token`; Refused 404 for an unknown link, 410 for a used, revoked or expired one."""
    digest = _hash(token)
    inv = db.query(Invite).filter(Invite.token_hash == digest).first()
    if inv is None or not hmac.compare_digest(inv.token_hash, digest):
        raise Refused(404, NOT_VALID)
    state = status(inv, utcnow())
    if state != "pending":
        raise Refused(410, REFUSAL[state])
    return inv


def describe(db: Session, inv: Invite) -> dict[str, Any]:
    """What the invite page shows before the person signs up."""
    by = db.get(User, inv.created_by) if inv.created_by else None
    return {
        "email": inv.email,
        "role": inv.role,
        "expires_at": _iso(inv.expires_at),
        "invited_by": (by.name or by.email) if by else None,
    }


def accept(db: Session, token: str, name: str, password: str) -> User:
    """Create the invited account. The invite is claimed by a conditional update, so of two tries at once one wins."""
    inv = find(db, token)
    if db.query(User.id).filter(User.email == inv.email).first():
        raise Refused(409, f"An account with {inv.email} already exists. Sign in instead.")
    now = utcnow()
    claimed = (
        db.query(Invite)
        .filter(Invite.id == inv.id, Invite.accepted_at.is_(None), Invite.revoked_at.is_(None))
        .update({Invite.accepted_at: now}, synchronize_session=False)
    )
    if not claimed:
        raise Refused(410, REFUSAL["accepted"])
    user = User(
        email=inv.email,
        name=name.strip() or inv.email.split("@")[0],
        password_hash=hash_password(password),
        role=inv.role,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:  # the address signed up in the meantime
        raise Refused(409, f"An account with {inv.email} already exists. Sign in instead.") from None
    db.query(Invite).filter(Invite.id == inv.id).update({Invite.user_id: user.id}, synchronize_session=False)
    by = db.get(User, inv.created_by) if inv.created_by else None
    record(db, user, "invite_accepted", user, role=inv.role, invited_by=by.email if by else None)
    return user


async def attempt[T](address: str, token: str, work: Callable[[], T]) -> T:
    """Run `work` in a worker thread (it may hash a password), unless this token or client address has tried too
    often. A link that isn't pending counts against the address."""
    b = bus.current()
    failures = f"invite-failures:{address}"
    tries = await b.hits(f"invite-tries:{_hash(token)}", WINDOW)
    if tries > TOKEN_TRIES or await b.hits(failures, WINDOW, 0) >= ADDRESS_FAILURES:
        raise Refused(429, TOO_MANY)
    try:
        return await asyncio.to_thread(work)
    except Refused as e:
        if e.status in (404, 410):
            await b.hits(failures, WINDOW)
        raise
