"""Invite links, sign-up limited to the company's email domains, and invite emails (through a fake SMTP server)."""

from __future__ import annotations

import asyncio
import email
import re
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
    assert (await admin.client.post("/api/admin/signin/domains", json={"domain": "d" * 255})).status_code == 422
    assert (await admin.client.post("/api/admin/signin/domains", json={"domain": ""})).status_code == 422


async def test_trying_links_is_rate_limited(people, clients):
    """Per known token, every try counts; per client address, only links that match nothing count."""
    from acf import invites

    admin = await people("admin")
    guest = clients()
    token = token_of((await invite(admin, address()))["link"])
    for _ in range(invites.TOKEN_TRIES):
        assert (await guest.post("/api/invites/lookup", json={"token": token})).status_code == 200
    r = await guest.post("/api/invites/lookup", json={"token": token})
    assert r.status_code == 429 and r.json()["detail"] == invites.TOO_MANY

    for i in range(invites.ADDRESS_FAILURES):
        assert (await guest.post("/api/invites/lookup", json={"token": f"guess-{i}"})).status_code == 404
    assert (await guest.post("/api/invites/lookup", json={"token": "one-more-guess"})).status_code == 429
    bus.use(bus.LocalBus())  # a new window (test_bus covers windows ending)
    assert (await guest.post("/api/invites/lookup", json={"token": "one-more-guess"})).status_code == 404


async def test_used_links_never_count_and_good_links_always_work(people, clients):
    """A whole office behind one address: old links (used, cancelled, expired) don't count against it, and once
    unknown links have used up its tries, a pending invite's link still works."""
    from acf import invites

    admin = await people("admin")
    guest = clients()
    made = await invite(admin, address())
    assert (await admin.client.delete(f"/api/admin/invites/{made['invite']['id']}")).status_code == 200
    for _ in range(invites.TOKEN_TRIES):
        r = await guest.post("/api/invites/lookup", json={"token": token_of(made["link"])})
        assert r.status_code == 410
    good = token_of((await invite(admin, address()))["link"])
    for i in range(invites.ADDRESS_FAILURES):
        assert (await guest.post("/api/invites/lookup", json={"token": f"guess-{i}"})).status_code == 404, i
    assert (await guest.post("/api/invites/lookup", json={"token": "guess-again"})).status_code == 429
    assert (await guest.post("/api/invites/lookup", json={"token": good})).status_code == 200
    r = await guest.post("/api/invites/accept", json={"token": good, "password": "pass word 1"})
    assert r.status_code == 200, r.text


class CountingBus(bus.LocalBus):
    """Records every name a hit is counted under: what a shared Redis would keep."""

    def __init__(self) -> None:
        super().__init__()
        self.counted: list[str] = []

    async def hits(self, name: str, window: float, add: int = 1) -> int:
        if add:
            self.counted.append(name)
        return await super().hits(name, window, add)


async def test_random_tokens_from_one_client_keep_nothing_once_refused(clients):
    from acf import invites

    counting = CountingBus()
    bus.use(counting)
    guest = clients()
    codes = [(await guest.post("/api/invites/lookup", json={"token": f"random-{i}"})).status_code for i in range(60)]
    assert codes == [404] * invites.ADDRESS_FAILURES + [429] * (60 - invites.ADDRESS_FAILURES)
    assert counting.counted == ["invite-failures:127.0.0.1"] * invites.ADDRESS_FAILURES  # no name per token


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


@pytest.fixture
def email_on(monkeypatch):
    """Email is set up (the tests that use this send nothing)."""
    monkeypatch.setattr(config.settings, "smtp_host", "127.0.0.1")
    monkeypatch.setattr(config.settings, "smtp_from", "acf@example.com")


DOMAINS = "/api/admin/signin/domains"


