"""OIDC single sign-on (acf.oidc): PKCE, state, nonce, ID token checks, provisioning, and SSO-only mode."""

from __future__ import annotations

import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import text

from acf import config, oidc, secrets_box
from acf.db import ORG_ID, AdminEvent, Organization, User, session_scope, utcnow
from tests.fakes.fake_oidc import FakeOidc

PASSWORD = "correct horse"


@pytest.fixture
def idp():
    server = FakeOidc()
    yield server
    server.close()


@pytest.fixture
async def clients():
    from acf.main import create_app

    app = create_app()
    made: list[httpx.AsyncClient] = []

    def new() -> httpx.AsyncClient:
        c = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=config.settings.public_url,
            timeout=120,
            follow_redirects=False,
        )
        made.append(c)
        return c

    yield new
    for c in made:
        await c.aclose()


@pytest.fixture
async def owner(clients, monkeypatch):
    monkeypatch.setattr(config.settings, "public_url", "http://test")
    c = clients()
    email = f"sso-owner-{time.time_ns()}@example.com"
    r = await c.post("/api/auth/signup", json={"email": email, "password": PASSWORD, "name": "Olivia"})
    assert r.status_code == 200, r.text
    uid = r.json()["user"]["id"]
    with session_scope() as db:
        db.get(User, uid).role = "owner"
    yield c, uid, email
    await c.delete("/api/admin/signin/sso")


@pytest.fixture
def domains():
    def put(*names: str) -> None:
        with session_scope() as db:
            org = db.get(Organization, ORG_ID)
            org.settings = {**(org.settings or {}), "allowed_domains": list(names)}

    yield put
    put()


