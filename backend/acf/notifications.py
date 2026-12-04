"""In-app notifications stored in the database so every process sees them."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from acf.db import ORG_ID, Notification, User, utcnow


def push(db: Session, user_id: int, kind: str, title: str, body: str = "", link: str = "") -> None:
    db.add(
        Notification(
            org_id=ORG_ID,
            user_id=user_id,
            kind=kind,
            title=title[:200],
            body=body[:500],
            link=link[:200],
        )
    )


def notify_admins(
    db: Session, kind: str, title: str, body: str = "", link: str = "", exclude_user_id: int | None = None
) -> None:
    """Send a notification to every active admin and owner."""
    q = db.query(User.id).filter(User.org_id == ORG_ID, User.disabled_at.is_(None), User.role.in_(("admin", "owner")))
    if exclude_user_id is not None:
        q = q.filter(User.id != exclude_user_id)
    for (uid,) in q.all():
        push(db, uid, kind, title, body, link)


def as_dict(n: Notification) -> dict[str, Any]:
    return {
        "id": n.id,
        "kind": n.kind,
        "title": n.title,
        "body": n.body,
        "link": n.link,
        "read_at": n.read_at.isoformat() + "Z" if n.read_at else None,
        "created_at": n.created_at.isoformat() + "Z",
    }


def list_for(db: Session, user_id: int, limit: int = 30) -> dict[str, Any]:
    rows = (
        db.query(Notification)
        .filter(Notification.user_id == user_id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
        .all()
    )
    unread = int(
        db.query(func.count(Notification.id))
        .filter(Notification.user_id == user_id, Notification.read_at.is_(None))
        .scalar()
        or 0
    )
    return {"notifications": [as_dict(r) for r in rows], "unread": unread}


def mark_read(db: Session, user_id: int, notification_id: int | None = None) -> None:
    q = db.query(Notification).filter(Notification.user_id == user_id, Notification.read_at.is_(None))
    if notification_id is not None:
        q = q.filter(Notification.id == notification_id)
    q.update({Notification.read_at: utcnow()}, synchronize_session=False)