async def test_admins_add_and_remove_domains_one_at_a_time(people, domains, email_on):
    admin, other = await people("admin"), await people("admin")
    assert (await admin.client.get("/api/admin/signin")).json() == {
        "signup": "open",
        "allowed_domains": [],
        "email": True,
        "allow_signup": True,
        "sso": {"enabled": False, "issuer": "", "client_id": "", "has_secret": False, "name": "", "sso_only": False},
    }
    r = await admin.client.post(DOMAINS, json={"domain": " @Acme.COM "})
    assert r.status_code == 200, r.text
    assert r.json()["allowed_domains"] == ["acme.com"] and r.json()["signup"] == "domains"
    # Another admin, whose page still shows no domains, adds one: the first stays.
    r = await other.client.post(DOMAINS, json={"domain": "acme.co.uk"})
    assert r.json()["allowed_domains"] == ["acme.com", "acme.co.uk"]
    r = await admin.client.post(DOMAINS, json={"domain": "acme.com"})
    assert r.json()["allowed_domains"] == ["acme.com", "acme.co.uk"]
    with session_scope() as db:
        last = db.query(AdminEvent).order_by(AdminEvent.id.desc()).first()
        assert last.action == "signup_domains_changed" and last.actor_id == other.id
        assert (last.details["from"], last.details["to"]) == ("acme.com", "acme.com, acme.co.uk")
    for bad in ("*.acme.com", "acme", "http://acme.com", "a b.com", "-acme.com"):
        r = await admin.client.post(DOMAINS, json={"domain": bad})
        assert r.status_code == 400 and "isn't a domain" in r.json()["detail"], bad

    r = await other.client.delete(f"{DOMAINS}/acme.com")
    assert r.status_code == 200 and r.json()["allowed_domains"] == ["acme.co.uk"]
    r = await admin.client.delete(f"{DOMAINS}/ACME.com")  # removed already: nothing changes
    assert r.status_code == 200 and r.json()["allowed_domains"] == ["acme.co.uk"]
    r = await admin.client.delete(f"{DOMAINS}/acme.co.uk")
    assert r.json() == {
        "signup": "open",
        "allowed_domains": [],
        "email": True,
        "allow_signup": True,
        "sso": {"enabled": False, "issuer": "", "client_id": "", "has_secret": False, "name": "", "sso_only": False},
    }


async def test_domains_need_email(people, domains):
    """Sign-up by domain confirms each address by email. Without email set up no domain can be added, and
    domains listed before close sign-ups rather than let anyone in."""
    admin = await people("admin")
    r = await admin.client.post(DOMAINS, json={"domain": "acme.com"})
    assert r.status_code == 409 and "ACF_SMTP_HOST" in r.json()["detail"], r.text
    domains("acme.com")
    assert (await admin.client.get("/api/admin/signin")).json()["signup"] == "closed"
    assert (await admin.client.get("/api/auth/config")).json()["signup"] == "closed"
    r = await admin.client.post("/api/auth/signup", json={"email": address(domain="acme.com"), "password": PASSWORD})
    assert r.status_code == 403 and "Ask an admin for an invite" in r.json()["detail"]
    assert (await admin.client.delete(f"{DOMAINS}/acme.com")).status_code == 200  # removing always works


def mailed_link(smtp: FakeSMTP, to: str) -> str:
    [mail] = [m for m in smtp.mails if m.recipients == [to]]
    body = email.message_from_string(mail.data).get_payload(decode=True).decode()
    return re.search(r"http\S+", body).group(0)


def confirm_token(link: str) -> str:
    assert link.startswith(f"{config.settings.public_url}/confirm#"), link
    return link.split("#", 1)[1]


async def sign_up(clients, e: str, password: str = PASSWORD, name: str = "N") -> httpx.Response:
    return await clients().post("/api/auth/signup", json={"email": e, "password": password, "name": name})


