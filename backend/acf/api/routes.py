"""HTTP API. Everything is scoped to the signed-in user."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from typing import Annotated, Any, Literal
from urllib.parse import urlencode

import anyio
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from acf import (
    __version__,
    acp,
    admin,
    apps,
    artifacts,
    budget,
    bus,
    config,
    home,
    invites,
    mailer,
    mcp_presets,
    models,
    netguard,
    notifications,
    oauth,
    oidc,
    prices,
    projects,
    scheduler,
    skills,
    usage,
    workspace,
)
from acf import db as database
from acf.agent import loop as agent
from acf.agent import review, transcripts
from acf.auth import (
    COOKIE,
    SESSION_DAYS,
    Role,
    allowed_domains,
    create_acp_token,
    create_session,
    current_user,
    delete_session,
    hash_password,
    normal_email,
    request_token,
    require_role,
    set_password,
    signup_mode,
    signup_refusal,
    verify_password,
)
from acf.db import AcpToken, Chat, Message, Project, Task, User, get_db, session_scope
from acf.mcp_client import ConfigError, McpHub, parse_config
from acf.sandbox import get_sandbox

router = APIRouter(prefix="/api")


def _iso(dt) -> str | None:
    return dt.isoformat() + "Z" if dt else None


# ------------------------------------------------------------------ auth


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=8, max_length=200)
    name: str = Field("", max_length=200)


def _user_dict(u: User) -> dict[str, Any]:
    return {
        "id": u.id,
        "email": u.email,
        "name": u.name,
        "role": u.role,
        "must_change_password": u.must_change_password,
    }


def _set_cookie(resp: Response, token: str) -> None:
    resp.set_cookie(
        COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=config.settings.cookie_secure,
        max_age=SESSION_DAYS * 86400,
        path="/",
    )


_ENTRY_SCRIPT = re.compile(r'<script\b[^>]*\btype="module"[^>]*\bsrc="([^"]+)"')


def web_build() -> str:
    """The web app build this server serves: the entry script of its index.html (a content-hashed name), or ""
    without a built web app. An open tab compares it with the script it loaded, to offer a reload."""
    try:
        html = (config.settings.frontend_dist / "index.html").read_text(errors="replace")
    except OSError:
        return ""
    m = _ENTRY_SCRIPT.search(html)
    return m.group(1) if m else ""


@router.get("/health")
def health() -> dict:
    """Liveness: the process answers, with its version and web build. Never touches the database or the bus."""
    return {"ok": True, "version": __version__, "build": web_build()}


READY_TIMEOUT = 2.0
_probe: asyncio.Task | None = None


async def _check_db() -> None:
    """One probe at a time: a database that hangs must not pile up threads, one per call."""
    global _probe
    if _probe is None or _probe.done() or _probe.get_loop() is not asyncio.get_running_loop():
        _probe = asyncio.ensure_future(asyncio.to_thread(database.ping))
    await asyncio.shield(_probe)


async def _check(name: str, probe) -> tuple[str, str]:
    try:
        await asyncio.wait_for(probe(), READY_TIMEOUT)
        return name, "ok"
    except Exception:  # noqa: BLE001 - any failure, including the timeout, means not ready
        return name, "error"


@router.get("/health/ready")
async def ready(response: Response) -> dict:
    """Readiness: take traffic only when the database and the shared bus answer."""
    checks = dict(await asyncio.gather(_check("db", _check_db), _check("bus", bus.current().ping)))
    if "error" in checks.values():
        response.status_code = 503
    return checks


@router.get("/auth/config")
def auth_config(db: Session = Depends(get_db, scope="function")) -> dict:
    has_users = db.query(User.id).first() is not None
    domains = allowed_domains(db)
    sso = oidc.public_view(db)
    mode = "closed" if (has_users and sso["only"]) else (signup_mode(domains) if has_users else "open")
    return {
        "signup_allowed": mode != "closed",
        "has_users": has_users,
        "signup": mode,
        "allowed_domains": domains,
        "sso": sso,
    }


@router.post("/auth/signup")
async def signup(body: Credentials, request: Request, resp: Response) -> dict:
    email = normal_email(body.email)
    if email is None:
        raise HTTPException(400, "Enter a valid email address")

    def precheck() -> str:
        with session_scope() as db:
            has_users = db.query(User.id).first() is not None
            if has_users and oidc.sso_only(db):
                raise HTTPException(403, "Sign-ups are closed: sign in with SSO instead.")
            if refusal := signup_refusal(db, email):
                raise HTTPException(403, refusal)
            if db.query(User).filter_by(email=email).first():
                raise HTTPException(409, "An account with this email already exists")
            return signup_mode(allowed_domains(db)) if has_users else "open"

    mode = await anyio.to_thread.run_sync(precheck)
    if mode == "domains":
        try:
            await invites.signup_limit(_address(request), email)
        except admin.Refused as e:
            raise _refused(e) from e

        def make_pending() -> tuple[Any, str]:
            with session_scope() as db:
                if refusal := signup_refusal(db, email):
                    raise HTTPException(403, refusal)
                if db.query(User).filter_by(email=email).first():
                    raise HTTPException(409, "An account with this email already exists")
                return invites.request_signup(db, email, body.name, body.password)

        inv, token = await anyio.to_thread.run_sync(make_pending)
        error = await invites.send_confirmation(_address(request), inv, token)
        if error is not None:
            await anyio.to_thread.run_sync(_drop_invite, inv.id)
            raise HTTPException(503, f"Couldn't send the confirmation email. {error}")
        return {"confirm": {"email": email}}

    pw_hash = await anyio.to_thread.run_sync(hash_password, body.password)

    def create_user() -> tuple[dict, str]:
        with session_scope() as db:
            admin.lock(db)  # two first sign-ups at once: only one becomes the owner
            has_users = db.query(User.id).first() is not None
            if refusal := signup_refusal(db, email):
                raise HTTPException(403, refusal)
            if has_users and signup_mode(allowed_domains(db)) != "open":
                raise HTTPException(403, "Sign-ups changed just now. Try again.")
            user = invites.new_account(db, email, body.name, pw_hash, "member" if has_users else "owner")
            workspace.workspace_dir(user.id)
            skills.seed(user.id)
            return _user_dict(user), create_session(db, user)

    try:
        user, token = await anyio.to_thread.run_sync(create_user)
    except admin.Refused as e:
        raise _refused(e) from e
    _set_cookie(resp, token)
    return {"user": user}


def _drop_invite(invite_id: int) -> None:
    with session_scope() as db:
        if row := db.get(invites.Invite, invite_id):
            db.delete(row)


class Login(BaseModel):
    email: str
    password: str


@router.post("/auth/login")
def login(body: Login, resp: Response, db: Session = Depends(get_db, scope="function")) -> dict:
    user = db.query(User).filter_by(email=body.email.strip().lower()).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Wrong email or password")
    if user.disabled_at is not None:
        raise HTTPException(403, "This account is deactivated. Ask an admin to turn it back on.")
    if oidc.sso_only(db) and user.role != "owner":
        raise HTTPException(403, "This company uses single sign-on. Use Sign in with SSO instead.")
    _set_cookie(resp, create_session(db, user))
    return {"user": _user_dict(user)}


def _sso_error_redirect(message: str) -> RedirectResponse:
    resp = RedirectResponse(f"/?{urlencode({'sso_error': message})}", status_code=302)
    resp.delete_cookie(oidc.OIDC_COOKIE, path="/api/auth/sso")
    return resp


@router.get("/auth/sso/start")
async def sso_start() -> RedirectResponse:
    try:
        url, state = await oidc.start()
    except oidc.OidcError as e:
        return _sso_error_redirect(e.message)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(
        oidc.OIDC_COOKIE,
        state,
        httponly=True,
        samesite="lax",
        max_age=int(oidc.LOGIN_TTL.total_seconds()),
        secure=config.settings.cookie_secure,
        path="/api/auth/sso",
    )
    return resp


@router.get("/auth/sso/callback")
async def sso_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    if error:
        return _sso_error_redirect("Single sign-in was cancelled or refused by your provider.")
    if not code or not state:
        return _sso_error_redirect("Missing SSO sign-in response. Try again.")
    try:
        _, session_token = await oidc.finish(code, state, request.cookies.get(oidc.OIDC_COOKIE))
    except oidc.OidcError as e:
        return _sso_error_redirect(e.message)
    resp = RedirectResponse("/", status_code=302)
    resp.delete_cookie(oidc.OIDC_COOKIE, path="/api/auth/sso")
    _set_cookie(resp, session_token)
    return resp


@router.post("/auth/logout")
def logout(request: Request, resp: Response, db: Session = Depends(get_db, scope="function")) -> dict:
    token = request.cookies.get(COOKIE)
    if token:
        delete_session(db, token)
    resp.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me")
def me(user: User = Depends(current_user)) -> dict:
    return {"user": _user_dict(user)}


class PasswordChange(BaseModel):
    new_password: str = Field(min_length=8, max_length=200)
    current_password: str = Field("", max_length=200)  # not asked after an admin's reset: signing in just used it


@router.post("/auth/password")
async def change_password(body: PasswordChange, request: Request, user: User = Depends(current_user)) -> dict:
    """Choose a new password. Signs out every other session, the external apps' access token, and every open
    chat connection (this browser's reconnects with its session)."""

    def change() -> dict:
        with session_scope() as db:
            me = db.get(User, user.id)
            if not me.must_change_password and not verify_password(body.current_password, me.password_hash):
                raise HTTPException(400, "Your current password is wrong")
            if verify_password(body.new_password, me.password_hash):
                raise HTTPException(400, "Choose a password that is different from the one you have now")
            set_password(db, me, body.new_password, keep=request_token(request))
            me.must_change_password = False
            admin.revoke_token(db, me.id)
            return _user_dict(me)

    out = await anyio.to_thread.run_sync(change)
    await acp.sign_out(user.id)
    return {"user": out, "ok": True}


# ------------------------------------------------------------------ invite links (see acf.invites)


class InviteToken(BaseModel):
    token: str = Field(min_length=1, max_length=100)


class InviteAccept(InviteToken):
    name: str = Field("", max_length=200)
    password: str = Field(min_length=8, max_length=200)


def _address(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _invite_lookup(token: str) -> dict:
    with session_scope() as db:
        return invites.describe(db, invites.find(db, token))


@router.post("/invites/lookup")
async def invite_lookup(body: InviteToken, request: Request) -> dict:
    """What the invite page shows: the address and role, or why the link no longer works. POST keeps the token
    out of URLs."""
    try:
        return await invites.attempt(_address(request), body.token, lambda: _invite_lookup(body.token))
    except admin.Refused as e:
        raise _refused(e) from e


def _invite_accept(body: InviteAccept) -> tuple[dict, str]:
    with session_scope() as db:
        user = invites.accept(db, body.token, body.name, body.password)
        workspace.workspace_dir(user.id)
        skills.seed(user.id)
        return _user_dict(user), create_session(db, user)


@router.post("/invites/accept")
async def invite_accept(body: InviteAccept, request: Request, resp: Response) -> dict:
    """Create the invited account (the invite's address and role; the person picks a name and password), signed in."""
    try:
        user, token = await invites.attempt(_address(request), body.token, lambda: _invite_accept(body))
    except admin.Refused as e:
        raise _refused(e) from e
    _set_cookie(resp, token)
    return {"user": user}


# ------------------------------------------------------------------ projects (see acf.projects)


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=500)
    instructions: str = Field("", max_length=20_000)
    folder: str = Field("", max_length=500)  # relative to the workspace; made if missing; "" = none


class ProjectPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    description: str | None = Field(None, max_length=500)
    instructions: str | None = Field(None, max_length=20_000)
    folder: str | None = Field(None, max_length=500)


def _own_project(db: Session, user: User, project_id: int) -> Project:
    try:
        return projects.own(db, user.id, project_id)
    except ValueError as e:
        raise HTTPException(404, "Project not found") from e


@router.get("/projects")
def list_projects(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> list[dict]:
    counts = projects.counts(db, user.id)
    rows = db.query(Project).filter_by(user_id=user.id).order_by(Project.updated_at.desc(), Project.id.desc()).all()
    return [projects.as_dict(p, counts.get(p.id)) for p in rows]


@router.post("/projects")
def create_project(
    body: ProjectIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    try:
        return projects.as_dict(projects.create(db, user.id, body.model_dump()))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/projects/{project_id}")
def get_project(
    project_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    """A project with its chats (newest first) and tasks."""
    p = _own_project(db, user, project_id)
    chats = (
        db.query(Chat)
        .filter_by(user_id=user.id, project_id=p.id, parent_id=None)
        .order_by(Chat.updated_at.desc())
        .limit(200)
        .all()
    )
    tasks = db.query(Task).filter_by(user_id=user.id, project_id=p.id).order_by(Task.id).all()
    return {
        "project": projects.as_dict(p, projects.counts(db, user.id).get(p.id)),
        "chats": [_chat_dict(c) for c in chats],
        "tasks": [scheduler.as_dict(t) for t in tasks],
    }


@router.patch("/projects/{project_id}")
def update_project(
    project_id: int,
    body: ProjectPatch,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
) -> dict:
    p = _own_project(db, user, project_id)
    try:
        projects.update(p, body.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return projects.as_dict(p, projects.counts(db, user.id).get(p.id))


@router.delete("/projects/{project_id}")
def delete_project(
    project_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    """Remove a project; its chats, tasks and files are kept."""
    projects.delete(db, _own_project(db, user, project_id))
    return {"ok": True}


# ------------------------------------------------------------------ chats


def _chat_dict(c: Chat) -> dict[str, Any]:
    return {
        "id": c.id,
        "title": c.title,
        "task_id": c.task_id,
        "project_id": c.project_id,
        "parent_id": c.parent_id,  # set on a sub-agent's session
        "updated_at": _iso(c.updated_at),
    }


def _own_chat(db: Session, user: User, chat_id: int) -> Chat:
    chat = db.get(Chat, chat_id)
    if not chat or chat.user_id != user.id:
        raise HTTPException(404, "Chat not found")
    return chat


@router.get("/chats")
def list_chats(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> list[dict]:
    rows = db.query(Chat).filter_by(user_id=user.id, parent_id=None).order_by(Chat.updated_at.desc()).limit(200).all()
    return [_chat_dict(c) for c in rows]


class ChatIn(BaseModel):
    title: str = "New chat"
    project_id: int | None = None  # on create: start the chat in this project


@router.post("/chats")
def create_chat(
    body: ChatIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    project = _own_project(db, user, body.project_id) if body.project_id is not None else None
    chat = Chat(user_id=user.id, title=body.title[:200] or "New chat", project_id=project.id if project else None)
    db.add(chat)
    db.flush()
    return _chat_dict(chat)


@router.get("/chats/{chat_id}")
def get_chat(chat_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> dict:
    chat = _own_chat(db, user, chat_id)
    msgs = db.query(Message).filter_by(chat_id=chat.id).order_by(Message.id).all()
    running = anyio.from_thread.run(agent.running, chat.id)  # the bus lives on the event loop; this is a thread
    return {**_chat_dict(chat), "messages": [m.to_dict() for m in msgs], "running": running}


@router.get("/chats/{chat_id}/artifacts")
def chat_artifacts(
    chat_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> list[dict]:
    """Files uploaded to and produced by this chat (see acf.artifacts)."""
    chat = _own_chat(db, user, chat_id)
    return artifacts.chat_artifacts(db, chat.id, user.id)


@router.post("/chats/{chat_id}/learned/{message_id}/undo")
async def undo_learned(
    chat_id: int,
    message_id: int,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
) -> dict:
    """Undo what a background review learned in this chat: its memory and skill files go back as they were."""
    chat = _own_chat(db, user, chat_id)
    note = db.query(Message).filter_by(id=message_id, chat_id=chat.id, role=review.NOTE).first()
    if note is None or not note.learned:
        raise HTTPException(404, "Nothing learned to undo")
    raw = dict(note.raw or {})
    try:
        await review.undo(user.id, raw)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    raw["undone"] = True
    note.raw = raw
    return note.to_dict()


@router.patch("/chats/{chat_id}")
def rename_chat(
    chat_id: int, body: ChatIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    chat = _own_chat(db, user, chat_id)
    chat.title = body.title[:200] or chat.title
    return _chat_dict(chat)


@router.delete("/chats/{chat_id}")
def delete_chat(
    chat_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    chat = _own_chat(db, user, chat_id)
    for sub in db.query(Chat).filter_by(parent_id=chat.id).all():  # its sub-agents' sessions
        db.delete(sub)
    db.delete(chat)
    transcripts.delete(user.id, chat_id)
    apps.forget_chat(user.id, chat_id)
    return {"ok": True}


# ------------------------------------------------------------------ files (read-only browser + upload)

MAX_UPLOAD = 25 * 1024 * 1024


def _resolve(user: User, path: str):
    try:
        return workspace.resolve(user.id, path)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/files")
def list_dir(path: str = "", user: User = Depends(current_user)) -> dict:
    target = _resolve(user, path)
    if not target.is_dir():
        raise HTTPException(404, "Folder not found")
    root = workspace.workspace_dir(user.id)
    entries = []
    for p in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if p.name.startswith("."):
            continue
        rel = str(p.relative_to(root))
        if p.is_dir():
            entries.append({"name": p.name, "path": rel, "type": "dir", "items": sum(1 for _ in p.iterdir())})
        else:
            entries.append({"name": p.name, "path": rel, "type": "file", "size": p.stat().st_size})
    return {"path": str(target.relative_to(root)) if target != root else "", "entries": entries}


TEXT_LIMIT = 512_000


@router.get("/files/content")
def file_content(path: str, user: User = Depends(current_user)) -> dict:
    target = _resolve(user, path)
    if not target.is_file():
        raise HTTPException(404, "File not found")
    data = target.read_bytes()[: TEXT_LIMIT + 1]
    binary = b"\0" in data[:4096]
    return {
        "path": path,
        "size": target.stat().st_size,
        "binary": binary,
        "truncated": len(data) > TEXT_LIMIT,
        "content": "" if binary else data[:TEXT_LIMIT].decode(errors="replace"),
    }


@router.get("/files/raw")
def file_raw(path: str, download: bool = False, user: User = Depends(current_user)):
    target = _resolve(user, path)
    if not target.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(
        target,
        filename=target.name if download else None,
        content_disposition_type="attachment" if download else "inline",
    )


@router.post("/files")
async def upload_file(
    file: UploadFile = File(...),
    folder: str = Form(""),
    keep: bool = Form(False),
    user: User = Depends(current_user),
) -> dict:
    """Save a file in the workspace. `keep` never replaces a file: `a.csv` becomes `a (1).csv` (chat attachments)."""
    name = (file.filename or "upload").replace("\\", "/").split("/")[-1].strip() or "upload"
    folder = folder.strip("/")
    rel = f"{folder}/{name}" if folder else name
    target = _resolve(user, rel)
    if keep:
        stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
        n = 1
        while target.exists():
            name = f"{stem} ({n}){dot}{ext}"
            rel = f"{folder}/{name}" if folder else name
            target = _resolve(user, rel)
            n += 1
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File is too large (max 25 MB)")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"path": rel, "size": len(data)}


# ------------------------------------------------------------------ skills


@router.get("/skills")
def list_skills(user: User = Depends(current_user)) -> list[dict]:
    return [s.to_dict() for s in skills.list_skills(user.id)]


@router.post("/skills")
async def upload_skill(file: UploadFile = File(...), user: User = Depends(current_user)) -> dict:
    data = await file.read(skills.MAX_ZIP_BYTES + 1)
    try:
        return skills.install(user.id, file.filename or "skill.zip", data).to_dict()
    except skills.SkillError as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/skills/{name}")
def delete_skill(name: str, user: User = Depends(current_user)) -> dict:
    try:
        skills.remove(user.id, name)
    except skills.SkillError as e:
        raise HTTPException(404, str(e)) from e
    return {"ok": True}


# ------------------------------------------------------------------ personal apps (see acf.apps)


@router.get("/apps")
def list_apps(user: User = Depends(current_user)) -> list[dict]:
    return [a.summary() for a in apps.list_apps(user.id)]


@router.get("/apps/{app_id}")
async def get_app(app_id: str, user: User = Depends(current_user)) -> dict:
    try:
        return await apps.detail(user.id, app_id)
    except apps.NotFound as e:
        raise HTTPException(404, "App not found") from e


@router.post("/apps/{app_id}/chat")
def app_chat(app_id: str, user: User = Depends(current_user)) -> dict:
    """The app's own chat (made on first use), shown beside its screen."""
    try:
        return {"chat_id": apps.app_chat(user, app_id)}
    except apps.NotFound as e:
        raise HTTPException(404, str(e)) from e
    except apps.AppError as e:
        raise HTTPException(400, str(e)) from e


class AppActionIn(BaseModel):
    action: apps.Action
    args: dict[str, Any] = Field(default_factory=dict)


@router.post("/apps/{app_id}/actions")
async def app_action(app_id: str, body: AppActionIn, user: User = Depends(current_user)) -> dict:
    try:
        return await apps.run_action(user, app_id, body.action, body.args)
    except apps.NotFound as e:
        raise HTTPException(404, "App not found") from e
    except (apps.AppError, ValueError) as e:
        raise HTTPException(400, str(e)) from e


# ------------------------------------------------------------------ settings & sandbox


class SettingsIn(BaseModel):
    model: str = Field("", max_length=300)  # the default model, "provider:model" ("" = the server's)
    effort: str = Field("", max_length=16)  # "" = each model's own default


class ProviderIn(BaseModel):
    base_url: str = Field("", max_length=2000)
    api_key: str | None = Field(None, max_length=4000)  # None = keep, "" = clear


class ModelIn(BaseModel):
    provider: str = Field(max_length=64)
    id: str = Field(min_length=1, max_length=200)


class ModelPatch(BaseModel):
    key: str = Field(min_length=3, max_length=300)
    enabled: bool | None = None
    context_window: int | None = Field(None, ge=0, le=100_000_000)  # 0 = the model's own


def _check_provider(provider: str) -> None:
    if not models.PROVIDER_ID.fullmatch(provider):
        raise HTTPException(400, "Provider must be a LangChain provider id such as anthropic, openai or ollama")
    if not config.settings.provider_allowed(provider):
        names = ", ".join(config.settings.allowed_providers())
        raise HTTPException(400, f"This server doesn't offer '{provider}'. Available: {names}")


def _check_model(key: str) -> None:
    provider, model_id = models.split(key)
    _check_provider(provider)
    if not model_id.strip() or not models.allowed(provider, model_id):
        raise HTTPException(400, f"This server doesn't offer the model '{model_id}'.")
    if models.is_decision(key):
        raise HTTPException(400, f"'{model_id}' is a decision model: it answers your agent's questions, it can't chat.")


@router.get("/settings")
def get_settings(user: User = Depends(current_user)) -> dict:
    s = config.settings
    conns = models.connections(user)
    shown = [
        *dict.fromkeys(
            [p for p in ("anthropic", "openai", "kado", "xai") if s.provider_allowed(p)]
            + [s.llm_provider]
            + [p for p in conns if s.provider_allowed(p)]
        )
    ]
    return {
        "model": models.user_default(user) if user.llm_model else "",
        "effort": user.llm_effort,
        "custom_models": s.custom_models,
        "allowed_providers": s.allowed_providers(),
        "providers": [
            {
                "id": p,
                "name": models.PROVIDER_NAMES.get(p, p),
                "base_url": conns.get(p, {}).get("base_url", ""),
                "has_api_key": bool(conns.get(p, {}).get("api_key")),
                "server": p == s.llm_provider,
            }
            for p in shown
        ],
        "models": models.user_models(user),
        "user_keys": budget.user_keys_allowed(),  # False: the company pays, and people's own keys are off
        "defaults": {
            "model": models.server_default(),
            "provider": s.llm_provider,
            "base_url": s.llm_base_url,
            "has_api_key": bool(s.llm_api_key),
        },
    }


@router.put("/settings")
def put_settings(
    body: SettingsIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    u = db.get(User, user.id)
    if body.model:
        _check_model(body.model)
        u.llm_provider, u.llm_model = models.split(body.model)
    else:
        u.llm_provider, u.llm_model = "", ""
    if body.effort and not re.fullmatch(r"[a-z]{1,16}", body.effort):
        raise HTTPException(400, "Unknown effort level")
    u.llm_effort = body.effort
    db.flush()
    return get_settings(u)


@router.put("/settings/providers/{provider}")
def put_provider(
    provider: str,
    body: ProviderIn,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
) -> dict:
    _check_provider(provider)
    base_url = body.base_url.strip()
    if base_url and not base_url.startswith(("http://", "https://")):
        raise HTTPException(400, "The server address must start with http:// or https://")
    u = db.get(User, user.id)
    conns = models.connections(u)
    conn = conns.get(provider, {"api_key": "", "base_url": ""})
    if (body.api_key or base_url != conn["base_url"]) and not budget.user_keys_allowed():
        raise HTTPException(403, "Your company pays for AI here, so your own API keys are turned off.")
    if base_url and base_url != conn["base_url"] and not models.uses_server_key(provider, base_url):
        try:
            netguard.check_url(base_url)  # reached from this process: public addresses only
        except netguard.AddressError as e:
            raise HTTPException(400, str(e)) from None
    conn["base_url"] = base_url
    if body.api_key is not None:
        conn["api_key"] = body.api_key.strip()
    if conn["api_key"] or conn["base_url"]:
        conns[provider] = conn
    else:
        conns.pop(provider, None)
    u.llm_connections = json.dumps(conns)
    db.flush()
    return get_settings(u)


@router.post("/settings/models")
def add_model(
    body: ModelIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    """Add a model of one's own to the list (on in the model picker)."""
    _check_provider(body.provider)
    model_id = body.id.strip()
    if not model_id or any(c.isspace() for c in model_id):
        raise HTTPException(400, "A model id has no spaces, e.g. llama3.1:8b")
    key = f"{body.provider}:{model_id}"
    u = db.get(User, user.id)
    listed = models.in_catalogue(body.provider, model_id)
    if not listed and not config.settings.custom_models:
        raise HTTPException(400, "This server only offers the models in the list.")
    prefs = models.prefs(u)
    prefs[key] = {**prefs.get(key, {}), "enabled": True, "custom": not listed}
    u.llm_models = prefs
    db.flush()
    return get_settings(u)


@router.patch("/settings/models")
def patch_model(
    body: ModelPatch, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    """Turn a model on or off in the picker, or set its token window."""
    u = db.get(User, user.id)
    entry = next((m for m in models.user_models(u) if m["key"] == body.key), None)
    if entry is None:
        raise HTTPException(404, "Model not found")
    pref = dict(models.prefs(u).get(body.key, {}))
    if body.enabled is not None:
        if not body.enabled and body.key == models.user_default(u):
            raise HTTPException(400, "This is your default model. Choose another default first.")
        pref["enabled"] = body.enabled
    if body.context_window is not None:
        cap = entry["max_context_window"]
        if body.context_window and body.context_window < models.MIN_WINDOW:
            raise HTTPException(400, f"A token window is at least {models.MIN_WINDOW:,} tokens.")
        if body.context_window and cap and body.context_window > cap:
            raise HTTPException(400, f"This model's token window is at most {cap:,} tokens.")
        pref["context_window"] = body.context_window
    u.llm_models = {**models.prefs(u), body.key: pref}
    db.flush()
    return get_settings(u)


@router.delete("/settings/models")
def delete_model(key: str, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> dict:
    """Remove a model one added (models from the server's list can only be turned off)."""
    u = db.get(User, user.id)
    prefs = models.prefs(u)
    if not prefs.get(key, {}).get("custom"):
        raise HTTPException(404, "Model not found")
    if key == models.user_default(u):
        raise HTTPException(400, "This is your default model. Choose another default first.")
    prefs.pop(key)
    u.llm_models = prefs
    db.flush()
    return get_settings(u)


@router.get("/models")
def model_options(
    model: Annotated[str, Query(max_length=300)] = "",
    effort: Annotated[str, Query(max_length=16)] = "",
    user: User = Depends(current_user),
) -> dict:
    """The model and effort choices for a new chat (the ACP config options it will have), as they are with
    `model` and `effort` chosen; a model that isn't on the user's list is ignored."""
    picker = models.config_options(user)[0]
    if model not in {o["value"] for o in picker["options"]}:
        model = ""
    return {"configOptions": models.config_options(user, model, effort)}


@router.get("/usage/me")
def my_usage(month: Annotated[str | None, Query(max_length=7)] = None, user: User = Depends(current_user)) -> dict:
    """What the user's model calls cost this month (or `month` YYYY-MM), in micro-dollars. Own keys don't count."""
    try:
        return usage.month_breakdown(user.id, database.utcnow(), month)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/budget/me")
def my_budget(user: User = Depends(current_user)) -> dict:
    """Where the user stands against their monthly budget: state (off, ok, warn, blocked), what they spent and
    may spend in micro-dollars, the day it resets, and a sentence saying so."""
    return budget.for_user(user).as_dict()


class BudgetRequestIn(BaseModel):
    amount_micros: int = Field(gt=0, le=budget.MAX_MICROS)
    reason: str = Field("", max_length=500)


@router.get("/budget/requests")
def my_budget_requests(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> dict:
    return {"requests": budget.user_requests(db, user.id)}


@router.post("/budget/requests")
async def create_budget_request(body: BudgetRequestIn, user: User = Depends(current_user)) -> dict:
    def run() -> dict:
        with session_scope() as db:
            req = budget.submit_request(db, user.id, body.amount_micros, body.reason)
            req_view = budget.request_view(req)
        return {"request": req_view, "budget": budget.for_user(user).as_dict()}

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


@router.get("/notifications")
def list_notifications(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> dict:
    return notifications.list_for(db, user.id)


class ReadNotificationsIn(BaseModel):
    id: int | None = None


@router.post("/notifications/read")
def read_notifications(
    body: ReadNotificationsIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    notifications.mark_read(db, user.id, body.id)
    return notifications.list_for(db, user.id)


def _acp_token_dict(row: AcpToken | None) -> dict | None:
    if not row:
        return None
    return {"hint": row.hint, "created_at": _iso(row.created_at), "last_used_at": _iso(row.last_used_at)}


@router.get("/acp/token")
def get_acp_token(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> dict:
    """The optional access token for external ACP clients (never returned after creation)."""
    return {"token": _acp_token_dict(db.get(AcpToken, user.id)), "endpoint": "/api/acp"}


@router.post("/acp/token")
def create_acp_token_route(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> dict:
    token = create_acp_token(db, user)
    db.flush()
    return {"token": _acp_token_dict(db.get(AcpToken, user.id)), "value": token, "endpoint": "/api/acp"}


@router.delete("/acp/token")
def delete_acp_token(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> dict:
    row = db.get(AcpToken, user.id)
    if row:
        db.delete(row)
    return {"token": None, "endpoint": "/api/acp"}


@router.get("/sandbox")
async def sandbox_status(user: User = Depends(current_user)) -> dict:
    return await get_sandbox(user.id).status()


@router.post("/sandbox/reset")
async def sandbox_reset(user: User = Depends(current_user)) -> dict:
    await get_sandbox(user.id).reset()
    return {"ok": True}


# ------------------------------------------------------------------ MCP


class McpConfigIn(BaseModel):
    config: str


@router.get("/mcp/config")
def get_mcp_config(user: User = Depends(current_user)) -> dict:
    return {"config": user.mcp_config}


@router.put("/mcp/config")
def put_mcp_config(
    body: McpConfigIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    try:
        parse_config(body.config)
    except ConfigError as e:
        raise HTTPException(400, str(e)) from e
    db.get(User, user.id).mcp_config = body.config
    return {"ok": True}


class McpServerIn(BaseModel):
    """One server, as edited in the Connections form. Other keys of an existing entry (e.g. oauth) are kept."""

    transport: Literal["stdio", "http"]
    command: str = Field("", max_length=1000)
    args: list[Annotated[str, Field(max_length=4000)]] = Field(default_factory=list, max_length=100)
    env: dict[str, Annotated[str, Field(max_length=4000)]] = Field(default_factory=dict, max_length=100)
    url: str = Field("", max_length=2000)
    headers: dict[str, Annotated[str, Field(max_length=4000)]] = Field(default_factory=dict, max_length=100)
    enabled: bool = True
    rename_from: str | None = Field(None, max_length=40)


_FORM_KEYS = ("command", "args", "env", "url", "headers", "enabled", "disabled")


def _config_dict(text: str) -> dict:
    try:
        parse_config(text)
    except ConfigError as e:
        raise HTTPException(400, f"Fix the JSON configuration first: {e}") from e
    data = json.loads(text or "{}")
    data.setdefault("mcpServers", {})
    return data


def _save_config(db: Session, user: User, data: dict) -> None:
    text = json.dumps(data, indent=2) + "\n"
    try:
        parse_config(text)
    except ConfigError as e:
        raise HTTPException(400, str(e)) from e
    db.get(User, user.id).mcp_config = text


@router.put("/mcp/servers/{name}")
def put_mcp_server(
    name: str, body: McpServerIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    data = _config_dict(user.mcp_config)
    servers: dict = data["mcpServers"]
    old_name = body.rename_from or name
    if old_name != name and name in servers:
        raise HTTPException(409, f'A connection named "{name}" already exists')
    if old_name != name and old_name not in servers:
        raise HTTPException(404, f'No connection named "{old_name}"')
    entry = {k: v for k, v in (servers.get(old_name) or {}).items() if k not in _FORM_KEYS}
    if body.transport == "stdio":
        entry.pop("oauth", None)
        entry.update(command=body.command.strip(), args=body.args)
        if body.env:
            entry["env"] = body.env
    else:
        entry.update(url=body.url.strip())
        if body.headers:
            entry["headers"] = body.headers
    if not body.enabled:
        entry["enabled"] = False
    if old_name in servers:  # rebuild so a renamed server keeps its position
        data["mcpServers"] = {
            (name if k == old_name else k): (entry if k == old_name else v) for k, v in servers.items()
        }
    else:
        servers[name] = entry
    _save_config(db, user, data)
    if old_name != name:
        oauth.forget(user.id, old_name)
    return {"ok": True}


@router.delete("/mcp/servers/{name}")
def delete_mcp_server(
    name: str, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    data = _config_dict(user.mcp_config)
    if name not in data["mcpServers"]:
        raise HTTPException(404, f'No connection named "{name}"')
    del data["mcpServers"][name]
    _save_config(db, user, data)
    oauth.forget(user.id, name)
    return {"ok": True}


@router.get("/mcp/presets")
def get_mcp_presets(user: User = Depends(current_user)) -> dict:
    try:
        configured = parse_config(user.mcp_config)
    except ConfigError:
        configured = {}
    out = []
    for p in mcp_presets.presets():
        cfg = configured.get(p.id)
        out.append({**p.to_dict(), "added": bool(cfg and cfg.url == p.url)})
    return {"presets": out}


class McpPresetIn(BaseModel):
    token: str = Field("", max_length=4000)  # optional API key, for presets with a token_header


@router.post("/mcp/presets/{preset_id}")
def add_mcp_preset(
    preset_id: str,
    body: McpPresetIn | None = None,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
) -> dict:
    preset = mcp_presets.get(preset_id)
    if not preset:
        raise HTTPException(404, "Unknown app")
    token = (body.token if body else "").strip()
    if token and not preset.token_header:
        raise HTTPException(400, f"{preset.name} doesn't take an API key; sign in instead")
    data = _config_dict(user.mcp_config)
    servers = data["mcpServers"]
    existing = servers.get(preset.id)
    if existing is not None and existing.get("url") != preset.url:
        raise HTTPException(409, f'A connection named "{preset.id}" already exists. Rename or remove it first.')
    if existing is None:
        existing = servers[preset.id] = {"url": preset.url}
    if token:  # adding again with a new key replaces the old one
        existing["headers"] = {**(existing.get("headers") or {}), **preset.headers(token)}
    _save_config(db, user, data)
    return {"config": db.get(User, user.id).mcp_config}


@router.get("/mcp/servers")
async def mcp_servers(user: User = Depends(current_user)) -> dict:
    hub = McpHub(user.id, user.mcp_config, get_sandbox(user.id))
    if hub.config_error:
        return {"error": hub.config_error, "servers": []}
    async with hub:
        return {"error": None, "servers": hub.status()}


class OAuthStartIn(BaseModel):
    redirect_uri: str


@router.post("/mcp/servers/{name}/oauth/start")
async def mcp_oauth_start(name: str, body: OAuthStartIn, user: User = Depends(current_user)) -> dict:
    servers = parse_config(user.mcp_config)
    cfg = servers.get(name)
    if not cfg or cfg.transport != "http":
        raise HTTPException(404, "No remote server with that name")
    if not body.redirect_uri.startswith(("http://", "https://")):
        raise HTTPException(400, "Invalid redirect URI")
    try:
        url = await oauth.start(user.id, name, cfg.url, cfg.oauth, body.redirect_uri)
    except oauth.OAuthError as e:
        raise HTTPException(400, str(e)) from e
    return {"authorize_url": url}


@router.delete("/mcp/servers/{name}/oauth")
def mcp_oauth_forget(name: str, user: User = Depends(current_user)) -> dict:
    oauth.forget(user.id, name)
    return {"ok": True}


class OAuthCallbackIn(BaseModel):
    code: str
    state: str


@router.post("/oauth/callback")
async def oauth_callback(body: OAuthCallbackIn, user: User = Depends(current_user)) -> dict:
    try:
        name = await oauth.complete(user.id, body.state, body.code)
    except oauth.OAuthError as e:
        raise HTTPException(400, str(e)) from e
    return {"server": name}


# ------------------------------------------------------------------ tasks


class TaskIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=20_000)
    schedule: str = Field("", max_length=100)  # cron; leave empty for a one-off task
    run_at: str | None = Field(None, max_length=40)  # one-off: ISO date-time, local to `timezone` without offset
    timezone: str = Field("UTC", max_length=64)
    enabled: bool = True
    project_id: int | None = None  # its runs are chats in this project
    model: str = Field("", max_length=300)  # "provider:model" its runs use; "" = the user's default


class TaskPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    prompt: str | None = Field(None, min_length=1, max_length=20_000)
    schedule: str | None = Field(None, max_length=100)
    run_at: str | None = Field(None, max_length=40)
    timezone: str | None = Field(None, max_length=64)
    enabled: bool | None = None
    model: str | None = Field(None, max_length=300)  # "" = back to the user's default


def _own_task(db: Session, user: User, task_id: int) -> Task:
    t = db.get(Task, task_id)
    if not t or t.user_id != user.id:
        raise HTTPException(404, "Task not found")
    return t


@router.get("/tasks")
def list_tasks(db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)) -> list[dict]:
    return [scheduler.as_dict(t) for t in db.query(Task).filter_by(user_id=user.id).order_by(Task.id).all()]


@router.post("/tasks")
def create_task(
    body: TaskIn, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    try:
        t = scheduler.create(db, user.id, body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return scheduler.as_dict(t)


@router.patch("/tasks/{task_id}")
def update_task(
    task_id: int, body: TaskPatch, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    t = _own_task(db, user, task_id)
    try:
        scheduler.update(t, body.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return scheduler.as_dict(t)


@router.delete("/tasks/{task_id}")
def delete_task(
    task_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    db.delete(_own_task(db, user, task_id))
    return {"ok": True}


@router.post("/tasks/{task_id}/run")
async def run_task_now(
    task_id: int, db: Session = Depends(get_db, scope="function"), user: User = Depends(current_user)
) -> dict:
    _own_task(db, user, task_id)
    task = asyncio.create_task(scheduler.run_task(task_id))
    # Return as soon as the run has created its chat, so the UI can open it.
    for _ in range(100):
        await asyncio.sleep(0.05)
        with session_scope() as s:
            t = s.get(Task, task_id)
            if t and t.last_status == "running" and t.last_chat_id:
                return {"chat_id": t.last_chat_id, "status": "running"}
        if task.done():
            break
    chat_id = await task
    with session_scope() as s:
        t = s.get(Task, task_id)
        blocked = t is not None and chat_id is None and t.last_status == scheduler.BLOCKED
    return {"chat_id": chat_id, "status": scheduler.BLOCKED if blocked else "done"}


# ------------------------------------------------------------------ admin (see acf.admin): metadata only

Admin = Annotated[User, Depends(require_role("admin"))]
Owner = Annotated[User, Depends(require_role("owner"))]


class RoleIn(BaseModel):
    role: Role


class BudgetIn(BaseModel):
    budget_micros: int | None = Field(None, ge=0, le=budget.MAX_MICROS)  # None = the company's default


class BudgetsIn(BaseModel):
    default_budget_micros: int | None = Field(None, ge=0, le=budget.MAX_MICROS)  # None = budgets are off
    company_cap_micros: int | None = Field(None, ge=0, le=budget.MAX_MICROS)  # None = no cap
    allow_user_keys: bool = False
    auto_approve_micros: int | None = Field(None, ge=0, le=budget.MAX_MICROS)  # None = manual approval only


class DeleteUserIn(BaseModel):
    confirm: str = Field(max_length=320)  # the person's email, typed again


def _refused(e: admin.Refused) -> HTTPException:
    return HTTPException(e.status, e.message)


async def _change(actor: User, user_id: int, fn: Callable[[Session, User, User], Any]) -> tuple[Any, dict]:
    """Run an admin change in a worker thread (it waits on the organization lock) and commit it."""
    try:
        return await anyio.to_thread.run_sync(admin.change, actor.id, user_id, fn)
    except admin.Refused as e:
        raise _refused(e) from e


@router.get("/admin/users")
def admin_users(
    actor: Admin,
    db: Session = Depends(get_db, scope="function"),
    q: str = Query("", max_length=200),
    offset: int = Query(0, ge=0, le=1_000_000),
    limit: int = Query(50, ge=1, le=100),
) -> dict:
    return admin.search(db, q, offset, limit)


@router.put("/admin/users/{user_id}/role")
async def admin_set_role(user_id: int, body: RoleIn, actor: Owner) -> dict:
    _, target = await _change(actor, user_id, lambda db, a, t: admin.set_role(db, a, t, body.role))
    return target


@router.put("/admin/users/{user_id}/budget")
async def admin_set_budget(user_id: int, body: BudgetIn, actor: Admin) -> dict:
    _, target = await _change(actor, user_id, lambda db, a, t: admin.set_budget(db, a, t, body.budget_micros))
    return target


@router.get("/admin/budgets")
def admin_budgets(actor: Admin, db: Session = Depends(get_db, scope="function")) -> dict:
    return admin.budgets(db)


@router.put("/admin/budgets")
def admin_set_budgets(actor: Owner, body: BudgetsIn, db: Session = Depends(get_db, scope="function")) -> dict:
    admin.set_budgets(
        db,
        actor,
        budget.Policy(
            body.default_budget_micros,
            body.company_cap_micros,
            body.allow_user_keys,
            body.auto_approve_micros,
        ),
    )
    db.flush()
    return admin.budgets(db)


@router.get("/admin/budget-requests")
def admin_budget_requests(actor: Admin, db: Session = Depends(get_db, scope="function")) -> dict:
    return {"requests": budget.admin_requests(db)}


class DecideRequestIn(BaseModel):
    note: str = Field("", max_length=500)


@router.post("/admin/budget-requests/{request_id}/approve")
async def admin_approve_budget_request(request_id: int, body: DecideRequestIn, actor: Admin) -> dict:
    def run() -> dict:
        with session_scope() as db:
            req = budget.decide_request(db, actor.id, request_id, True, body.note)
            return {"request": budget.request_view(req)}

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


@router.post("/admin/budget-requests/{request_id}/decline")
async def admin_decline_budget_request(request_id: int, body: DecideRequestIn, actor: Admin) -> dict:
    def run() -> dict:
        with session_scope() as db:
            req = budget.decide_request(db, actor.id, request_id, False, body.note)
            return {"request": budget.request_view(req)}

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


@router.post("/admin/users/{user_id}/deactivate")
async def admin_deactivate(user_id: int, actor: Admin) -> dict:
    """Turn the account off: it can't sign in, its sessions end, and what runs for it stops, in every process."""
    _, target = await _change(actor, user_id, admin.deactivate)  # committed: refused everywhere from now on
    await admin.cut_off(user_id)
    return target


@router.post("/admin/users/{user_id}/reactivate")
async def admin_reactivate(user_id: int, actor: Admin) -> dict:
    _, target = await _change(actor, user_id, admin.reactivate)
    return target


@router.post("/admin/users/{user_id}/reset-password")
async def admin_reset_password(user_id: int, actor: Admin) -> dict:
    """A temporary password, shown to the admin once; the person chooses a new one when they sign in with it."""
    password, target = await _change(actor, user_id, admin.reset_password)
    await acp.sign_out(user_id)
    return {"user": target, "password": password}


@router.post("/admin/users/{user_id}/sign-out")
async def admin_sign_out(user_id: int, actor: Admin) -> dict:
    _, target = await _change(actor, user_id, admin.sign_out)
    await acp.sign_out(user_id)
    return target


@router.delete("/admin/users/{user_id}")
async def admin_delete_user(user_id: int, body: DeleteUserIn, actor: Admin) -> dict:
    """Delete the account with its chats, tasks, skills, apps and files. Can't be undone."""
    await _change(actor, user_id, lambda db, a, t: admin.delete(db, a, t, body.confirm))
    try:
        await admin.cut_off(user_id)
    finally:
        await admin.forget(user_id)  # the account is gone: its files go too, whatever stopping did
    return {"ok": True}


@router.get("/admin/events")
def admin_events(
    actor: Admin,
    db: Session = Depends(get_db, scope="function"),
    offset: int = Query(0, ge=0, le=1_000_000),
    limit: int = Query(50, ge=1, le=100),
) -> dict:
    return admin.events(db, offset, limit)


@router.get("/admin/events.csv")
def admin_events_csv(actor: Admin, db: Session = Depends(get_db, scope="function")) -> PlainTextResponse:
    return PlainTextResponse(
        admin.events_csv(db),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="admin-log.csv"'},
    )


class InviteIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: invites.InviteRole = "member"
    days: int = Field(invites.DAYS, ge=1, le=invites.MAX_DAYS)
    send_email: bool = False  # needs ACF_SMTP_HOST


@router.get("/admin/invites")
def admin_invites(actor: Admin, db: Session = Depends(get_db, scope="function")) -> dict:
    """Pending invites, newest first, and whether invites can be emailed."""
    return {"invites": invites.pending(db), "email": mailer.configured()}


@router.post("/admin/invites")
async def admin_invite(body: InviteIn, actor: Admin) -> dict:
    """A single-use link for one address. The link is in this answer only. With send_email it is also emailed;
    a failed email still leaves the invite (copy the link instead)."""
    email = normal_email(body.email)
    if email is None:
        raise HTTPException(400, "Enter a valid email address")
    if body.send_email and not mailer.configured():
        raise HTTPException(400, "Email isn't set up on this server. Copy the link instead.")

    def create() -> tuple[Any, str]:  # in a worker thread: it may wait on another change to the same invite
        with session_scope() as db:
            return invites.create(db, db.get(User, actor.id), email, body.role, body.days)

    try:
        inv, token = await anyio.to_thread.run_sync(create)  # committed: the invite exists whatever the email does
    except admin.Refused as e:
        raise _refused(e) from e
    result = {"invite": invites.view(inv, {actor.id: actor.name or actor.email}), "link": invites.link(token)}
    if not body.send_email:
        return {**result, "email": "off", "email_error": None}
    error = await invites.send(inv, token, actor)
    return {**result, "email": "failed" if error else "sent", "email_error": error}


@router.delete("/admin/invites/{invite_id}")
def admin_revoke_invite(invite_id: int, actor: Admin, db: Session = Depends(get_db, scope="function")) -> dict:
    try:
        invites.revoke(db, actor, invite_id)
    except admin.Refused as e:
        raise _refused(e) from e
    return {"ok": True}


class DomainIn(BaseModel):
    domain: str = Field(min_length=1, max_length=254)


@router.get("/admin/signin")
def admin_signin(actor: Admin, db: Session = Depends(get_db, scope="function")) -> dict:
    """How people join: the sign-up mode (from ACF_ALLOW_SIGNUP and the domains), the domains, and whether
    invites can be emailed."""
    return admin.signin(db)


@router.post("/admin/signin/domains")
async def admin_add_domain(body: DomainIn, actor: Admin) -> dict:
    def run() -> dict:
        with session_scope() as db:
            admin.add_domain(db, db.get(User, actor.id), body.domain)
            return admin.signin(db)

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


@router.delete("/admin/signin/domains/{domain}")
async def admin_remove_domain(domain: str, actor: Admin) -> dict:
    def run() -> dict:
        with session_scope() as db:
            admin.remove_domain(db, db.get(User, actor.id), domain)
            return admin.signin(db)

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


class SsoIn(BaseModel):
    issuer: str = Field("", max_length=500)
    client_id: str = Field("", max_length=300)
    client_secret: str | None = Field(None, max_length=500)
    name: str = Field("", max_length=100)
    sso_only: bool = False


@router.put("/admin/signin/sso")
async def admin_set_sso(body: SsoIn, actor: Owner) -> dict:
    clean_issuer = body.issuer.strip().rstrip("/")
    if clean_issuer:
        if not clean_issuer.startswith(("http://", "https://")):
            raise HTTPException(400, "Enter an issuer URL starting with https:// or http://.")
        if not body.client_id.strip():
            raise HTTPException(400, "Enter the OIDC client ID.")
        try:
            await oidc.discover(clean_issuer)
        except oidc.OidcError as e:
            raise HTTPException(400, e.message) from e

    def run() -> dict:
        with session_scope() as db:
            admin.set_sso(
                db,
                db.get(User, actor.id),
                clean_issuer,
                body.client_id,
                body.client_secret,
                body.name,
                body.sso_only,
            )
            return admin.signin(db)

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


@router.delete("/admin/signin/sso")
async def admin_clear_sso(actor: Owner) -> dict:
    def run() -> dict:
        with session_scope() as db:
            admin.set_sso(db, db.get(User, actor.id), "", "", None, "", False)
            return admin.signin(db)

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


@router.get("/admin/usage")
def admin_usage(
    actor: Admin,
    month: Annotated[str | None, Query(max_length=7)] = None,
    db: Session = Depends(get_db, scope="function"),
) -> dict:
    try:
        return usage.admin_usage(db, month)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/admin/usage.csv")
def admin_usage_csv(
    actor: Admin,
    month: Annotated[str | None, Query(max_length=7)] = None,
    db: Session = Depends(get_db, scope="function"),
) -> Response:
    try:
        csv_text = usage.admin_usage_csv(db, month)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return Response(
        csv_text, media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="usage.csv"'}
    )


class PriceIn(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    input_micros: int = Field(ge=0, le=prices.MAX_RATE)
    output_micros: int = Field(ge=0, le=prices.MAX_RATE)
    cache_read_micros: int = Field(ge=0, le=prices.MAX_RATE)
    cache_write_micros: int = Field(ge=0, le=prices.MAX_RATE)


@router.get("/admin/prices")
def admin_prices(actor: Admin, db: Session = Depends(get_db, scope="function")) -> dict:
    return {"models": prices.list_prices(db)}


@router.put("/admin/prices")
async def admin_set_price(body: PriceIn, actor: Admin) -> dict:
    def run() -> dict:
        with session_scope() as db:
            prices.set_price(
                db,
                db.get(User, actor.id),
                body.model,
                body.input_micros,
                body.output_micros,
                body.cache_read_micros,
                body.cache_write_micros,
            )
            return {"models": prices.list_prices(db)}

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


@router.delete("/admin/prices")
async def admin_reset_price(model: Annotated[str, Query(min_length=1, max_length=200)], actor: Admin) -> dict:
    def run() -> dict:
        with session_scope() as db:
            prices.reset_price(db, db.get(User, actor.id), model)
            return {"models": prices.list_prices(db)}

    try:
        return await anyio.to_thread.run_sync(run)
    except admin.Refused as e:
        raise _refused(e) from e


# ------------------------------------------------------------------ home (see acf.home)


class HomeRefreshIn(BaseModel):
    timezone: str = Field("UTC", max_length=64)


class HomeSendIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)


class HomeItemPatch(BaseModel):
    status: Literal["skipped", "done", "open"]


class HomeDismissIn(BaseModel):
    key: str = Field(min_length=1, max_length=200)


@router.get("/home")
def get_home(
    tz: Annotated[str, Query(max_length=64)] = "",
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
) -> dict:
    return home.view(db, user, tz=tz)


@router.post("/home/refresh")
async def refresh_home(body: HomeRefreshIn, response: Response, user: User = Depends(current_user)) -> dict:
    state, started = await home.trigger_refresh(user, body.timezone)
    response.status_code = 202 if started else 200
    return {"state": state}


@router.post("/home/items/{item_id}/send")
async def send_home_item(item_id: int, body: HomeSendIn, user: User = Depends(current_user)) -> dict:
    try:
        return await home.send_item(user, item_id, body.text)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e


@router.patch("/home/items/{item_id}")
def patch_home_item(
    item_id: int,
    body: HomeItemPatch,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
) -> dict:
    try:
        return home.patch_item(db, user, item_id, body.status)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/home/items/{item_id}/prepare")
async def prepare_home_event(item_id: int, user: User = Depends(current_user)) -> dict:
    try:
        return await home.prepare_event(user, item_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/home/items/{item_id}/setup")
async def setup_home_idea(item_id: int, user: User = Depends(current_user)) -> dict:
    try:
        return await home.setup_idea(user, item_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/home/dismiss")
def dismiss_home_item(
    body: HomeDismissIn,
    db: Session = Depends(get_db, scope="function"),
    user: User = Depends(current_user),
) -> dict:
    return home.dismiss(db, user, body.key)
