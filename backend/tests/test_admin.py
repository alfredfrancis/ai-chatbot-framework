"""Admins and owners manage people: roles, the last-owner rule, deactivation, resets, deletion, the admin log."""

from __future__ import annotations

import asyncio
import csv
import inspect
import io
import json
import time
from dataclasses import dataclass
from datetime import timedelta

import httpx
import pytest

from acf import auth, bus, config, sandbox, scheduler, workspace
from acf.agent import loop as agent
from acf.db import AdminEvent, AuthSession, Chat, Message, Task, User, session_scope, utcnow
from acf.sandbox import LocalSandbox
from tests.acp_client import Rejected, acp_connect
from tests.conftest import prompt

PASSWORD = "correct horse"
_n = iter(range(10**6))


@dataclass
class Person:
    client: httpx.AsyncClient
    id: int
    email: str


class Recording(LocalSandbox):
    """Runs commands on the host and records stops and resets, like a provider would."""

    kind = "recording"
    stops: list[int] = []
    resets: list[int] = []

    async def stop(self) -> None:
        Recording.stops.append(self.user_id)

    async def reset(self) -> None:
        Recording.resets.append(self.user_id)


@pytest.fixture
def recording(monkeypatch):
    sandbox.register_sandbox("recording", Recording)
    monkeypatch.setattr(config.settings, "sandbox", "recording")
    Recording.stops, Recording.resets = [], []
    return Recording


@pytest.fixture
async def people():
    """make(role) signs up a new account with that role, each with its own client (and cookie)."""
    from acf.main import create_app

    app = create_app()
    clients: list[httpx.AsyncClient] = []

    async def make(role: str = "member", name: str = "") -> Person:
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=120)
        clients.append(c)
        email = f"{role}{next(_n)}-{time.time_ns()}@example.com"
        r = await c.post("/api/auth/signup", json={"email": email, "password": PASSWORD, "name": name or role})
        assert r.status_code == 200, r.text
        uid = r.json()["user"]["id"]
        with session_scope() as db:
            db.get(User, uid).role = role
        return Person(c, uid, email)

    yield make
    for c in clients:
        await c.aclose()


@pytest.fixture
def fresh_db(tmp_path):
    """An empty database of its own (the suite shares one), for what only happens on a new install."""
    from sqlalchemy.orm import sessionmaker

    from acf import db

    saved = db._engine, db._SessionLocal
    engine = db._make_engine(f"sqlite:///{tmp_path / 'fresh.db'}")
    db.migrate(engine)
    db._engine, db._SessionLocal = engine, sessionmaker(engine, expire_on_commit=False)
    yield
    db._engine, db._SessionLocal = saved
    engine.dispose()


@pytest.fixture
def only_owner():
    """The test suite shares one database: other tests' owners become members until this test ends, so the
    owners a test makes are the only ones."""
    with session_scope() as db:
        others = [u.id for u in db.query(User).filter(User.role == "owner").all()]
        db.query(User).filter(User.id.in_(others)).update({User.role: "member"}, synchronize_session=False)
    yield
    with session_scope() as db:
        db.query(User).filter(User.id.in_(others)).update({User.role: "owner"}, synchronize_session=False)


def events_for(user_id: int) -> list[tuple[str, dict]]:
    with session_scope() as db:
        rows = db.query(AdminEvent).filter(AdminEvent.target_user_id == user_id).order_by(AdminEvent.id).all()
        return [(e.action, e.details) for e in rows]


# ------------------------------------------------------------------ roles


async def test_owners_grant_roles_and_the_last_owner_stays(people, only_owner):
    owner, maya = await people("owner"), await people("member")
    r = await owner.client.put(f"/api/admin/users/{maya.id}/role", json={"role": "admin"})
    assert r.status_code == 200 and r.json()["role"] == "admin"
    assert (await maya.client.get("/api/auth/me")).json()["user"]["role"] == "admin"
    # An admin manages people but grants no roles, not even to a member.
    ben = await people("member")
    refused = await maya.client.put(f"/api/admin/users/{ben.id}/role", json={"role": "admin"})
    assert refused.status_code == 403
    # The only owner can't step down, be deactivated or be deleted, by themselves or anyone.
    for call in (
        owner.client.put(f"/api/admin/users/{owner.id}/role", json={"role": "admin"}),
        owner.client.post(f"/api/admin/users/{owner.id}/deactivate"),
        owner.client.request("DELETE", f"/api/admin/users/{owner.id}", json={"confirm": owner.email}),
    ):
        r = await call
        assert r.status_code == 409 and "only owner" in r.json()["detail"], r.text
    # With a second owner, the first may step down; then the second is the last one.
    assert (await owner.client.put(f"/api/admin/users/{maya.id}/role", json={"role": "owner"})).status_code == 200
    assert (await owner.client.put(f"/api/admin/users/{owner.id}/role", json={"role": "admin"})).status_code == 200
    assert (await maya.client.put(f"/api/admin/users/{maya.id}/role", json={"role": "member"})).status_code == 409
    assert [(a, d["from"], d["to"]) for a, d in events_for(maya.id)] == [
        ("role_changed", "member", "admin"),
        ("role_changed", "admin", "owner"),
    ]
    assert events_for(maya.id)[0][1]["actor"] == owner.email