async def test_a_domain_sign_up_makes_the_account_only_once_the_address_is_confirmed(people, clients, domains, smtp):
    admin = await people("admin")  # the server has accounts: the first-account rule doesn't apply
    domains("acme.com")
    joiner = address(domain="acme.com")
    guest = clients()
    r = await guest.post("/api/auth/signup", json={"email": joiner.upper(), "password": PASSWORD, "name": "Ceo"})
    assert r.status_code == 200, r.text
    assert "user" not in r.json() and r.json()["confirm"]["email"] == joiner
    assert (await guest.get("/api/auth/me")).status_code == 401  # no account yet, so not signed in
    with session_scope() as db:
        assert db.query(User).filter_by(email=joiner).first() is None
        row = db.query(Invite).filter_by(email=joiner).one()
        assert row.expires_at - row.created_at == timedelta(hours=24) and row.created_by is None
        assert row.password_hash.startswith("scrypt$") and PASSWORD not in row.password_hash

    [mail] = smtp.mails
    msg = email.message_from_string(mail.data)
    assert mail.recipients == [joiner] and msg["Subject"] == "Confirm your email address for AI Chatbot Framework"
    assert "Ceo" not in mail.data  # nothing the person typed goes into an email the server sends
    token = confirm_token(mailed_link(smtp, joiner))
    assert len(token) >= 43 and row.token_hash != token
    pending = (await admin.client.get("/api/admin/invites")).json()["invites"]
    assert joiner not in [i["email"] for i in pending]  # a sign-up isn't an invite

    looked = await clients().post("/api/invites/lookup", json={"token": token})
    assert looked.status_code == 200, looked.text
    assert looked.json() | {"expires_at": None} == {
        "kind": "signup",
        "email": joiner,
        "name": "Ceo",
        "role": "member",
        "invited_by": None,
        "expires_at": None,
    }
    # Opening the link isn't enough: it takes the password chosen at sign-up, so a sign-up someone else
    # started for this address can't be confirmed by its owner clicking the link.
    r = await guest.post("/api/invites/accept", json={"token": token, "password": "not the password"})
    assert r.status_code == 403 and r.json()["detail"] == "That isn't the password you chose when you signed up."
    r = await guest.post("/api/invites/accept", json={"token": token, "password": PASSWORD, "name": "Other"})
    assert r.status_code == 200, r.text
    assert r.json()["user"] | {"id": 0} == {
        "id": 0,
        "email": joiner,
        "name": "Ceo",
        "role": "member",
        "must_change_password": False,
    }
    assert (await guest.get("/api/auth/me")).json()["user"]["email"] == joiner  # signed in
    again = await clients().post("/api/invites/accept", json={"token": token, "password": PASSWORD})
    assert again.status_code == 410 and again.json()["detail"] == "This address is already confirmed. Sign in instead."
    assert (await clients().post("/api/auth/login", json={"email": joiner, "password": PASSWORD})).status_code == 200


async def test_signing_up_as_someone_else_doesnt_squat_their_address(people, clients, domains, smtp):
    admin = await people("admin")
    domains("acme.com")
    ceo = address("ceo", domain="acme.com")
    assert (await sign_up(clients, ceo, password="the attacker's")).status_code == 200
    made = await invite(admin, ceo)  # the real person's invite still works
    r = await clients().post("/api/invites/accept", json={"token": token_of(made["link"]), "password": "pass word 1"})
    assert r.status_code == 200, r.text
    # The attacker's sign-up is now for an address with an account.
    attackers = {"token": confirm_token(mailed_link(smtp, ceo)), "password": "the attacker's"}
    assert (await clients().post("/api/invites/accept", json=attackers)).status_code == 409


async def test_sign_up_follows_the_domains_and_allow_signup(people, clients, domains, smtp, monkeypatch):
    from acf import invites

    admin = await people("admin")
    domains("acme.com")

    config_now = (await clients().get("/api/auth/config")).json()
    assert config_now["signup"] == "domains" and config_now["allowed_domains"] == ["acme.com"]
    assert (await sign_up(clients, address(domain="ACME.com"))).json()["confirm"]  # any case
    for refused in (address(domain="eu.acme.com"), address(domain="acme.com.evil.com"), address(domain="gmail.com")):
        r = await sign_up(clients, refused)
        assert r.status_code == 403, refused
        assert r.json()["detail"] == "Only email addresses at acme.com can sign up here. Ask an admin for an invite."
    taken = address(domain="acme.com")
    with session_scope() as db:
        db.add(User(email=taken, name="", password_hash="x"))
    r = await sign_up(clients, taken)
    assert r.status_code == 409 and r.json()["detail"] == "An account with this email already exists"
    assert len(smtp.mails) == 1

    # The domain is removed before the link is opened: the sign-up no longer works.
    late = address(domain="acme.com")
    await sign_up(clients, late)
    domains("other.com")
    r = await clients().post("/api/invites/lookup", json={"token": confirm_token(mailed_link(smtp, late))})
    assert r.status_code == 410 and r.json()["detail"] == invites.SIGNUPS_CLOSED

    monkeypatch.setattr(config.settings, "allow_signup", False)  # closed: invites only, whatever the domains say
    assert (await clients().get("/api/auth/config")).json()["signup"] == "closed"
    r = await sign_up(clients, address(domain="other.com"))
    assert r.status_code == 403 and "Ask an admin for an invite" in r.json()["detail"]
    made = await invite(admin, address(domain="gmail.com"))
    r = await clients().post("/api/invites/accept", json={"token": token_of(made["link"]), "password": "pass word 1"})
    assert r.status_code == 200

    monkeypatch.setattr(config.settings, "allow_signup", True)
    domains()  # open with no domains: anyone, at once, as before
    assert (await clients().get("/api/auth/config")).json()["signup"] == "open"
    r = await sign_up(clients, address(domain="gmail.com"))
    assert r.status_code == 200 and r.json()["user"]["role"] == "member"
    assert len(smtp.mails) == 2


