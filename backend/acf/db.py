"""Database models (SQLite by default) and session helpers."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Connection,
    DateTime,
    Engine,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    false,
    inspect,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.types import TypeDecorator

from acf import config, secrets_box

log = logging.getLogger("acf.db")


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class EncryptedText(TypeDecorator):
    """Text encrypted at rest (acf.secrets_box); code reads and writes plain strings."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return secrets_box.encrypt(value)

    def process_result_value(self, value, dialect):
        return secrets_box.decrypt(value)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


ORG_ID = 1  # one company per install: the organizations table has this one row (made by migration 0007)


class Organization(Base):
    """The company this install serves: the root of tenancy. `settings` is extended by later features
    (allowed_domains: the email domains that may sign up, see acf.auth.signup_mode; budgets); secrets go in
    EncryptedText columns, never in it."""

    __tablename__ = "organizations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")  # IANA name
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    oidc_issuer: Mapped[str | None] = mapped_column(String(500), nullable=True)
    oidc_client_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    oidc_client_secret: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    oidc_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    # The main account only: a hash of the ACF_ADMIN_PASSWORD last applied (see acf.auth.ensure_admin).
    admin_password_hash: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Nullable so the previous release, which doesn't set it, keeps working in a rolling deploy: null is the one org.
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id"), nullable=True, default=ORG_ID)
    role: Mapped[str] = mapped_column(String(16), default="member", server_default="member")  # acf.auth.ROLES
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # deactivated by an admin
    # Set by an admin's password reset: the next sign-in must choose a new password before anything else.
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # stamped at most every few minutes
    # Their monthly budget in micro-dollars, set by an admin; null = the company's default (see acf.budget).
    budget_micros: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    oidc_sub: Mapped[str | None] = mapped_column(String(300), nullable=True, index=True)
    # Per-user model settings (see acf.models); empty values fall back to server defaults.
    # The default model: provider + model id (empty model = the server's default model).
    llm_provider: Mapped[str] = mapped_column(String(64), default="")
    llm_model: Mapped[str] = mapped_column(Text, default="")
    llm_effort: Mapped[str] = mapped_column(String(16), default="")
    # JSON {provider: {"api_key": …, "base_url": …}}: the user's key and address for each provider.
    llm_connections: Mapped[str] = mapped_column(EncryptedText, default="{}")
    # {model key: {"enabled": bool, "context_window": int, "custom": bool}}: the user's model list.
    llm_models: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    mcp_config: Mapped[str] = mapped_column(EncryptedText, default='{\n  "mcpServers": {}\n}\n')


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class AcpToken(Base):
    """The optional access token external ACP clients use (one per user, stored hashed)."""

    __tablename__ = "acp_tokens"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    hint: Mapped[str] = mapped_column(String(16), default="")  # last characters, shown in Settings
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Project(Base):
    """A named piece of ongoing work: instructions for the agent and, optionally, a folder in the workspace.
    Chats and tasks belong to it through their project_id (see acf.projects)."""

    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(500), default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    folder: Mapped[str] = mapped_column(String(500), default="")  # relative to the workspace; "" = none
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Chat(Base):
    __tablename__ = "chats"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="New chat")
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    # The project this chat belongs to. Like parent_id it has no foreign key; deleting a project clears it.
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # A sub-agent's session: the chat whose run started it. Kept out of chat lists, read-only, deleted with it
    # (by the API: no foreign key, as adding one to an existing SQLite table means copying the table).
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # The model ("provider:model") and effort this chat runs on; "" = the user's default.
    model: Mapped[str] = mapped_column(String(300), default="")
    effort: Mapped[str] = mapped_column(String(16), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Message(Base):
    """One message in provider-neutral form.

    role: user | assistant | tool | summary | note (a background review's record; not sent to the model)
    A background command's output is a user-role note (the model reads it as a message) that carries the
    job id in raw.background and the tool call that started it in tool_call_id.
    assistant messages may carry tool_calls [{id, name, arguments}] and the provider's raw content
    blocks (kept verbatim so they can be replayed unchanged on the next request).
    """

    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20))  # user | assistant | tool | summary | note
    content: Mapped[str] = mapped_column(Text, default="")
    tool_calls: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    tool_call_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_error: Mapped[bool] = mapped_column(Boolean, default=False)
    raw: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def background(self) -> str | None:
        """Background job id: on the tool result that started it, and on the user-role note with its output."""
        return (self.raw or {}).get("background") if self.role in ("tool", "user") else None

    @property
    def learned(self) -> dict[str, Any] | None:
        """On a review's note: what it changed ("skills/<name>" or "memory.md", added or updated) and whether
        that can be undone or was."""
        raw = self.raw or {}
        if self.role != "note" or not raw.get("learned"):
            return None
        undone = bool(raw.get("undone"))
        return {"changes": raw["learned"], "can_undo": "before" in raw and not undone, "undone": undone}

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role,
            "content": self.content,
            "tool_calls": self.tool_calls or [],
            "tool_call_id": self.tool_call_id,
            "name": self.name,
            "is_error": self.is_error,
            "duration_ms": (self.raw or {}).get("duration_ms") if self.role == "tool" or self.background else None,
            "background": self.background,
            "agent": (self.raw or {}).get("agent") if self.role == "tool" else None,
            "learned": self.learned,
            "created_at": self.created_at.isoformat() + "Z",
        }


