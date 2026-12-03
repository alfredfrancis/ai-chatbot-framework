"""Invite links, sign-up limited to the company's email domains, and invite emails (through a fake SMTP server)."""

from __future__ import annotations

import email
import ssl
import time
from dataclasses import dataclass
from datetime import timedelta

import httpx
import pytest

from acf import bus, config, mailer
from acf.db import AdminEvent, Invite, Organization, User, session_scope, utcnow
from tests.fakes.fake_smtp import FakeSMTP, certificate

PASSWORD = "correct horse"
_n = iter(range(10**6))


@dataclass
class Person:
    client: httpx.AsyncClient
    id: int
    email: str


@pytest.fixture
async def app():
    from acf.main import create_app

    return create_app()


@pytest.fixture
async def clients(app):
    """new() is a fresh browser (its own cookies) on the app."""
    made: list[httpx.AsyncClient] = []

    def new() -> httpx.AsyncClient:
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=120)
        made.append(c)
        return c

    yield new
    for c in made:
        await c.aclose()


def address(prefix: str = "new", domain: str = "example.com") -> str:
    return f"{prefix}{next(_n)}-{time.time_ns()}@{domain}"


@pytest.fixture
async def people(clients):
    """make(role) signs up an account with that role."""

    async def make(role: str = "member") -> Person:
        c = clients()
        e = address(role)
        r = await c.post("/api/auth/signup", json={"email": e, "password": PASSWORD, "name": role.title()})
        assert r.status_code == 200, r.text
        uid = r.json()["user"]["id"]
        with session_scope() as db:
            db.get(User, uid).role = role
        return Person(c, uid, e)

    return make


@pytest.fixture(autouse=True)
def fresh_limits():
    """Each test counts its own tries."""
    bus.use(bus.LocalBus())
    yield
    bus.use(None)


@pytest.fixture
def domains():
    """Set the organization's allowed sign-up domains directly; cleared afterwards (other tests sign up freely)."""

    def put(*names: str) -> None:
        with session_scope() as db:
            org = db.get(Organization, 1)
            org.settings = {**(org.settings or {}), "allowed_domains": list(names)}

    yield put
    put()


def token_of(link: str) -> str:
    assert link.startswith(f"{config.settings.public_url}/invite#"), link
    return link.split("#", 1)[1]


def actions() -> list[tuple[str, str | None]]:
    with session_scope() as db:
        rows = db.query(AdminEvent).order_by(AdminEvent.id).all()
        return [(e.action, (e.details or {}).get("target")) for e in rows]


async def invite(by: Person, email: str, role: str = "member", **extra) -> dict:
    r = await by.client.post("/api/admin/invites", json={"email": email, "role": role, **extra})
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ invites


async def test_an_invite_link_signs_up_its_address_with_its_role_once(people, clients):
    owner = await people("owner")
    joiner = address("joiner")
    made = await invite(owner, joiner.upper())
    assert made["email"] == "off" and made["invite"]["email"] == joiner and made["invite"]["role"] == "member"
    token = token_of(made["link"])
    assert len(token) >= 43  # 32 random bytes, base64: 256 bits
    with session_scope() as db:  # only a hash is kept
        row = db.query(Invite).filter_by(email=joiner).one()
        assert token not in (row.token_hash, row.email) and len(row.token_hash) == 64
        assert row.expires_at - row.created_at == timedelta(days=7)

    listed = (await owner.client.get("/api/admin/invites")).json()
    assert listed["email"] is False
    assert [i["email"] for i in listed["invites"]].count(joiner) == 1
    assert "token" not in str(listed) and token not in str(listed)

    guest = clients()
    looked = await guest.post("/api/invites/lookup", json={"token": token})
    assert looked.status_code == 200, looked.text
    assert looked.json()["email"] == joiner and looked.json()["role"] == "member"
    assert looked.json()["invited_by"] == "Owner"

    r = await guest.post("/api/invites/accept", json={"token": token, "name": "Jo", "password": "a new password"})
    assert r.status_code == 200, r.text
    assert r.json()["user"] | {"id": 0} == {
        "id": 0,
        "email": joiner,
        "name": "Jo",
        "role": "member",
        "must_change_password": False,
    }
    assert (await guest.get("/api/auth/me")).json()["user"]["email"] == joiner  # signed in

    again = await clients().post("/api/invites/accept", json={"token": token, "name": "X", "password": "another one"})
    assert again.status_code == 410 and "already been used" in again.json()["detail"]
    assert (await clients().post("/api/invites/lookup", json={"token": token})).status_code == 410
    assert joiner not in [i["email"] for i in (await owner.client.get("/api/admin/invites")).json()["invites"]]
    signed_in = await clients().post("/api/auth/login", json={"email": joiner, "password": "a new password"})
    assert signed_in.status_code == 200
    assert ("invite_created", joiner) in actions() and ("invite_accepted", joiner) in actions()