async def test_sign_up_emails_are_rate_limited(people, clients, domains, smtp):
    from acf import invites

    await people("admin")
    domains("acme.com")
    target = address(domain="acme.com")
    for _ in range(invites.SIGNUP_EMAILS):
        assert (await sign_up(clients, target)).status_code == 200
    r = await sign_up(clients, target)
    assert r.status_code == 429 and r.json()["detail"] == invites.TOO_MANY
    assert len(smtp.mails) == invites.SIGNUP_EMAILS
    sent = len(smtp.mails)
    for _ in range(invites.SIGNUP_ADDRESS - sent):
        assert (await sign_up(clients, address(domain="acme.com"))).status_code == 200
    assert (await sign_up(clients, address(domain="acme.com"))).status_code == 429  # this client address
    assert len(smtp.mails) == invites.SIGNUP_ADDRESS


async def test_a_failed_confirmation_email_says_so(people, clients, domains, smtp):
    await people("admin")
    domains("acme.com")
    smtp.refuse = True
    r = await sign_up(clients, address(domain="acme.com"))
    assert r.status_code == 503 and "Couldn't send" in r.json()["detail"]


# ------------------------------------------------------------------ an invite needs its inviter's access


async def test_an_invite_stops_working_when_its_inviter_loses_the_right_to_make_it(people, clients):
    owner, admin = await people("owner"), await people("admin")
    by_admin = token_of((await invite(admin, address()))["link"])
    by_owner = token_of((await invite(owner, address(), role="admin"))["link"])
    gone = await people("admin")
    by_gone = token_of((await invite(gone, address()))["link"])

    def change(uid: int, **values) -> None:  # straight in the database: the invite itself is untouched
        with session_scope() as db:
            for k, v in values.items():
                setattr(db.get(User, uid), k, v)

    change(admin.id, disabled_at=utcnow())
    change(owner.id, role="admin")
    with session_scope() as db:
        db.delete(db.get(User, gone.id))
    for token in (by_admin, by_owner, by_gone):
        for path in ("/api/invites/lookup", "/api/invites/accept"):
            r = await clients().post(path, json={"token": token, "password": "pass word 1"})
            assert r.status_code == 410, (path, r.text)
            assert r.json()["detail"] == "This invite is no longer valid. Ask an admin for a new one."
    change(admin.id, disabled_at=None)
    assert (await clients().post("/api/invites/lookup", json={"token": by_admin})).status_code == 200


async def test_deactivating_deleting_or_demoting_an_inviter_revokes_their_invites(people, clients):
    owner, deputy = await people("owner"), await people("owner")
    leaving, demoted, removed = await people("admin"), await people("admin"), await people("admin")
    links = {}
    for who in (deputy, leaving, demoted, removed):
        links[who.id, "member"] = await invite(who, address())
    links[deputy.id, "admin"] = await invite(deputy, address(), role="admin")

    async def pending() -> set[str]:
        return {i["email"] for i in (await owner.client.get("/api/admin/invites")).json()["invites"]}

    assert (await owner.client.post(f"/api/admin/users/{leaving.id}/deactivate")).status_code == 200
    assert (await owner.client.put(f"/api/admin/users/{demoted.id}/role", json={"role": "member"})).status_code == 200
    r = await owner.client.request("DELETE", f"/api/admin/users/{removed.id}", json={"confirm": removed.email})
    assert r.status_code == 200
    # An owner who becomes an admin keeps their member invites; their admin invite goes.
    assert (await owner.client.put(f"/api/admin/users/{deputy.id}/role", json={"role": "admin"})).status_code == 200

    left = await pending()
    assert links[deputy.id, "member"]["invite"]["email"] in left
    for key in ((leaving.id, "member"), (demoted.id, "member"), (removed.id, "member"), (deputy.id, "admin")):
        e = links[key]["invite"]["email"]
        assert e not in left, key
        r = await clients().post("/api/invites/lookup", json={"token": token_of(links[key]["link"])})
        assert r.status_code == 410 and "cancelled" in r.json()["detail"]
    with session_scope() as db:
        reasons = {
            e.details["target"]: e.details.get("reason")
            for e in db.query(AdminEvent).filter_by(action="invite_revoked")
            if e.actor_id == owner.id
        }
    assert reasons == {
        links[leaving.id, "member"]["invite"]["email"]: "the person who invited them was deactivated",
        links[demoted.id, "member"]["invite"]["email"]: "the person who invited them is no longer an admin",
        links[removed.id, "member"]["invite"]["email"]: "the person who invited them was deleted",
        links[deputy.id, "admin"]["invite"]["email"]: "the person who invited them is no longer an owner",
    }