async def test_a_deactivated_owner_does_not_count(people, only_owner):
    first, second = await people("owner"), await people("owner")
    assert (await first.client.post(f"/api/admin/users/{second.id}/deactivate")).status_code == 200
    r = await first.client.put(f"/api/admin/users/{first.id}/role", json={"role": "member"})
    assert r.status_code == 409


async def test_concurrent_role_changes_and_deactivations_never_hang(people, recording, only_owner):
    """Role changes and deactivations wait for each other on the organization lock; none may wait on the event
    loop, or a change holding the lock could never commit (the whole process would hang)."""
    owner = await people("owner")
    flip = [await people("member") for _ in range(4)]
    switch = [await people("member") for _ in range(4)]

    async def rounds() -> None:
        for n in range(3):
            role = "admin" if n % 2 == 0 else "member"
            calls = [owner.client.put(f"/api/admin/users/{p.id}/role", json={"role": role}) for p in flip]
            calls += [owner.client.post(f"/api/admin/users/{p.id}/deactivate") for p in switch]
            calls += [owner.client.get("/api/health")]
            assert all(r.status_code == 200 for r in await asyncio.gather(*calls))
            reactivated = [owner.client.post(f"/api/admin/users/{p.id}/reactivate") for p in switch]
            assert all(r.status_code == 200 for r in await asyncio.gather(*reactivated))

    await asyncio.wait_for(rounds(), timeout=60)


async def test_two_owners_removing_each_other_at_once_leave_one(people, recording, only_owner):
    for _ in range(5):
        a, b = await people("owner"), await people("owner")
        await asyncio.gather(
            a.client.put(f"/api/admin/users/{b.id}/role", json={"role": "member"}),
            b.client.post(f"/api/admin/users/{a.id}/deactivate"),
        )
        with session_scope() as db:
            left = db.query(User).filter(User.id.in_((a.id, b.id)), User.role == "owner", User.disabled_at.is_(None))
            assert left.count() == 1
            db.query(User).filter(User.id.in_((a.id, b.id))).update({User.role: "member"}, synchronize_session=False)


async def test_an_admin_demoted_meanwhile_can_no_longer_manage_people(people):
    owner, ada, maya = await people("owner"), await people("admin"), await people("member")
    await owner.client.put(f"/api/admin/users/{ada.id}/role", json={"role": "member"})
    # Ada's cookie still works, but the change re-reads her role under the lock.
    from acf import admin

    with pytest.raises(admin.Refused) as e:
        await asyncio.to_thread(admin.change, ada.id, maya.id, admin.deactivate)
    assert e.value.status == 403


async def test_admins_manage_members_only(people):
    admin, other_admin, owner, member = (
        await people("admin"),
        await people("admin"),
        await people("owner"),
        await people(),
    )
    for target in (other_admin, owner):
        for path in ("deactivate", "reset-password", "sign-out"):
            r = await admin.client.post(f"/api/admin/users/{target.id}/{path}")
            assert r.status_code == 403, (path, r.text)
    assert (await admin.client.post(f"/api/admin/users/{member.id}/deactivate")).status_code == 200
    assert (await admin.client.post(f"/api/admin/users/{member.id}/reactivate")).status_code == 200