class Task(Base):
    __tablename__ = "tasks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    prompt: Mapped[str] = mapped_column(Text)
    schedule: Mapped[str] = mapped_column(String(100))  # 5-field cron expression; "" for a one-off task
    run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # one-off: when, naive UTC
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_status: Mapped[str] = mapped_column(String(20), default="")  # ok | error | running | stopped | blocked: budget
    last_chat_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # its runs are chats in it
    # The model ("provider:model") its runs use; "" = the user's default. E.g. a small local model for background jobs.
    model: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AdminEvent(Base):
    """The admin log: one row per change an admin (or the server, actor_id null) made to an account.
    `details` holds the emails as they were, so the row still reads after an account is deleted."""

    __tablename__ = "admin_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=ORG_ID)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action: Mapped[str] = mapped_column(String(40))  # acf.admin.Action
    target_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Invite(Base):
    """An invite link for one email address (see acf.invites). Only the token's hash is kept: the link is shown
    once. Rows stay after they are used or revoked, so an old link can say what became of it."""

    __tablename__ = "invites"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=ORG_ID, server_default="1")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    role: Mapped[str] = mapped_column(String(16))  # "member" or "admin": an invite never grants owner
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # A sign-up waiting for its address to be confirmed has the name and password hash it was made with (never
    # the password). Null for an admin's invite: its person chooses both when they accept.
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(300), nullable=True)


