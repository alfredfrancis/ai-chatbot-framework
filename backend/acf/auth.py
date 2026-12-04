"""Email + password accounts with cookie sessions. Standard library crypto only."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from collections.abc import Callable
from datetime import timedelta
from typing import Literal

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from acf import config, logs, mailer
from acf.db import ORG_ID, AcpToken, AdminEvent, AuthSession, Organization, User, get_db, session_scope, utcnow

log = logging.getLogger("acf.auth")
COOKIE = "acf_session"
SESSION_DAYS = 30
SEEN_EVERY = timedelta(minutes=5)  # how stale users.last_seen_at may get before a request stamps it again

Role = Literal["member", "admin", "owner"]
ROLES: tuple[Role, ...] = ("member", "admin", "owner")  # lowest to highest: each may do what the ones before can


def rank(role: str) -> int:
    return ROLES.index(role) if role in ROLES else 0


def active(user: User | None) -> User | None:
    """The user, unless missing or deactivated: a deactivated account signs in nowhere."""
    return user if user is not None and user.disabled_at is None else None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
    return hmac.compare_digest(digest.hex(), digest_hex)


# The characters an address may have (RFC 5322's dot-atom, ASCII): nothing that separates addresses or starts a
# comment in a mail header (, ; < > " ( ) and spaces), and no NUL (PostgreSQL refuses it in text).
EMAIL = re.compile(
    r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]+@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
)


def normal_email(raw: str) -> str | None:
    """The address in lower case, or None when it isn't one (it goes in mail headers, one recipient each)."""
    email = raw.strip().lower()
    return email if EMAIL.fullmatch(email) else None


# Who may create an account themselves (invites always work):
# - "open": anyone (ACF_ALLOW_SIGNUP on, no domains listed);
# - "domains": addresses whose domain is in organizations.settings.allowed_domains (ACF_ALLOW_SIGNUP on), each
#   confirmed by an emailed link before the account exists (acf.invites);
# - "closed": no one (ACF_ALLOW_SIGNUP off, or domains listed without email to confirm them), except the first
#   account on an empty server.
SignupMode = Literal["open", "domains", "closed"]


def allowed_domains(db: Session) -> list[str]:
    org = db.get(Organization, ORG_ID)
    return list((org.settings or {}).get("allowed_domains") or []) if org else []


def signup_mode(domains: list[str]) -> SignupMode:
    if not config.settings.allow_signup:
        return "closed"
    if not domains:
        return "open"
    return "domains" if mailer.configured() else "closed"


def signup_refusal(db: Session, email: str) -> str | None:
    """Why `email` may not sign up on its own, or None when it may. The first account on a server always may."""
    if db.query(User.id).first() is None:
        return None
    domains = allowed_domains(db)
    mode = signup_mode(domains)
    if mode == "closed":
        return "Sign-ups are closed on this server. Ask an admin for an invite."
    if mode == "domains" and email.rsplit("@", 1)[1] not in domains:
        listed = ", ".join(domains)
        return f"Only email addresses at {listed} can sign up here. Ask an admin for an invite."
    return None


def ensure_org(db: Session) -> None:
    """The one organization row. Migration 0008 makes it; a schema built without migrations (create_all) has none."""
    if db.get(Organization, ORG_ID) is None:
        db.add(Organization(id=ORG_ID))
        db.flush()


def _make_owner(db: Session, user: User) -> None:
    db.add(
        AdminEvent(
            actor_id=None,
            action="role_changed",
            target_user_id=user.id,
            details={"target": user.email, "from": user.role, "to": "owner", "by": "server"},
        )
    )
    user.role = "owner"


def set_password(db: Session, user: User, password: str, keep: str | None = None) -> None:
    """Replace the user's password and sign out every session made with the old one, except `keep` (a token)."""
    user.password_hash = hash_password(password)
    sessions = db.query(AuthSession).filter(AuthSession.user_id == user.id)
    if keep:
        sessions = sessions.filter(AuthSession.token_hash != _token_hash(keep))
    sessions.delete(synchronize_session=False)


