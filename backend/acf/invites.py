"""Invite links, and the links that confirm a sign-up by company email domain. Both are rows of the invites table.

An admin invites one email address as a member, or an owner invites an admin; the link creates that account
once, with that address, until it expires, and only while the person who made it still may (an active admin, or
an owner for an admin invite). Invites work whatever ACF_ALLOW_SIGNUP and the allowed domains say: they are how a
closed server takes people in.

Someone who signs up with an address at one of the allowed domains gets no account yet: they get an emailed link
(a row with the name and password hash they chose, made by no one). Opening it, with that password, makes the
member account and signs them in, so an account at a company address always belongs to whoever reads its mail.

Only a token's SHA-256 is stored, so a link is shown once (and emailed, when ACF_SMTP_* is set). An address gets a
new invite by a new invite, which revokes its pending ones. Rows stay after use so an old link can say what became
of it. Trying links and sending sign-up emails are rate limited through the bus, so the limits hold across app
processes.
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
from acf.admin import Refused, lock, record
from acf.auth import Role, active, hash_password, rank, signup_refusal, verify_password
from acf.db import ORG_ID, Invite, Organization, User, session_scope, utcnow

Status = Literal["pending", "accepted", "revoked", "expired"]
InviteRole = Literal["member", "admin"]  # never owner
NEEDS: dict[str, Role] = {"member": "admin", "admin": "owner"}  # who may make an invite with that role, and keep it
DAYS = 7  # how long an invite works, unless the admin chooses
MAX_DAYS = 30
SIGNUP_HOURS = 24  # how long a sign-up's confirmation link works
WINDOW = 600.0  # seconds: the rate limits below count within this window
TOKEN_TRIES = 10  # requests with one link
ADDRESS_FAILURES = 20  # links that match nothing, from one client address; past it, that address gets no answer
SIGNUP_EMAILS = 3  # sign-up emails to one address
SIGNUP_ADDRESS = 30  # sign-up emails from one client address (a whole office may share it)
TOO_MANY = "Too many tries. Wait a few minutes, then try again."
NOT_VALID = "This link isn't valid. Check that you copied all of it, or ask an admin for a new invite."
NO_LONGER_VALID = "This invite is no longer valid. Ask an admin for a new one."
SIGNUPS_CLOSED = "Sign-ups for this address are closed now. Ask an admin for an invite."
WRONG_PASSWORD = "That isn't the password you chose when you signed up."
REFUSAL: dict[Status, str] = {
    "accepted": "This invite has already been used. Sign in with its email address instead.",
    "revoked": "This invite was cancelled. Ask an admin for a new one.",
    "expired": "This invite has expired. Ask an admin for a new one.",
}
SIGNUP_REFUSAL: dict[Status, str] = {
    "accepted": "This address is already confirmed. Sign in instead.",
    "revoked": "This sign-up was cancelled. Sign up again to get a new link.",
    "expired": "This link has expired. Sign up again to get a new one.",
}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() + "Z" if dt else None


def is_signup(inv: Invite) -> bool:
    return inv.password_hash is not None


def status(inv: Invite, now: datetime) -> Status:
    if inv.accepted_at is not None:
        return "accepted"
    if inv.revoked_at is not None:
        return "revoked"
    return "expired" if inv.expires_at <= now else "pending"


def _refusal(inv: Invite, state: Status) -> str:
    return (SIGNUP_REFUSAL if is_signup(inv) else REFUSAL)[state]


def link(token: str, signup: bool = False) -> str:
    """In the fragment, so the token stays out of server logs and Referer headers."""
    return f"{config.settings.public_url}/{'confirm' if signup else 'invite'}#{token}"


def _pending(db: Session):
    return db.query(Invite).filter(
        Invite.accepted_at.is_(None), Invite.revoked_at.is_(None), Invite.expires_at > utcnow()
    )


def _invites(db: Session):
    """Pending invites made by admins (not sign-ups waiting for their address to be confirmed)."""
    return _pending(db).filter(Invite.password_hash.is_(None))


def _revoke(db: Session, invite_id: int) -> bool:
    """Revoke the invite if it is still pending, in one conditional update: an accept that commits first wins."""
    now = utcnow()
    changed = (
        db.query(Invite)
        .filter(
            Invite.id == invite_id,
            Invite.accepted_at.is_(None),
            Invite.revoked_at.is_(None),
            Invite.expires_at > now,
        )
        .update({Invite.revoked_at: now}, synchronize_session=False)
    )
    return changed > 0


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
    rows = _invites(db).order_by(Invite.created_at.desc(), Invite.id.desc()).limit(500).all()
    ids = {i.created_by for i in rows if i.created_by}
    people = db.query(User.id, User.name, User.email).filter(User.id.in_(ids))
    names = {uid: name or email for uid, name, email in people}
    return [view(i, names) for i in rows]


# ------------------------------------------------------------------ admins (the caller commits; blocking)


def create(db: Session, actor: User, email: str, role: InviteRole, days: int) -> tuple[Invite, str]:
    """A new invite and its token (256 random bits), which is not kept. Under lock(), so of two invites for one
    address made at once, the second replaces the first."""
    lock(db)
    db.refresh(actor)  # as it is now: a role taken away meanwhile counts
    if active(actor) is None or rank(actor.role) < rank(NEEDS[role]):
        msg = "Only an owner can invite an admin." if role == "admin" else "Only admins can invite people."
        raise Refused(403, msg)
    if db.query(User.id).filter(User.email == email).first():
        raise Refused(409, f"{email} already has an account.")
    for old in _invites(db).filter(Invite.email == email).all():
        if _revoke(db, old.id):
            record(db, actor, "invite_revoked", email, reason="replaced by a new invite")
    token = secrets.token_urlsafe(32)
    now = utcnow()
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
    if inv is None or is_signup(inv):
        raise Refused(404, "Invite not found.")
    if not _revoke(db, inv.id):
        raise Refused(409, "This invite is no longer pending.")
    record(db, actor, "invite_revoked", inv.email, role=inv.role)


def revoke_made_by(db: Session, actor: User, inviter: User, reason: str, role: str | None = None) -> None:
    """Revoke the pending invites `inviter` made that they may no longer make: all of them, or, given their new
    `role`, those that need a higher one. Part of the change that takes their access away (admin.change)."""
    for inv in _invites(db).filter(Invite.created_by == inviter.id).all():
        if role is not None and rank(role) >= rank(NEEDS[inv.role]):
            continue
        if _revoke(db, inv.id):
            record(db, actor, "invite_revoked", inv.email, role=inv.role, reason=reason)


async def send(inv: Invite, token: str, inviter: User) -> str | None:
    """Email the link (best-effort, in a worker thread). Returns None once sent, else why it wasn't."""
    by = " ".join((inviter.name or inviter.email).split())  # no line breaks in the subject
    team = await asyncio.to_thread(_team_name) or "their team"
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
        return org.name if org and org.name else ""


