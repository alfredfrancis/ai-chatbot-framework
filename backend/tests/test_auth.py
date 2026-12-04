import time

import pytest


async def test_signup_login_logout(client):
    r = await client.get("/api/auth/me")
    assert r.status_code == 401

    r = await client.post("/api/auth/signup", json={"email": "Ana@Example.com", "password": "password123"})
    assert r.status_code == 200
    assert r.json()["user"]["email"] == "ana@example.com"
    assert (await client.get("/api/auth/me")).status_code == 200

    dup = await client.post("/api/auth/signup", json={"email": "ana@example.com", "password": "password123"})
    assert dup.status_code == 409

    await client.post("/api/auth/logout")
    assert (await client.get("/api/auth/me")).status_code == 401

    bad = await client.post("/api/auth/login", json={"email": "ana@example.com", "password": "nope-nope"})
    assert bad.status_code == 401
    ok = await client.post("/api/auth/login", json={"email": "ana@example.com", "password": "password123"})
    assert ok.status_code == 200
    assert (await client.get("/api/auth/me")).json()["user"]["email"] == "ana@example.com"


async def test_short_password_rejected(client):
    r = await client.post("/api/auth/signup", json={"email": "x@example.com", "password": "short"})
    assert r.status_code == 422


async def test_users_are_isolated(client, user):
    chat = (await client.post("/api/chats", json={})).json()
    await client.post("/api/auth/logout")
    await client.post("/api/auth/signup", json={"email": "other@example.com", "password": "password123"})
    assert (await client.get(f"/api/chats/{chat['id']}")).status_code == 404
    assert (await client.get("/api/chats")).json() == []


async def test_change_password_signs_out_other_sessions(client):
    import httpx

    from acf.main import create_app

    email = f"pw-{time.time_ns()}@example.com"
    await client.post("/api/auth/signup", json={"email": email, "password": "old password"})
    other = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
    )  # another browser
    async with other:
        await other.post("/api/auth/login", json={"email": email, "password": "old password"})
        assert (await other.get("/api/auth/me")).status_code == 200

        wrong = await client.post(
            "/api/auth/password", json={"current_password": "not it at all", "new_password": "new password"}
        )
        assert wrong.status_code == 400
        assert wrong.json()["detail"] == "Your current password is wrong"
        short = await client.post(
            "/api/auth/password", json={"current_password": "old password", "new_password": "short"}
        )
        assert short.status_code == 422

        ok = await client.post(
            "/api/auth/password", json={"current_password": "old password", "new_password": "new password"}
        )
        assert ok.status_code == 200
        assert (await client.get("/api/auth/me")).status_code == 200  # this browser stays signed in
        assert (await other.get("/api/auth/me")).status_code == 401  # every other one is signed out

    await client.post("/api/auth/logout")
    bad = await client.post("/api/auth/login", json={"email": email, "password": "old password"})
    assert bad.status_code == 401
    assert (await client.post("/api/auth/login", json={"email": email, "password": "new password"})).status_code == 200


async def test_change_password_needs_sign_in(client):
    r = await client.post("/api/auth/password", json={"current_password": "whatever1", "new_password": "whatever2"})
    assert r.status_code == 401


@pytest.fixture
def env(monkeypatch):
    """Set ACF_* variables for one test; settings are re-read and restored afterwards."""
    from acf import config

    def set_env(**values: str) -> None:
        for k, v in values.items():
            monkeypatch.setenv(f"ACF_{k}", v)
        config.reload_settings()

    yield set_env
    monkeypatch.undo()
    config.reload_settings()


def test_signup_default_follows_admin(env):
    from acf import config

    env()
    assert config.settings.allow_signup is True
    env(ADMIN_EMAIL="boss@example.com", ADMIN_PASSWORD="password123")
    assert config.settings.allow_signup is False
    env(ALLOW_SIGNUP="true")
    assert config.settings.allow_signup is True


def test_admin_env_must_be_complete(env):
    with pytest.raises(ValueError, match="both"):
        env(ADMIN_EMAIL="boss@example.com")
    with pytest.raises(ValueError, match="8 characters"):
        env(ADMIN_PASSWORD="short")