async def test_expired_revoked_and_unknown_links_say_so(people, clients):
    admin = await people("admin")
    late = token_of((await invite(admin, address(), days=1))["link"])
    with session_scope() as db:
        row = db.query(Invite).order_by(Invite.id.desc()).first()
        row.expires_at = utcnow() - timedelta(seconds=1)
    r = await clients().post("/api/invites/lookup", json={"token": late})
    assert r.status_code == 410 and r.json()["detail"] == "This invite has expired. Ask an admin for a new one."

    cancelled_email = address()
    made = await invite(admin, cancelled_email)
    gone = await admin.client.delete(f"/api/admin/invites/{made['invite']['id']}")
    assert gone.status_code == 200
    accept = {"token": token_of(made["link"]), "name": "", "password": "a new password"}
    r = await clients().post("/api/invites/accept", json=accept)
    assert r.status_code == 410 and "cancelled" in r.json()["detail"]
    assert (await admin.client.delete(f"/api/admin/invites/{made['invite']['id']}")).status_code == 409
    assert ("invite_revoked", cancelled_email) in actions()
    with session_scope() as db:
        assert db.query(User).filter_by(email=cancelled_email).first() is None

    r = await clients().post("/api/invites/lookup", json={"token": "x" * 43})
    assert r.status_code == 404 and "isn't valid" in r.json()["detail"]


async def test_a_new_invite_replaces_the_pending_one_for_that_address(people, clients):
    admin = await people("admin")
    e = address()
    first = token_of((await invite(admin, e))["link"])
    second = token_of((await invite(admin, e))["link"])
    assert (await clients().post("/api/invites/lookup", json={"token": first})).status_code == 410
    assert (await clients().post("/api/invites/lookup", json={"token": second})).status_code == 200
    assert [i["email"] for i in (await admin.client.get("/api/admin/invites")).json()["invites"]].count(e) == 1