def _mark_emailed(invite_id: int) -> None:
    with session_scope() as db:
        db.query(Invite).filter(Invite.id == invite_id).update({Invite.emailed_at: utcnow()})


# ------------------------------------------------------------------ signing up with a company address


def new_account(db: Session, email: str, name: str, password_hash: str, role: str) -> User:
    """Insert an account. The unique email decides between two tries at once (a sign-up and an invite)."""
    user = User(email=email, name=name.strip() or email.split("@")[0], password_hash=password_hash, role=role)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        raise Refused(409, f"An account with {email} already exists. Sign in instead.") from None
    return user


def request_signup(db: Session, email: str, name: str, password: str) -> tuple[Invite, str]:
    """A sign-up waiting for its address to be confirmed, and the token of its link. Blocking (it hashes the
    password). Earlier ones for the address stay: each needs the password it was made with."""
    token = secrets.token_urlsafe(32)
    now = utcnow()
    inv = Invite(
        org_id=ORG_ID,
        token_hash=_hash(token),
        email=email,
        role="member",
        created_by=None,
        created_at=now,
        expires_at=now + timedelta(hours=SIGNUP_HOURS),
        name=name.strip() or email.split("@")[0],
        password_hash=hash_password(password),
    )
    db.add(inv)
    db.flush()
    return inv, token


async def signup_limit(address: str, email: str) -> None:
    """Refuse a sign-up that would send one email too many, to this address or from this client. Reads only."""
    b = bus.current()
    if (
        await b.hits(f"signup-from:{address}", WINDOW, 0) >= SIGNUP_ADDRESS
        or await b.hits(f"signup-to:{email}", WINDOW, 0) >= SIGNUP_EMAILS
    ):
        raise Refused(429, TOO_MANY)


