"""Email + password accounts with cookie sessions. Standard library crypto only."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from acf import config, logs
from acf.db import AcpToken, AuthSession, User, get_db, utcnow

COOKIE = "acf_session"
SESSION_DAYS = 30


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


def set_password(db: Session, user: User, password: str, keep: str | None = None) -> None:
    """Replace the user's password and sign out every session made with the old one, except `keep` (a token)."""
    user.password_hash = hash_password(password)
    sessions = db.query(AuthSession).filter(AuthSession.user_id == user.id)
    if keep:
        sessions = sessions.filter(AuthSession.token_hash != _token_hash(keep))
    sessions.delete(synchronize_session=False)


def ensure_admin(db: Session) -> User | None:
    """Create the main account from ACF_ADMIN_* (if set), or reset its password when ACF_ADMIN_PASSWORD changes.

    A password changed in the app stays until ACF_ADMIN_PASSWORD itself changes: `admin_password_hash` records
    the value last applied, so a restart doesn't undo it, and a new value is still the way back in.
    """
    s = config.settings
    if not s.admin_email:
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
        user.admin_password_hash = user.password_hash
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


def user_for_session(db: Session, token: str) -> User | None:
    row = db.get(AuthSession, _token_hash(token))
    if not row or row.expires_at < utcnow():
        return None
    return db.get(User, row.user_id)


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
    row.last_used_at = utcnow()
    return db.get(User, row.user_id)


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
    return user