# ------------------------------------------------------------------ races


async def test_revoking_an_invite_accepted_meanwhile_says_so(people, clients):
    from acf import admin as admin_mod
    from acf import invites

    admin = await people("admin")
    made = await invite(admin, address())
    with session_scope() as db:
        stale = db.get(Invite, made["invite"]["id"])  # read while still pending...
        assert stale.accepted_at is None
        r = await clients().post(
            "/api/invites/accept", json={"token": token_of(made["link"]), "password": "pass word 1"}
        )
        assert r.status_code == 200  # ...accepted and committed meanwhile...
        with pytest.raises(admin_mod.Refused) as refused:
            invites.revoke(db, db.get(User, admin.id), made["invite"]["id"])  # ...then revoked
        assert refused.value.status == 409
    with session_scope() as db:
        row = db.get(Invite, made["invite"]["id"])
        assert row.accepted_at is not None and row.revoked_at is None


async def test_an_accept_that_loses_to_a_revoke_says_cancelled(people, clients, monkeypatch):
    from acf import invites

    admin = await people("admin")
    made = await invite(admin, address())
    find = invites.find

    def find_then_revoke(db, token):
        inv = find(db, token)
        with session_scope() as other:  # an admin revokes it between the check and the claim
            other.get(Invite, inv.id).revoked_at = utcnow()
        return inv

    monkeypatch.setattr(invites, "find", find_then_revoke)
    r = await clients().post("/api/invites/accept", json={"token": token_of(made["link"]), "password": "pass word 1"})
    assert r.status_code == 410 and r.json()["detail"] == invites.REFUSAL["revoked"]


async def test_two_invites_for_one_address_at_once_leave_one_pending(people, monkeypatch):
    import threading

    from acf import invites

    owner = await people("owner")
    e = address()
    both = threading.Barrier(2)
    pending = invites._pending

    def meet_then_read(db):  # each create reads the pending invites at the same moment, if nothing stops it
        try:
            both.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        return pending(db)

    monkeypatch.setattr(invites, "_pending", meet_then_read)
    made = await asyncio.gather(*(owner.client.post("/api/admin/invites", json={"email": e}) for _ in range(2)))
    assert [r.status_code for r in made] == [200, 200]
    monkeypatch.setattr(invites, "_pending", pending)
    assert [i["email"] for i in (await owner.client.get("/api/admin/invites")).json()["invites"]].count(e) == 1


async def test_a_sign_up_racing_an_invite_for_its_address_is_refused_not_an_error(clients, monkeypatch):
    """Between sign-up's check that the address is free and its insert, an accepted invite makes the account."""
    from acf import db as database
    from acf.api import routes

    if database._engine.dialect.name == "sqlite":
        pytest.skip("SQLite lets one writer in at a time: sign-up holds it from its check to its insert")
    e = address()
    hash_password = routes.hash_password

    def hash_then_race(password: str) -> str:
        with session_scope() as other:
            other.add(User(email=e, name="", password_hash="x"))
        return hash_password(password)

    monkeypatch.setattr(routes, "hash_password", hash_then_race)
    r = await sign_up(clients, e)
    assert r.status_code == 409, r.text


# ------------------------------------------------------------------ addresses


@pytest.mark.parametrize(
    "raw",
    [
        "a@x.com,b",
        "a@x.com,b@y.com",
        "a@x.com, b@y.com",
        "<a@x.com>",
        '"a"@x.com',
        "a(b)@x.com",
        "a;b@x.com",
        "a\x00@x.com",
        "a@x.com\r\nBcc: z@y.com",
        "a@x..com",
        "a@-x.com",
    ],
)
async def test_an_address_has_only_the_characters_an_address_may_have(people, raw):
    from acf.auth import normal_email

    assert normal_email(raw) is None
    admin = await people("admin")
    r = await admin.client.post("/api/admin/invites", json={"email": raw})
    assert r.status_code == 400, r.text


def test_ordinary_addresses_are_fine():
    from acf.auth import normal_email

    for raw, want in [
        (" Ann.Lee+ai@Acme.CO.uk ", "ann.lee+ai@acme.co.uk"),
        ("o'brien@acme.com", "o'brien@acme.com"),
        ("x_y-z@mail.acme-corp.com", "x_y-z@mail.acme-corp.com"),
    ]:
        assert normal_email(raw) == want