async def test_the_first_owner_is_chosen_at_startup(fresh_db, monkeypatch):
    """Without ACF_ADMIN_EMAIL the oldest active account becomes the owner when no active owner is left;
    with it, that account is made an active owner."""
    with session_scope() as db:
        old, newer = (User(email=f"{n}@example.com", name=n, password_hash="x") for n in ("old", "newer"))
        db.add(old)
        db.flush()
        db.add(newer)
    with session_scope() as db:
        assert auth.ensure_admin(db) is None
    with session_scope() as db:
        assert [(u.email, u.role) for u in db.query(User).order_by(User.id)] == [
            ("old@example.com", "owner"),
            ("newer@example.com", "member"),
        ]
        (event,) = db.query(AdminEvent).all()
        assert event.actor_id is None and event.details == {
            "target": "old@example.com",
            "from": "member",
            "to": "owner",
            "by": "server",
        }
    with session_scope() as db:
        auth.ensure_admin(db)  # an owner exists: nothing changes
        assert db.query(User).filter_by(role="owner").count() == 1
    monkeypatch.setattr(config.settings, "admin_email", "newer@example.com")
    monkeypatch.setattr(config.settings, "admin_password", PASSWORD)
    with session_scope() as db:
        db.query(User).filter_by(email="newer@example.com").one().disabled_at = utcnow()
    with session_scope() as db:
        auth.ensure_admin(db)
    with session_scope() as db:
        u = db.query(User).filter_by(email="newer@example.com").one()
        assert u.role == "owner" and u.disabled_at is None
        reactivated = db.query(AdminEvent).filter_by(target_user_id=u.id, action="reactivated").one()
        assert reactivated.actor_id is None and reactivated.details == {"target": "newer@example.com", "by": "server"}


async def test_the_first_account_on_a_server_is_its_owner(fresh_db, client):
    first = await client.post("/api/auth/signup", json={"email": "first@example.com", "password": PASSWORD})
    assert first.json()["user"]["role"] == "owner"
    await client.post("/api/auth/logout")
    second = await client.post("/api/auth/signup", json={"email": "second@example.com", "password": PASSWORD})
    assert second.json()["user"]["role"] == "member"