class OidcLogin(Base):
    """Short-lived PKCE + state + nonce challenge for one OIDC SSO sign-in redirect."""

    __tablename__ = "oidc_logins"
    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(128))
    code_verifier: Mapped[str] = mapped_column(String(128))
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class BudgetRequest(Base):
    """A request from a user for extra budget in one month ('YYYY-MM' in the organization's timezone).
    Approved requests top up `budget.allowance()` for that month."""

    __tablename__ = "budget_requests"
    __table_args__ = (
        Index("ix_budget_requests_org_status", "org_id", "status", "created_at"),
        Index("ix_budget_requests_user_month", "user_id", "month", "status"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=ORG_ID, server_default="1")
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    month: Mapped[str] = mapped_column(String(7))
    amount_micros: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(500), default="", server_default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    auto_approved: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    decision_note: Mapped[str] = mapped_column(String(500), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Notification(Base):
    """In-app notifications for budget requests, approvals, and declines."""

    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_user_read", "user_id", "read_at", "created_at"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=ORG_ID, server_default="1")
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(500), default="", server_default="")
    link: Mapped[str] = mapped_column(String(200), default="", server_default="")
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class OAuthToken(Base):
    """OAuth state for one (user, MCP server) pair."""

    __tablename__ = "oauth_tokens"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    server_name: Mapped[str] = mapped_column(String(200))
    server_url: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")  # authorization server metadata
    client_json: Mapped[str] = mapped_column(EncryptedText, default="{}")  # registered client info
    tokens_json: Mapped[str] = mapped_column(EncryptedText, default="{}")
    pending_state: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    pending_verifier: Mapped[str | None] = mapped_column(String(200), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    def get(self, attr: str) -> dict[str, Any]:
        return json.loads(getattr(self, attr) or "{}")

    def put(self, attr: str, value: dict[str, Any]) -> None:
        setattr(self, attr, json.dumps(value))


class UsageEvent(Base):
    """The spending ledger: one row per model call (see acf.usage). Rows outlive the user, chat and task they
    name, so those ids carry no foreign key. The four token counts are disjoint: input_tokens is the input
    that was neither read from nor written to the provider's cache."""

    __tablename__ = "usage_events"
    __table_args__ = (
        Index("ix_usage_events_user_id_at", "user_id", "at"),
        Index("ix_usage_events_org_id_at", "org_id", "at"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=ORG_ID, server_default="1")
    user_id: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # chat | subagent | task | review | title | compaction | home | decision
    source: Mapped[str] = mapped_column(String(20))
    chat_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(300))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_micros: Mapped[int] = mapped_column(BigInteger, default=0)  # millionths of a dollar
    estimated: Mapped[bool] = mapped_column(Boolean, default=False)  # the provider reported no usage
    billed: Mapped[bool] = mapped_column(Boolean, default=True)  # False: the user's own key paid
    # The model had no price: a billed call cost the fallback rates (acf.prices.fallback_price).
    unpriced: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class SpendMonth(Base):
    """Billed spend per (user, month 'YYYY-MM' in the organization's timezone). Upserted in the same
    transaction as each billed UsageEvent so budget checks read one row instead of scanning usage_events."""

    __tablename__ = "spend_months"
    __table_args__ = (Index("ix_spend_months_org_month", "org_id", "month"),)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    month: Mapped[str] = mapped_column(String(7), primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id"), default=ORG_ID, server_default="1")
    cost_micros: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class ModelPrice(Base):
    """An admin's price for a model, in micro-dollars per million tokens; it replaces the default in
    acf.models.PRICES (see acf.prices)."""

    __tablename__ = "model_prices"
    model: Mapped[str] = mapped_column(String(300), primary_key=True)  # "provider:model"
    input_micros: Mapped[int] = mapped_column(BigInteger)
    output_micros: Mapped[int] = mapped_column(BigInteger)
    cache_read_micros: Mapped[int] = mapped_column(BigInteger)
    cache_write_micros: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_by: Mapped[int | None] = mapped_column(Integer, nullable=True)  # a user id


class HomeState(Base):
    """Per-user Home refresh state, connected app summary, and dismissed native item keys."""

    __tablename__ = "home_state"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="idle", server_default="idle")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str] = mapped_column(String(300), default="", server_default="")
    apps_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")
    dismissed_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")


class HomeItem(Base):
    """Messages waiting for a reply, calendar events, and routine ideas saved by Home refresh."""

    __tablename__ = "home_items"
    __table_args__ = (
        UniqueConstraint("user_id", "kind", "key", name="uq_home_items_user_kind_key"),
        Index("ix_home_items_user_kind_status", "user_id", "kind", "status"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # message | event | idea
    key: Mapped[str] = mapped_column(String(200))
    thread: Mapped[str] = mapped_column(String(200), default="", server_default="")
    server: Mapped[str] = mapped_column(String(40), default="", server_default="")
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    data: Mapped[str] = mapped_column(EncryptedText, default="{}")
    sort_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    chat_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


_engine = None
_SessionLocal: sessionmaker[Session] | None = None


def normalize_url(url: str) -> str:
    """Accept plain postgres:// / postgresql:// URLs and use the psycopg 3 driver for them."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


BASELINE_REVISION = "0001"  # the schema as `create_all` made it before migrations existed
STARTUP_LOCK = 0x41434600  # pg_advisory_xact_lock key ("ACF\0") for schema and startup writes


class SchemaOutOfDate(RuntimeError):
    pass


def lock_startup(conn: Connection) -> None:
    """Wait for any other process (on any host) that is migrating or starting up, and hold the turn until
    this transaction ends, which a crash ends too. SQLite needs none: one file, one host, one process."""
    if conn.dialect.name == "postgresql":
        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": STARTUP_LOCK})


def _alembic_config():
    from importlib.resources import files

    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(files("acf") / "migrations"))
    return cfg


def migrate(engine=None) -> None:
    """Bring the schema up to date with the migrations in acf/migrations (Alembic), in one transaction that
    concurrent runs take turns on. A database made by an older version, before migrations existed, is
    marked as the baseline first and then upgraded."""
    from alembic import command
    from alembic.migration import MigrationContext
    from alembic.script import ScriptDirectory

    engine = engine or _engine
    assert engine is not None
    cfg = _alembic_config()
    with engine.begin() as conn:
        if conn.dialect.name == "sqlite":
            # pysqlite runs DDL outside the transaction (a failure would stay half done); IMMEDIATE takes the
            # write lock now, so processes starting together on one file wait instead of hitting a stale snapshot.
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        lock_startup(conn)
        cfg.attributes["connection"] = conn
        tables = set(inspect(conn).get_table_names())
        if "users" in tables and "alembic_version" not in tables:
            command.stamp(cfg, BASELINE_REVISION)
        current = MigrationContext.configure(conn).get_current_revision()
        if _newer_than_this_version(current, ScriptDirectory.from_config(cfg)):
            return
        command.upgrade(cfg, "head")


def schema_revision(engine: Engine) -> str | None:
    from alembic.migration import MigrationContext

    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def _newer_than_this_version(current: str | None, script) -> bool:
    """A revision this version doesn't know comes from a newer version: in a rolling deploy its migrations
    have run while this version's processes still restart and scale up. They start on it, which is safe
    because a release's migrations keep the previous release working (expand/contract, see README)."""
    if current is None or current in {s.revision for s in script.walk_revisions()}:
        return False
    log.warning(
        "The database schema is at revision %s, which this version doesn't know (its newest is %s): "
        "a newer version has migrated it. Starting on it without migrating.",
        current,
        script.get_current_head(),
    )
    return True


def check_schema(engine: Engine) -> None:
    """Raise SchemaOutOfDate unless the database is at this version's newest migration, or a newer one."""
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(_alembic_config())
    head = script.get_current_head()
    current = schema_revision(engine)
    if current != head and not _newer_than_this_version(current, script):
        raise SchemaOutOfDate(
            f"The database schema is at revision {current or 'none'} and this version needs {head}. "
            "Run `acf-migrate` first, or set ACF_MIGRATE_ON_START=true."
        )


def _make_engine(url: str) -> Engine:
    url = normalize_url(url)
    kwargs: dict[str, Any] = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    else:
        kwargs.update(pool_pre_ping=True, pool_size=10, max_overflow=20)
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _pragma(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    return engine


def init_db() -> None:
    """Connect, then migrate the schema, or with ACF_MIGRATE_ON_START=false check that `acf-migrate` did.
    PostgreSQL in Docker deployments; SQLite for quick local runs."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = _make_engine(config.settings.db_url)
    if config.settings.migrate_on_start:
        migrate(_engine)
    else:
        check_schema(_engine)
    _SessionLocal = sessionmaker(_engine, expire_on_commit=False)
    encrypt_existing()


def main() -> None:
    """`acf-migrate`: bring the database schema up to date and exit. Run it before the app starts when the
    app runs with ACF_MIGRATE_ON_START=false (a Kubernetes Job, the `migrate` compose service)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)
    engine = _make_engine(config.settings.db_url)
    secrets_box.may_create_key = False
    try:
        migrate(engine)
        logging.getLogger("acf.migrate").info("Database schema is at revision %s", schema_revision(engine))
    except secrets_box.SecretKeyError as e:
        raise SystemExit(str(e)) from None
    finally:
        engine.dispose()


# Columns holding secrets: (table, column) pairs typed EncryptedText.
SECRET_COLUMNS = [
    (table.name, col.name)
    for table in Base.metadata.sorted_tables
    for col in table.columns
    if isinstance(col.type, EncryptedText)
]


def encrypt_existing() -> int:
    """Encrypt secrets stored in plain text by earlier versions, and refuse to start with the wrong key.
    Returns the number of values encrypted."""
    assert _engine is not None
    done = 0
    with _engine.begin() as conn:
        lock_startup(conn)  # processes starting together would update the same rows, in any order
        for table, col in SECRET_COLUMNS:
            rows = conn.execute(text(f"SELECT id, {col} FROM {table} WHERE {col} IS NOT NULL AND {col} != ''"))
            checked = False
            for row_id, value in rows.fetchall():
                if value.startswith(secrets_box.PREFIX):
                    if not checked:
                        secrets_box.decrypt(value)  # raises SecretKeyError for the wrong key
                        checked = True
                    continue
                conn.execute(
                    text(f"UPDATE {table} SET {col} = :v WHERE id = :id"),
                    {"v": secrets_box.encrypt(value), "id": row_id},
                )
                done += 1
    return done


def ping() -> None:
    """Raise if the database does not answer a trivial query."""
    assert _engine is not None, "init_db() not called"
    with _engine.connect() as conn:
        conn.execute(text("SELECT 1"))


@contextmanager
def session_scope() -> Iterator[Session]:
    assert _SessionLocal is not None, "init_db() not called"
    s = _SessionLocal()
    try:
        yield s
        s.commit()
    except BaseException:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    """Request DB session. Use as `Depends(get_db, scope="function")` so the commit happens before the
    response is sent: with the default scope a client could act on the reply before its writes land."""
    with session_scope() as s:
        yield s