def ensure_admin(db: Session) -> User | None:
    """At startup: the organization row and main/first owner.

    A password changed in the app stays until ACF_ADMIN_PASSWORD itself changes: `admin_password_hash` records
    the value last applied, so a restart doesn't undo it, and a new value is still the way back in.
    """
    ensure_org(db)
    s = config.settings
    if not s.admin_email:
        has_owner = db.query(User.id).filter(User.role == "owner", User.disabled_at.is_(None)).first()
        oldest = db.query(User).filter(User.disabled_at.is_(None)).order_by(User.created_at, User.id).first()
        if not has_owner and oldest is not None:
            _make_owner(db, oldest)
        return None
    from acf import skills, workspace

    user = db.query(User).filter_by(email=s.admin_email).first()
    if user is None:
        user = User(
            email=s.admin_email,
            name=s.admin_name or s.admin_email.split("@")[0],
            password_hash=hash_password(s.admin_password),
        )
        user.admin_password_hash = user.password_hash
        db.add(user)
        db.flush()
        workspace.workspace_dir(user.id)
        skills.seed(user.id)
    elif not (user.admin_password_hash and verify_password(s.admin_password, user.admin_password_hash)):
        # A new ACF_ADMIN_PASSWORD, or one never recorded (accounts from before admin_password_hash).
        if not verify_password(s.admin_password, user.password_hash):
            set_password(db, user, s.admin_password)
            user.must_change_password = False
        user.admin_password_hash = user.password_hash
    if user.role != "owner":
        _make_owner(db, user)
    if user.disabled_at is not None:
        db.add(
            AdminEvent(
                org_id=ORG_ID,
                actor_id=None,
                action="reactivated",
                target_user_id=user.id,
                details={"target": user.email, "by": "server"},
            )
        )
        user.disabled_at = None
    return user


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    db.add(
        AuthSession(
            token_hash=_token_hash(token),
            user_id=user.id,
            expires_at=utcnow() + timedelta(days=SESSION_DAYS),
        )
    )
    return token


def delete_session(db: Session, token: str) -> None:
    row = db.get(AuthSession, _token_hash(token))
    if row:
        db.delete(row)


def sign_out_everywhere(db: Session, user_id: int, keep: str | None = None) -> None:
    """Delete the user's sessions (all, or all but the token `keep`)."""
    q = db.query(AuthSession).filter(AuthSession.user_id == user_id)
    if keep:
        q = q.filter(AuthSession.token_hash != _token_hash(keep))
    q.delete(synchronize_session=False)


def user_for_session(db: Session, token: str) -> User | None:
    row = db.get(AuthSession, _token_hash(token))
    if not row or row.expires_at < utcnow():
        return None
    return active(db.get(User, row.user_id))


ACP_PREFIX = "acp_"


def create_acp_token(db: Session, user: User) -> str:
    """(Re)issue the user's ACP access token. The previous one stops working."""
    token = ACP_PREFIX + secrets.token_urlsafe(32)
    row = db.get(AcpToken, user.id)
    if row:
        db.delete(row)
        db.flush()
    db.add(AcpToken(user_id=user.id, token_hash=_token_hash(token), hint=token[-4:]))
    return token


def user_for_acp_token(db: Session, token: str) -> User | None:
    if not token.startswith(ACP_PREFIX):
        return None
    row = db.query(AcpToken).filter_by(token_hash=_token_hash(token)).first()
    if not row:
        return None
    user = active(db.get(User, row.user_id))
    if user:
        row.last_used_at = utcnow()
    return user


def seen(user: User) -> None:
    """Stamp when the user was last active (shown to admins), at most every SEEN_EVERY. In a write of its own:
    a request that only reads must not turn its transaction into a write (SQLite refuses one of two that try)."""
    now = utcnow()
    if user.last_seen_at is not None and now - user.last_seen_at < SEEN_EVERY:
        return
    try:
        with session_scope() as db:
            db.query(User).filter(User.id == user.id).update({User.last_seen_at: now}, synchronize_session=False)
    except Exception:  # noqa: BLE001 - a missed stamp is retried by the next request
        log.warning("could not record that user %s was active", user.id, exc_info=True)


# What an account that must choose a new password (after an admin's reset) may still reach.
PASSWORD_PATHS = {"/api/auth/me", "/api/auth/password"}


def request_token(request: Request) -> str | None:
    """The session token a request carries: the cookie, or a bearer token."""
    token = request.cookies.get(COOKIE)
    if not token:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            token = auth[7:]
    return token or None


def current_user(request: Request, db: Session = Depends(get_db, scope="function")) -> User:
    token = request_token(request)
    if not token:
        raise HTTPException(401, "Not signed in")
    user = user_for_session(db, token)
    if not user:
        raise HTTPException(401, "Session expired")
    logs.annotate(user_id=user.id)
    if user.must_change_password and request.url.path not in PASSWORD_PATHS:
        raise HTTPException(403, "Choose a new password first")
    seen(user)
    return user


def require_role(role: Role) -> Callable[..., User]:
    """Dependency for admin routes: the signed-in user, if their role is `role` or higher; 403 otherwise."""

    def check(user: User = Depends(current_user)) -> User:
        if rank(user.role) < rank(role):
            raise HTTPException(403, "Only an owner can do this" if role == "owner" else "Only admins can do this")
        return user

    return check