async def test_admin_account_from_env(client, env):
    from acf import auth, db, skills

    email = f"boss-{time.time_ns()}@example.com"
    env(ADMIN_EMAIL=email.upper(), ADMIN_PASSWORD="first password", ADMIN_NAME="Boss")
    with db.session_scope() as s:
        user_id = auth.ensure_admin(s).id
    assert (skills.skills_root(user_id) / "skill-creator" / "SKILL.md").exists()

    r = await client.post("/api/auth/login", json={"email": email, "password": "first password"})
    assert r.status_code == 200
    assert r.json()["user"] == {
        "id": user_id,
        "email": email,
        "name": "Boss",
        "role": "owner",
        "must_change_password": False,
    }

    # Signup is closed now that the main account exists.
    assert (await client.get("/api/auth/config")).json() == {
        "signup_allowed": False,
        "has_users": True,
        "signup": "closed",
        "allowed_domains": [],
        "sso": {"enabled": False, "name": "SSO", "only": False},
    }
    r = await client.post("/api/auth/signup", json={"email": "x@example.com", "password": "password123"})
    assert r.status_code == 403

    # Changing the password in the environment replaces it and signs old sessions out.
    env(ADMIN_PASSWORD="second password")
    with db.session_scope() as s:
        assert auth.ensure_admin(s).id == user_id
    assert (await client.get("/api/auth/me")).status_code == 401
    bad = await client.post("/api/auth/login", json={"email": email, "password": "first password"})
    assert bad.status_code == 401
    ok = await client.post("/api/auth/login", json={"email": email, "password": "second password"})
    assert ok.status_code == 200


async def test_admin_password_changed_in_the_app_survives_a_restart(client, env):
    from acf import auth, db

    email = f"boss-{time.time_ns()}@example.com"
    env(ADMIN_EMAIL=email, ADMIN_PASSWORD="env password")
    with db.session_scope() as s:
        auth.ensure_admin(s)
    await client.post("/api/auth/login", json={"email": email, "password": "env password"})
    r = await client.post(
        "/api/auth/password", json={"current_password": "env password", "new_password": "my own password"}
    )
    assert r.status_code == 200

    # A restart with the same ACF_ADMIN_PASSWORD keeps the password chosen in the app, and the session.
    with db.session_scope() as s:
        auth.ensure_admin(s)
    assert (await client.get("/api/auth/me")).status_code == 200
    assert (
        await client.post("/api/auth/login", json={"email": email, "password": "my own password"})
    ).status_code == 200

    # A new ACF_ADMIN_PASSWORD still wins: the way back in when the password is forgotten.
    env(ADMIN_PASSWORD="reset password")
    with db.session_scope() as s:
        auth.ensure_admin(s)
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (
        await client.post("/api/auth/login", json={"email": email, "password": "my own password"})
    ).status_code == 401
    assert (
        await client.post("/api/auth/login", json={"email": email, "password": "reset password"})
    ).status_code == 200


async def test_admin_account_from_before_the_password_change_feature(client, env):
    """Accounts made before the app remembered which ACF_ADMIN_PASSWORD it applied are not reset needlessly."""
    from acf import auth, db
    from acf.db import User

    email = f"boss-{time.time_ns()}@example.com"
    env(ADMIN_EMAIL=email, ADMIN_PASSWORD="env password")
    with db.session_scope() as s:
        auth.ensure_admin(s)
        s.query(User).filter_by(email=email).one().admin_password_hash = None  # as the previous release left it
    await client.post("/api/auth/login", json={"email": email, "password": "env password"})
    with db.session_scope() as s:
        auth.ensure_admin(s)
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_signup_is_committed_before_the_response_is_sent():
    """A client that connects the moment it has the cookie (e.g. the ACP WebSocket) must find its session."""
    import json

    from acf.auth import user_for_session
    from acf.db import session_scope
    from acf.main import create_app

    app = create_app()
    body = json.dumps({"email": f"race-{time.time_ns()}@example.com", "password": "correct horse"}).encode()
    seen: dict = {}

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            cookie = next(v.decode() for k, v in message["headers"] if k == b"set-cookie")
            token = cookie.split(";")[0].split("=", 1)[1]
            with session_scope() as db:  # another connection, as another request would use
                seen["user"] = user_for_session(db, token)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/auth/signup",
        "raw_path": b"/api/auth/signup",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    await app(scope, receive, send)
    assert seen["user"] is not None