async def send_confirmation(address: str, inv: Invite, token: str) -> str | None:
    """Email a sign-up its link, counting it against the client and the address. None once sent, else why not.
    Nothing the person typed goes in the email, so it can't carry someone else's words to that inbox."""
    b = bus.current()
    await b.hits(f"signup-from:{address}", WINDOW)
    await b.hits(f"signup-to:{inv.email}", WINDOW)
    team = await asyncio.to_thread(_team_name)
    expires = f"{inv.expires_at.day} {inv.expires_at:%B %Y, %H:%M} UTC"
    body = (
        f"Someone signed up for AI Chatbot Framework{f' at {team}' if team else ''} with this email address.\n\n"
        f"If it was you, open this link to confirm it and finish signing up:\n{link(token, signup=True)}\n\n"
        f"You'll be asked for the password you chose. The link works once, until {expires}.\n"
        "If it wasn't you, ignore this email: no account is made without the link.\n"
    )
    error = await mailer.send(inv.email, "Confirm your email address for AI Chatbot Framework", body)
    if error is None:
        await asyncio.to_thread(_mark_emailed, inv.id)
    return error


# ------------------------------------------------------------------ the person with the link


def _no_longer_valid(db: Session, inv: Invite) -> str | None:
    """Why a pending link can't be used now: its inviter may no longer make it, or sign-ups closed to its address."""
    if is_signup(inv):
        return SIGNUPS_CLOSED if signup_refusal(db, inv.email) else None
    by = active(db.get(User, inv.created_by)) if inv.created_by else None
    if by is None or rank(by.role) < rank(NEEDS[inv.role]):
        return NO_LONGER_VALID
    return None


def find(db: Session, token: str) -> Invite:
    """The usable invite for `token`; Refused 404 for an unknown link, 410 for one that can't be used."""
    digest = _hash(token)
    inv = db.query(Invite).filter(Invite.token_hash == digest).first()
    if inv is None or not hmac.compare_digest(inv.token_hash, digest):
        raise Refused(404, NOT_VALID)
    state = status(inv, utcnow())
    if state != "pending":
        raise Refused(410, _refusal(inv, state))
    if why := _no_longer_valid(db, inv):
        raise Refused(410, why)
    return inv


def describe(db: Session, inv: Invite) -> dict[str, Any]:
    """What the page shows before the person finishes."""
    by = db.get(User, inv.created_by) if inv.created_by else None
    return {
        "kind": "signup" if is_signup(inv) else "invite",
        "email": inv.email,
        "name": inv.name,
        "role": inv.role,
        "expires_at": _iso(inv.expires_at),
        "invited_by": (by.name or by.email) if by else None,
    }


def accept(db: Session, token: str, name: str, password: str) -> User:
    """Create the account: an invite's with the name and password given now, a sign-up's with the ones it was made
    with (and only given that password). The row is claimed by a conditional update, so of two tries at once one
    wins, and an account that exists already rolls the claim back."""
    inv = find(db, token)
    if is_signup(inv):
        assert inv.password_hash is not None
        if not verify_password(password, inv.password_hash):
            raise Refused(403, WRONG_PASSWORD)
        name, password_hash = inv.name or "", inv.password_hash
    else:
        password_hash = hash_password(password)
    now = utcnow()
    claimed = (
        db.query(Invite)
        .filter(
            Invite.id == inv.id,
            Invite.accepted_at.is_(None),
            Invite.revoked_at.is_(None),
            Invite.expires_at > now,
        )
        .update({Invite.accepted_at: now}, synchronize_session=False)
    )
    if not claimed:  # used, revoked or expired since find(): say which
        db.refresh(inv)
        state = status(inv, now)
        raise Refused(410, _refusal(inv, "expired" if state == "pending" else state))
    user = new_account(db, inv.email, name, password_hash, inv.role)
    db.query(Invite).filter(Invite.id == inv.id).update({Invite.user_id: user.id}, synchronize_session=False)
    if not is_signup(inv):
        by = db.get(User, inv.created_by) if inv.created_by else None
        record(db, user, "invite_accepted", user, role=inv.role, invited_by=by.email if by else None)
    return user


def _known(token: str) -> bool:
    with session_scope() as db:
        return db.query(Invite.id).filter(Invite.token_hash == _hash(token)).first() is not None


async def attempt[T](address: str, token: str, work: Callable[[], T]) -> T:
    """Run `work` in a worker thread (it may hash a password). A link that matches nothing counts against the
    client address; past ADDRESS_FAILURES such links, the address gets 429 for them, and nothing more is counted.
    A link that matches a row is never refused for its address (an office shares one), only after TOKEN_TRIES."""
    b = bus.current()
    failures = f"invite-failures:{address}"
    over = await b.hits(failures, WINDOW, 0) >= ADDRESS_FAILURES
    if not await asyncio.to_thread(_known, token):
        if over:
            raise Refused(429, TOO_MANY)
        await b.hits(failures, WINDOW)
        raise Refused(404, NOT_VALID)
    if await b.hits(f"invite-tries:{_hash(token)}", WINDOW) > TOKEN_TRIES:
        raise Refused(429, TOO_MANY)
    return await asyncio.to_thread(work)