async def test_simultaneous_first_sign_ups_make_one_owner(fresh_db, monkeypatch):
    from acf.main import create_app

    monkeypatch.setattr(config.settings, "allow_signup", False)
    app = create_app()
    clients = [httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") for _ in range(5)]
    try:
        await asyncio.gather(
            *(
                c.post("/api/auth/signup", json={"email": f"first{i}@example.com", "password": PASSWORD})
                for i, c in enumerate(clients)
            )
        )
    finally:
        for c in clients:
            await c.aclose()
    with session_scope() as db:
        assert [u.role for u in db.query(User).all()] == ["owner"]  # sign-up is closed once someone owns it


# ------------------------------------------------------------------ authorisation


def _admin_routes() -> list[tuple[str, str]]:
    from acf.api.routes import router

    return sorted((m, r.path) for r in router.routes if r.path.startswith("/api/admin") for m in r.methods)


async def test_every_admin_route_refuses_members(people):
    routes = _admin_routes()
    assert len(routes) >= 9, routes  # the list below is the whole admin API
    member, target = await people("member"), await people("member")
    anonymous = httpx.AsyncClient(transport=member.client._transport, base_url="http://test")
    bodies = {"PUT": {"role": "admin"}, "DELETE": {"confirm": target.email}}
    for method, path in routes:
        url = path.replace("{user_id}", str(target.id))
        r = await member.client.request(method, url, json=bodies.get(method))
        assert r.status_code == 403, (method, path, r.status_code)
        assert (await anonymous.request(method, url, json=bodies.get(method))).status_code == 401
    await anonymous.aclose()
    with session_scope() as db:  # nothing changed
        t = db.get(User, target.id)
        assert t.role == "member" and t.disabled_at is None and not t.must_change_password


async def test_admins_see_metadata_only(people):
    admin, maya = await people("admin"), await people("member", name="Maya Fernandes")
    await maya.client.post("/api/chats", json={})
    page = (await admin.client.get("/api/admin/users", params={"q": "maya fern"})).json()
    assert page["total"] == 1
    (row,) = page["users"]
    metadata = {"id", "email", "name", "role", "status", "created_at", "last_active_at", "must_change_password"}
    budgets = {"budget_micros", "spent_micros", "allowance_micros"}  # what they may spend and spent this month
    assert set(row) == metadata | budgets
    assert row["id"] == maya.id and row["status"] == "active" and row["last_active_at"]


async def test_people_search_pages_through_many_accounts_quickly(people):
    admin = await people("admin")
    tag = f"bulk{time.time_ns()}"
    with session_scope() as db:
        db.add_all(User(email=f"{tag}-{i:03}@example.com", name=f"{tag} {i:03}", password_hash="x") for i in range(500))
    started = time.monotonic()
    first = (await admin.client.get("/api/admin/users", params={"q": tag, "limit": 100})).json()
    last = (await admin.client.get("/api/admin/users", params={"q": tag, "offset": 400, "limit": 100})).json()
    elapsed = time.monotonic() - started
    assert first["total"] == 500 and len(first["users"]) == 100 and len(last["users"]) == 100
    assert first["users"][0]["name"] == f"{tag} 000" and last["users"][-1]["name"] == f"{tag} 499"
    assert elapsed < 2, elapsed
    # Wildcards are matched as text, and inputs are bounded.
    assert (await admin.client.get("/api/admin/users", params={"q": "%"})).json()["total"] == 0
    assert (await admin.client.get("/api/admin/users", params={"q": "x" * 201})).status_code == 422
    assert (await admin.client.get("/api/admin/users", params={"limit": 101})).status_code == 422


# ------------------------------------------------------------------ deactivation


async def _wait(check, timeout: float = 10) -> None:
    """Until check() (a bool, or an awaitable of one) is true."""
    for _ in range(int(timeout / 0.05)):
        result = check()
        if await result if inspect.isawaitable(result) else result:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def test_deactivation_cuts_everything_off(people, recording):
    owner, maya = await people("owner"), await people("member")
    token = (await maya.client.post("/api/acp/token")).json()["value"]
    busy = (await maya.client.post("/api/chats", json={})).json()["id"]
    background = (await maya.client.post("/api/chats", json={})).json()["id"]
    task = (
        await maya.client.post("/api/tasks", json={"name": "Daily", "prompt": "hi", "schedule": "0 9 * * *"})
    ).json()
    with session_scope() as db:
        db.get(Task, task["id"]).next_run_at = utcnow() - timedelta(minutes=1)

    async with acp_connect(maya.client) as acp:
        job = json.dumps({"command": "sleep 30; echo never", "background": True})
        await prompt(acp, background, f"tool: bash {job}")  # the turn ends; the command keeps running
        running = asyncio.create_task(prompt(acp, busy, "run: sleep 30"))
        await acp.wait_for(
            lambda n: (
                n["params"].get("sessionId") == str(busy)
                and n["params"].get("update", {}).get("status") == "in_progress"
            )
        )
        assert [j for j in agent.JOBS.values() if j.user.id == maya.id]

        r = await owner.client.post(f"/api/admin/users/{maya.id}/deactivate")
        assert r.status_code == 200 and r.json()["status"] == "deactivated"

        # The run and the background command stop, and the open connection is closed.
        await _wait(lambda: _stopped(busy))
        await _wait(lambda: not [j for j in agent.JOBS.values() if j.user.id == maya.id])
        await _wait(lambda: acp._reader.done())
        running.cancel()
    with session_scope() as db:
        tool = db.query(Message).filter_by(chat_id=busy, role="tool").one()
        assert tool.is_error and "Stopped" in tool.content
        note = db.query(Message).filter_by(chat_id=background, role="user").order_by(Message.id.desc()).first()
        assert note.background and agent.JOB_STOPPED in note.content
        assert db.query(AuthSession).filter_by(user_id=maya.id).count() == 0
    assert Recording.stops == [maya.id]

    # Signed out, and refused by password and by the external apps' token.
    assert (await maya.client.get("/api/auth/me")).status_code == 401
    login = await maya.client.post("/api/auth/login", json={"email": maya.email, "password": PASSWORD})
    assert login.status_code == 403 and "deactivated" in login.json()["detail"]
    with pytest.raises(Rejected):
        async with acp_connect(maya.client, {"authorization": f"Bearer {token}"}):
            pass
    # Their due task is not run; its schedule moves on.
    assert task["id"] not in await scheduler.tick()
    with session_scope() as db:
        t = db.get(Task, task["id"])
        assert t.last_chat_id is None and t.next_run_at > utcnow()
        assert db.query(Chat).filter_by(task_id=task["id"]).count() == 0

    # Reactivating restores sign-in, by password and by token.
    assert (await owner.client.post(f"/api/admin/users/{maya.id}/reactivate")).json()["status"] == "active"
    login = await maya.client.post("/api/auth/login", json={"email": maya.email, "password": PASSWORD})
    assert login.status_code == 200
    async with acp_connect(maya.client, {"authorization": f"Bearer {token}"}) as acp:
        await acp.request("initialize", {"protocolVersion": 1})
    assert [a for a, _ in events_for(maya.id)] == ["deactivated", "reactivated"]


async def _stopped(chat_id: int) -> bool:
    return not await agent.running(chat_id)


async def test_signals_reach_every_process(redis_url):
    """stop_user and sign_out go over the shared bus, so a run or connection in any process hears them."""
    first, second = bus.RedisBus(redis_url, "acf-admin-test"), bus.RedisBus(redis_url, "acf-admin-test")
    await first.start()
    await second.start()
    heard: list[dict] = []
    stop_user, sign_out = bus._handlers["stop_user"], bus._handlers["sign_out"]
    try:
        bus._handlers["stop_user"] = heard.append
        bus._handlers["sign_out"] = heard.append
        bus.use(first)
        await agent.stop_user(41)
        from acf import acp

        await acp.sign_out(41)
        await _wait(lambda: len(heard) >= 4)  # each of the two buses hears both
        assert sorted(m["op"] for m in heard) == ["sign_out", "sign_out", "stop_user", "stop_user"]
    finally:
        bus._handlers["stop_user"], bus._handlers["sign_out"] = stop_user, sign_out
        bus.use(None)
        await first.close()
        await second.close()


# ------------------------------------------------------------------ passwords, sign-out, deletion


async def test_reset_password_must_be_changed_at_next_sign_in(people):
    admin, maya = await people("admin"), await people("member")
    r = await admin.client.post(f"/api/admin/users/{maya.id}/reset-password")
    temporary = r.json()["password"]
    assert r.status_code == 200 and len(temporary) >= 16 and temporary not in json.dumps(events_for(maya.id))
    assert (await maya.client.get("/api/auth/me")).status_code == 401  # signed out
    assert (
        await maya.client.post("/api/auth/login", json={"email": maya.email, "password": PASSWORD})
    ).status_code == 401
    login = await maya.client.post("/api/auth/login", json={"email": maya.email, "password": temporary})
    assert login.json()["user"]["must_change_password"] is True
    # Nothing else is reachable until a new password is chosen, the chat connection included.
    assert (await maya.client.get("/api/chats")).status_code == 403
    with pytest.raises(Rejected):
        async with acp_connect(maya.client):
            pass
    same = await maya.client.post("/api/auth/password", json={"new_password": temporary})
    assert same.status_code == 400
    changed = await maya.client.post("/api/auth/password", json={"new_password": "a brand new one"})
    assert changed.status_code == 200 and changed.json()["user"]["must_change_password"] is False
    assert (await maya.client.get("/api/chats")).status_code == 200  # this session stays signed in
    # Later changes need the current password.
    wrong = await maya.client.post("/api/auth/password", json={"new_password": "another one!", "current_password": "x"})
    assert wrong.status_code == 403


async def test_a_new_password_ends_the_token_and_open_connections(people):
    admin, maya = await people("admin"), await people("member")
    token = (await maya.client.post("/api/acp/token")).json()["value"]
    headers = {"authorization": f"Bearer {token}"}
    async with acp_connect(maya.client, headers) as other:  # e.g. someone with a stolen token
        r = await maya.client.post(
            "/api/auth/password", json={"new_password": "a brand new one", "current_password": PASSWORD}
        )
        assert r.status_code == 200
        await _wait(lambda: other._reader.done())
    with pytest.raises(Rejected):
        async with acp_connect(maya.client, headers):
            pass
    async with acp_connect(maya.client) as acp:  # this browser's session reconnects
        await acp.request("initialize", {"protocolVersion": 1})

    # An admin's reset ends the token too, so it doesn't work again once the person picks a new password.
    token = (await maya.client.post("/api/acp/token")).json()["value"]
    temporary = (await admin.client.post(f"/api/admin/users/{maya.id}/reset-password")).json()["password"]
    await maya.client.post("/api/auth/login", json={"email": maya.email, "password": temporary})
    await maya.client.post("/api/auth/password", json={"new_password": "yet another one"})
    with pytest.raises(Rejected):
        async with acp_connect(maya.client, {"authorization": f"Bearer {token}"}):
            pass


async def test_a_run_stops_at_its_next_step_once_the_account_is_off(people):
    """A run can start after the stop signal went out (it was let in just before): it checks before each step."""
    maya = await people("member")
    chat = (await maya.client.post("/api/chats", json={})).json()["id"]
    with session_scope() as db:
        user = db.get(User, maya.id)
        user.disabled_at = utcnow()  # no signal: as if it was missed
    run, _ = await agent.start(user, chat, "hello")
    await _wait(lambda: run.done)
    assert (run.result or {}).get("stop_reason") == "cancelled"
    with session_scope() as db:
        assert db.query(Message).filter_by(chat_id=chat, role="assistant").count() == 0


async def test_sign_out_everywhere_ends_sessions_connections_and_the_token(people):
    admin, maya = await people("admin"), await people("member")
    token = (await maya.client.post("/api/acp/token")).json()["value"]
    async with acp_connect(maya.client) as acp:
        assert (await admin.client.post(f"/api/admin/users/{maya.id}/sign-out")).status_code == 200
        await _wait(lambda: acp._reader.done())
    assert (await maya.client.get("/api/auth/me")).status_code == 401
    with pytest.raises(Rejected):
        async with acp_connect(maya.client, {"authorization": f"Bearer {token}"}):
            pass
    login = await maya.client.post("/api/auth/login", json={"email": maya.email, "password": PASSWORD})
    assert login.status_code == 200  # the account itself is fine


async def test_delete_removes_the_account_and_its_files(people, recording):
    owner, maya = await people("owner"), await people("member", name="Maya")
    await maya.client.post("/api/chats", json={})
    root = workspace.user_root(maya.id)
    assert root.exists()
    wrong = await owner.client.request("DELETE", f"/api/admin/users/{maya.id}", json={"confirm": "someone@else"})
    assert wrong.status_code == 409 and root.exists()
    r = await owner.client.request("DELETE", f"/api/admin/users/{maya.id}", json={"confirm": maya.email.upper()})
    assert r.status_code == 200
    assert not root.exists() and Recording.resets == [maya.id]
    with session_scope() as db:
        assert db.get(User, maya.id) is None
        assert db.query(Chat).filter_by(user_id=maya.id).count() == 0
        (deleted,) = [
            e for e in db.query(AdminEvent).filter(AdminEvent.action == "deleted") if e.details["target"] == maya.email
        ]
        assert deleted.target_user_id is None and deleted.details["name"] == "Maya"  # the log still reads
    assert (await maya.client.get("/api/auth/me")).status_code == 401
    assert (
        await owner.client.request("DELETE", f"/api/admin/users/{maya.id}", json={"confirm": "x"})
    ).status_code == 404


async def test_delete_removes_read_only_files_too(people, recording):
    owner, maya = await people("owner"), await people("member")
    cache = workspace.workspace_dir(maya.id) / "go" / "pkg"
    cache.mkdir(parents=True)
    (cache / "mod.go").write_text("package x")
    cache.chmod(0o500)  # Go's module cache is read-only
    r = await owner.client.request("DELETE", f"/api/admin/users/{maya.id}", json={"confirm": maya.email})
    assert r.status_code == 200
    users = workspace.user_root(maya.id).parent
    assert not workspace.user_root(maya.id).exists()
    assert not [p for p in users.iterdir() if p.name.startswith(f".deleted-{maya.id}-")]


# ------------------------------------------------------------------ the admin log


async def test_admin_log_lists_and_exports_every_change(people):
    owner, maya = await people("owner"), await people("member", name="=HYPERLINK(1)")
    for call in (
        owner.client.put(f"/api/admin/users/{maya.id}/role", json={"role": "admin"}),
        owner.client.post(f"/api/admin/users/{maya.id}/reset-password"),
        owner.client.post(f"/api/admin/users/{maya.id}/sign-out"),
        owner.client.post(f"/api/admin/users/{maya.id}/deactivate"),
        owner.client.post(f"/api/admin/users/{maya.id}/reactivate"),
    ):
        assert (await call).status_code == 200
    page = (await owner.client.get("/api/admin/events", params={"limit": 5})).json()
    assert [e["action"] for e in page["events"]] == [
        "reactivated",
        "deactivated",
        "signed_out",
        "password_reset",
        "role_changed",
    ]
    first = page["events"][-1]
    assert (
        first["actor"] == owner.email
        and first["target"] == maya.email
        and first["details"] == {"from": "member", "to": "admin"}
    )
    assert first["target_name"] == "=HYPERLINK(1)"
    r = await owner.client.get("/api/admin/events.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0] == ["at", "action", "by", "person", "details"]
    mine = [row for row in rows if row[3] == maya.email]
    assert [row[1] for row in mine][-5:] == [
        "role_changed",
        "password_reset",
        "signed_out",
        "deactivated",
        "reactivated",
    ]
    assert mine[-5][4] == "from=member; to=admin"