async def _configure_sso(owner_client: httpx.AsyncClient, idp: FakeOidc, **extra) -> dict:
    payload = {
        "issuer": idp.issuer,
        "client_id": idp.client_id,
        "client_secret": idp.client_secret,
        "name": "Acme SSO",
        "sso_only": False,
        **extra,
    }
    r = await owner_client.put("/api/admin/signin/sso", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


async def _authorize_on_idp(auth_url: str, email: str, name: str = "Alice", sub: str = "sub-1") -> str:
    parsed = urlparse(auth_url)
    params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    async with httpx.AsyncClient(follow_redirects=False) as http:
        r = await http.post(
            f"{parsed.scheme}://{parsed.netloc}{parsed.path}",
            data={**params, "email": email, "name": name, "sub": sub},
        )
    assert r.status_code == 302
    return r.headers["location"]


async def test_oidc_config_is_owner_only_and_secret_is_encrypted_at_rest(owner, clients, idp):
    owner_c, _, _ = owner
    admin_c = clients()
    r = await admin_c.post(
        "/api/auth/signup", json={"email": f"adm-{time.time_ns()}@example.com", "password": PASSWORD}
    )
    with session_scope() as db:
        db.get(User, r.json()["user"]["id"]).role = "admin"

    assert (
        await admin_c.put("/api/admin/signin/sso", json={"issuer": idp.issuer, "client_id": "x"})
    ).status_code == 403
    assert (await admin_c.delete("/api/admin/signin/sso")).status_code == 403

    data = await _configure_sso(owner_c, idp)
    assert data["sso"] == {
        "enabled": True,
        "issuer": idp.issuer,
        "client_id": idp.client_id,
        "has_secret": True,
        "name": "Acme SSO",
        "sso_only": False,
    }
    assert idp.client_secret not in str(data)
    with session_scope() as db:
        raw = db.execute(text("SELECT oidc_client_secret FROM organizations WHERE id = 1")).scalar_one()
        assert raw.startswith(secrets_box.PREFIX)
        assert idp.client_secret not in raw
        assert db.get(Organization, ORG_ID).oidc_client_secret == idp.client_secret

    # Updating other fields with client_secret=None keeps the stored secret.
    updated = await _configure_sso(owner_c, idp, client_secret=None, name="Okta")
    assert updated["sso"]["has_secret"] is True and updated["sso"]["name"] == "Okta"
    with session_scope() as db:
        assert db.get(Organization, ORG_ID).oidc_client_secret == idp.client_secret


async def test_oidc_login_provisions_member_matches_domains_and_logs_events(owner, clients, domains, idp):
    owner_c, _, _ = owner
    await _configure_sso(owner_c, idp)
    domains("acme.test")

    # Disallowed domain is refused on first sign-in.
    guest = clients()
    start = await guest.get("/api/auth/sso/start")
    assert start.status_code == 302
    cb = await _authorize_on_idp(start.headers["location"], "bob@outsider.test", name="Bob", sub="sub-bob")
    done = await guest.get(urlparse(cb).path + "?" + urlparse(cb).query)
    assert done.status_code == 302 and "sso_error=" in done.headers["location"]
    assert (await guest.get("/api/auth/me")).status_code == 401

    # Allowed domain creates a member account and signs in.
    guest2 = clients()
    start2 = await guest2.get("/api/auth/sso/start")
    cb2 = await _authorize_on_idp(start2.headers["location"], "alice@ACME.test", name="Alice", sub="sub-alice")
    done2 = await guest2.get(urlparse(cb2).path + "?" + urlparse(cb2).query)
    assert done2.status_code == 302 and done2.headers["location"] == "/"
    me = await guest2.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "alice@acme.test" and me.json()["user"]["role"] == "member"

    # Replaying the same callback state/code is refused.
    replay = await guest2.get(urlparse(cb2).path + "?" + urlparse(cb2).query)
    assert replay.status_code == 302 and "sso_error=" in replay.headers["location"]

    # Signing in again reuses the same account and records sso_joined once.
    guest3 = clients()
    start3 = await guest3.get("/api/auth/sso/start")
    cb3 = await _authorize_on_idp(start3.headers["location"], "alice@acme.test", name="Alice", sub="sub-alice")
    done3 = await guest3.get(urlparse(cb3).path + "?" + urlparse(cb3).query)
    assert done3.status_code == 302 and done3.headers["location"] == "/"
    with session_scope() as db:
        assert db.query(User).filter_by(email="alice@acme.test").count() == 1
        assert db.query(AdminEvent).filter_by(action="sso_joined").count() == 1


async def test_oidc_links_existing_user_refuses_sub_mismatch_and_deactivated(owner, clients, idp):
    owner_c, _, _ = owner
    await _configure_sso(owner_c, idp)

    existing = clients()
    e = f"existing-{time.time_ns()}@acme.test"
    uid = (await existing.post("/api/auth/signup", json={"email": e, "password": PASSWORD})).json()["user"]["id"]

    guest = clients()
    start = await guest.get("/api/auth/sso/start")
    cb = await _authorize_on_idp(start.headers["location"], e, name="Existing", sub="sub-real")
    done = await guest.get(urlparse(cb).path + "?" + urlparse(cb).query)
    assert done.status_code == 302 and done.headers["location"] == "/"
    assert (await guest.get("/api/auth/me")).json()["user"]["id"] == uid

    # Different OIDC sub for the same email is refused.
    attacker = clients()
    start2 = await attacker.get("/api/auth/sso/start")
    cb2 = await _authorize_on_idp(start2.headers["location"], e, name="Evil", sub="sub-other")
    done2 = await attacker.get(urlparse(cb2).path + "?" + urlparse(cb2).query)
    assert done2.status_code == 302 and "sso_error=" in done2.headers["location"]

    # Deactivated account is refused.
    with session_scope() as db:
        db.get(User, uid).disabled_at = utcnow()
    guest2 = clients()
    start3 = await guest2.get("/api/auth/sso/start")
    cb3 = await _authorize_on_idp(start3.headers["location"], e, name="Existing", sub="sub-real")
    done3 = await guest2.get(urlparse(cb3).path + "?" + urlparse(cb3).query)
    assert done3.status_code == 302 and "deactivated" in done3.headers["location"]


async def test_oidc_only_mode_keeps_owner_passwords_and_blocks_others(owner, clients, idp):
    owner_c, _, owner_email = owner
    member_email = f"mem-{time.time_ns()}@example.com"
    member_c = clients()
    await member_c.post("/api/auth/signup", json={"email": member_email, "password": PASSWORD})

    await _configure_sso(owner_c, idp, sso_only=True)
    cfg = (await clients().get("/api/auth/config")).json()
    assert cfg["sso"] == {"enabled": True, "name": "Acme SSO", "only": True}
    assert cfg["signup_allowed"] is False

    assert (
        await clients().post("/api/auth/login", json={"email": member_email, "password": PASSWORD})
    ).status_code == 403
    assert (
        await clients().post(
            "/api/auth/signup", json={"email": f"x-{time.time_ns()}@example.com", "password": PASSWORD}
        )
    ).status_code == 403
    assert (
        await clients().post("/api/auth/login", json={"email": owner_email, "password": PASSWORD})
    ).status_code == 200


async def test_id_token_validation_rejects_bad_tokens(idp):
    async with httpx.AsyncClient() as http:
        meta = await oidc.discover(idp.issuer, http)
        base = {
            "iss": idp.issuer,
            "aud": idp.client_id,
            "iat": int(time.time()),
            "exp": int(time.time()) + 300,
            "nonce": "nonce-1",
            "sub": "sub-1",
            "email": "a@acme.test",
            "email_verified": True,
        }
        good = idp.sign_id_token(base)
        assert (await oidc.verify_id_token(good, meta, idp.client_id, "nonce-1", http))["email"] == "a@acme.test"

        bad_cases = [
            idp.sign_id_token({**base, "nonce": "wrong"}),
            idp.sign_id_token({**base, "iss": "https://evil.example"}),
            idp.sign_id_token({**base, "aud": "other-client"}),
            idp.sign_id_token({**base, "exp": int(time.time()) - 120}),
            idp.sign_id_token({**base, "email_verified": False}),
            idp.sign_id_token(base, header_extra={"alg": "none"}),
            good[:-3] + "AAA",
        ]
        for tok in bad_cases:
            with pytest.raises(oidc.OidcError):
                await oidc.verify_id_token(tok, meta, idp.client_id, "nonce-1", http)