async def test_who_may_invite_whom(people, clients):
    owner, admin, member = await people("owner"), await people("admin"), await people("member")
    r = await admin.client.post("/api/admin/invites", json={"email": address(), "role": "admin"})
    assert r.status_code == 403 and r.json()["detail"] == "Only an owner can invite an admin."
    for by in (owner, admin):
        r = await by.client.post("/api/admin/invites", json={"email": address(), "role": "owner"})
        assert r.status_code == 422  # no invite grants owner
    for path in ("/api/admin/invites", "/api/admin/signin"):
        assert (await member.client.get(path)).status_code == 403
    assert (await member.client.post("/api/admin/invites", json={"email": address()})).status_code == 403

    made = await invite(owner, address(), role="admin")
    r = await clients().post("/api/invites/accept", json={"token": token_of(made["link"]), "password": "pass word 1"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"

    # Any admin may revoke a pending invite, an owner's admin invite included: revoking only takes access away.
    made = await invite(owner, address(), role="admin")
    assert (await admin.client.delete(f"/api/admin/invites/{made['invite']['id']}")).status_code == 200
    assert (await member.client.delete(f"/api/admin/invites/{made['invite']['id']}")).status_code == 403


async def test_an_address_that_has_an_account_is_refused(people, clients):
    admin, member = await people("admin"), await people("member")
    r = await admin.client.post("/api/admin/invites", json={"email": member.email})
    assert r.status_code == 409 and r.json()["detail"] == f"{member.email} already has an account."

    # The account appeared after the invite (they signed up): accepting refuses, and the invite stays pending.
    e = address()
    token = token_of((await invite(admin, e))["link"])
    assert (await clients().post("/api/auth/signup", json={"email": e, "password": PASSWORD})).status_code == 200
    r = await clients().post("/api/invites/accept", json={"token": token, "password": "pass word 1"})
    assert r.status_code == 409 and r.json()["detail"] == f"An account with {e} already exists. Sign in instead."
    assert e in [i["email"] for i in (await admin.client.get("/api/admin/invites")).json()["invites"]]


async def test_every_input_is_bounded(people, clients):
    admin = await people("admin")
    long_email = "a" * 310 + "@example.com"
    for body in (
        {"email": long_email},
        {"email": address(), "days": 31},
        {"email": address(), "days": 0},
        {"email": "not an address"},
    ):
        r = await admin.client.post("/api/admin/invites", json=body)
        assert r.status_code in (400, 422), (body, r.text)
    token = token_of((await invite(admin, address()))["link"])
    guest = clients()
    for body in (
        {"token": "x" * 101, "password": "pass word 1"},
        {"token": token, "password": "short"},
        {"token": token, "password": "p" * 201},
        {"token": token, "name": "n" * 201, "password": "pass word 1"},
    ):
        assert (await guest.post("/api/invites/accept", json=body)).status_code == 422, body
    assert (await admin.client.put("/api/admin/signin", json={"allowed_domains": ["a.com"] * 51})).status_code == 422
    r = await admin.client.put("/api/admin/signin", json={"allowed_domains": ["d" * 254]})
    assert r.status_code == 422


async def test_trying_links_is_rate_limited(people, clients):
    """Per token, every try counts; per client address, only links that don't work count."""
    from acf import invites

    admin = await people("admin")
    guest = clients()
    token = token_of((await invite(admin, address()))["link"])
    for _ in range(invites.TOKEN_TRIES):
        assert (await guest.post("/api/invites/lookup", json={"token": token})).status_code == 200
    r = await guest.post("/api/invites/lookup", json={"token": token})
    assert r.status_code == 429 and r.json()["detail"] == invites.TOO_MANY

    good = token_of((await invite(admin, address()))["link"])
    assert (await guest.post("/api/invites/lookup", json={"token": good})).status_code == 200  # good links don't add up
    for i in range(invites.ADDRESS_FAILURES):
        assert (await guest.post("/api/invites/lookup", json={"token": f"guess-{i}"})).status_code == 404
    r = await guest.post("/api/invites/accept", json={"token": good, "password": "pass word 1"})
    assert r.status_code == 429  # this address is refused, even with a good link, until the window ends
    bus.use(bus.LocalBus())  # a new window (test_bus covers windows ending)
    r = await guest.post("/api/invites/accept", json={"token": good, "password": "pass word 1"})
    assert r.status_code == 200


# ------------------------------------------------------------------ email


@pytest.fixture
def smtp(monkeypatch, tmp_path):
    """A fake mail server with STARTTLS (a self-signed certificate this test trusts) and a password."""
    cert, server_ctx = certificate(tmp_path)
    fake = FakeSMTP(tls=server_ctx, user="acf", password="smtp secret")
    for name, value in {
        "smtp_host": "127.0.0.1",
        "smtp_port": fake.port,
        "smtp_tls": "starttls",
        "smtp_user": "acf",
        "smtp_password": "smtp secret",
        "smtp_from": "AI Chatbot Framework <acf@example.com>",
    }.items():
        monkeypatch.setattr(config.settings, name, value)
    monkeypatch.setattr(mailer, "tls_context", lambda: ssl.create_default_context(cafile=str(cert)))
    yield fake
    fake.close()


async def test_an_invite_is_emailed_over_starttls_when_smtp_is_set(people, clients, smtp):
    owner = await people("owner")
    assert (await owner.client.get("/api/admin/invites")).json()["email"] is True
    assert (await owner.client.get("/api/admin/signin")).json()["email"] is True
    e = address()
    made = await invite(owner, e, role="admin", send_email=True)
    assert made["email"] == "sent" and made["email_error"] is None
    [mail] = smtp.mails
    assert mail.recipients == [e] and mail.tls and mail.user == "acf"
    msg = email.message_from_string(mail.data)
    assert msg["To"] == e and msg["Subject"] == "Owner invited you to AI Chatbot Framework"
    assert made["link"] in msg.get_payload() and "as an admin" in msg.get_payload()
    [listed] = [i for i in (await owner.client.get("/api/admin/invites")).json()["invites"] if i["email"] == e]
    assert listed["emailed_at"]
    # The emailed link works.
    r = await clients().post("/api/invites/accept", json={"token": token_of(made["link"]), "password": "pass word 1"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"


async def test_a_failed_email_keeps_the_invite(people, clients, smtp):
    owner = await people("owner")
    smtp.refuse = True
    e = address()
    made = await invite(owner, e, send_email=True)
    assert made["email"] == "failed" and made["email_error"] == "The mail server refused this address."
    assert e in [i["email"] for i in (await owner.client.get("/api/admin/invites")).json()["invites"]]
    assert (await clients().post("/api/invites/lookup", json={"token": token_of(made["link"])})).status_code == 200

    config.settings.smtp_port = 1  # nothing listens there
    made = await invite(owner, address(), send_email=True)
    assert made["email"] == "failed" and made["email_error"] == "Couldn't reach the mail server."


async def test_a_wrong_smtp_password_says_so(people, smtp):
    owner = await people("owner")
    config.settings.smtp_password = "wrong"
    made = await invite(owner, address(), send_email=True)
    assert made["email"] == "failed" and "ACF_SMTP_PASSWORD" in made["email_error"]
    assert smtp.mails == []


async def test_without_smtp_links_are_copied_not_emailed(people):
    owner = await people("owner")
    assert not mailer.configured()
    r = await owner.client.post("/api/admin/invites", json={"email": address(), "send_email": True})
    assert r.status_code == 400 and "Copy the link" in r.json()["detail"]
    assert (await invite(owner, address()))["email"] == "off"


def test_smtp_settings_are_checked_at_startup(monkeypatch):
    monkeypatch.setenv("ACF_SMTP_HOST", "mail.example.com")
    with pytest.raises(ValueError, match="ACF_SMTP_FROM"):
        config.Settings()
    monkeypatch.setenv("ACF_SMTP_FROM", "acf@example.com")
    assert config.Settings().smtp_port == 587 and config.Settings().smtp_tls == "starttls"
    monkeypatch.setenv("ACF_SMTP_TLS", "ssl")
    assert config.Settings().smtp_port == 465
    monkeypatch.setenv("ACF_SMTP_TLS", "plain")
    with pytest.raises(ValueError, match="ACF_SMTP_TLS"):
        config.Settings()


# ------------------------------------------------------------------ sign-up domains


async def test_admins_set_the_domains_that_may_sign_up(people, domains):
    admin = await people("admin")
    assert (await admin.client.get("/api/admin/signin")).json() == {
        "signup": "open",
        "allowed_domains": [],
        "email": False,
    }
    r = await admin.client.put("/api/admin/signin", json={"allowed_domains": [" Acme.COM ", "@acme.co.uk", "acme.com"]})
    assert r.status_code == 200, r.text
    assert r.json()["allowed_domains"] == ["acme.com", "acme.co.uk"] and r.json()["signup"] == "domains"
    with session_scope() as db:
        last = db.query(AdminEvent).order_by(AdminEvent.id.desc()).first()
        assert last.action == "signup_domains_changed" and last.actor_id == admin.id
        assert last.details["to"] == "acme.com, acme.co.uk"
    for bad in ("*.acme.com", "acme", "http://acme.com", "a b.com", "-acme.com"):
        r = await admin.client.put("/api/admin/signin", json={"allowed_domains": [bad]})
        assert r.status_code == 400 and "isn't a domain" in r.json()["detail"], bad
    r = await admin.client.put("/api/admin/signin", json={"allowed_domains": []})
    assert r.json()["signup"] == "open"


async def test_sign_up_follows_the_domains_and_allow_signup(people, clients, domains, monkeypatch):
    admin = await people("admin")  # the server has accounts: the first-account rule doesn't apply
    domains("acme.com")

    async def sign_up(e: str) -> httpx.Response:
        return await clients().post("/api/auth/signup", json={"email": e, "password": PASSWORD, "name": "N"})

    config_now = (await clients().get("/api/auth/config")).json()
    assert config_now["signup"] == "domains" and config_now["allowed_domains"] == ["acme.com"]
    assert (await sign_up(address(domain="ACME.com"))).status_code == 200  # any case
    for refused in (address(domain="eu.acme.com"), address(domain="acme.com.evil.com"), address(domain="gmail.com")):
        r = await sign_up(refused)
        assert r.status_code == 403, refused
        assert r.json()["detail"] == "Only email addresses at acme.com can sign up here. Ask an admin for an invite."

    monkeypatch.setattr(config.settings, "allow_signup", False)  # closed: invites only, whatever the domains say
    assert (await clients().get("/api/auth/config")).json()["signup"] == "closed"
    r = await sign_up(address(domain="acme.com"))
    assert r.status_code == 403 and "Ask an admin for an invite" in r.json()["detail"]
    made = await invite(admin, address(domain="gmail.com"))
    r = await clients().post("/api/invites/accept", json={"token": token_of(made["link"]), "password": "pass word 1"})
    assert r.status_code == 200

    monkeypatch.setattr(config.settings, "allow_signup", True)
    domains()  # open with no domains: anyone, as before
    assert (await clients().get("/api/auth/config")).json()["signup"] == "open"
    assert (await sign_up(address(domain="gmail.com"))).status_code == 200
