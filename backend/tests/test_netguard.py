"""Addresses users choose (remote MCP servers, their OAuth endpoints, a model server) only reach public addresses
from the app's process, unless ACF_ALLOW_PRIVATE_HOSTS lists them (acf/netguard.py)."""

import ipaddress
import json

import httpx
import httpx2
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from acf import config, netguard
from tests.conftest import free_port, send, serve, use_model

CANARY = "CANARY-internal-admin-response"


async def new_chat(client) -> int:
    return (await client.post("/api/chats", json={})).json()["id"]


# What the lab server answers; each test sets what it needs.
LAB: dict = {}
HITS: list[str] = []


async def _mcp(request: Request) -> Response:
    HITS.append("mcp")
    return Response(status_code=401, headers={"WWW-Authenticate": f'Bearer resource_metadata="{LAB["prm"]}"'})


async def _prm(request: Request) -> Response:
    HITS.append("prm")
    return JSONResponse({"resource": LAB["base"] + "/mcp", "authorization_servers": [LAB["issuer"]]})


async def _as_meta(request: Request) -> Response:
    HITS.append("as")
    return JSONResponse(
        {
            "issuer": LAB["issuer"],
            "authorization_endpoint": LAB["base"] + "/authorize",
            "token_endpoint": LAB.get("token", LAB["base"] + "/token"),
            "registration_endpoint": LAB["register"],
        }
    )


async def _register(request: Request) -> Response:
    HITS.append("register")
    status, body = LAB.get("register_answer", (403, CANARY))
    return PlainTextResponse(body, status_code=status)


async def _echo(request: Request) -> Response:
    HITS.append("echo")
    return JSONResponse({"host": request.headers.get("host"), "path": request.url.path})


async def _redirect(request: Request) -> Response:
    return RedirectResponse(request.query_params["to"], status_code=302)


app = Starlette(
    routes=[
        Route("/mcp", _mcp, methods=["POST"]),
        Route("/prm", _prm),
        Route("/.well-known/oauth-authorization-server", _as_meta),
        Route("/register", _register, methods=["POST"]),
        Route("/echo", _echo),
        Route("/redirect", _redirect),
    ]
)


@pytest.fixture(scope="module")
def lab_url() -> str:
    port = free_port()
    serve(app, port)
    return f"http://127.0.0.1:{port}"


@pytest.fixture
def lab(lab_url):
    LAB.clear()
    HITS.clear()
    LAB.update(base=lab_url, prm=f"{lab_url}/prm", issuer=lab_url, register=f"{lab_url}/register")
    return lab_url


@pytest.fixture
def no_proxy_env(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


@pytest.fixture
def strict(monkeypatch):
    """No private address allowed, as on a server with ACF_ALLOW_PRIVATE_HOSTS unset."""
    monkeypatch.setattr(config.settings, "allow_private_hosts", "")


def _resolve_to(monkeypatch, table: dict[str, list[str]]) -> None:
    async def resolve(host: str, port: int) -> list[str]:
        if host in table:
            return table[host]
        raise OSError(f"unknown host {host}")

    monkeypatch.setattr(netguard, "_resolve", resolve)


# ------------------------------------------------------------------ addresses


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "0.0.0.0",
        "10.1.2.3",
        "172.17.0.1",
        "192.168.1.1",
        "100.64.0.1",  # carrier-grade NAT
        "169.254.169.254",  # cloud metadata
        "224.0.0.1",
        "239.1.1.1",
        "::1",
        "::",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped
        "::ffff:169.254.169.254",
        "2002:7f00:1::",  # 6to4 of 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254
        "64:ff9b::a00:1",  # NAT64 of 10.0.0.1
        "ff02::1",
    ],
)
def test_private_and_special_addresses_are_not_public(address):
    assert not netguard.is_public(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111", "64:ff9b::808:808"])
def test_public_addresses_are_public(address):
    assert netguard.is_public(ipaddress.ip_address(address))


async def test_allowance_by_name_by_range_and_everything(monkeypatch):
    _resolve_to(monkeypatch, {"mcp.internal": ["10.1.2.3"], "other.internal": ["10.9.9.9"]})
    monkeypatch.setattr(config.settings, "allow_private_hosts", "")
    with pytest.raises(netguard.AddressError, match="private network"):
        await netguard.check_url_async("http://mcp.internal/mcp")
    monkeypatch.setattr(config.settings, "allow_private_hosts", " MCP.internal. , 10.1.0.0/16")
    await netguard.check_url_async("http://mcp.internal/mcp")
    await netguard.check_url_async("http://10.1.200.4/mcp")
    with pytest.raises(netguard.AddressError):
        await netguard.check_url_async("http://other.internal/mcp")
    monkeypatch.setattr(config.settings, "allow_private_hosts", "*")
    await netguard.check_url_async("http://other.internal/mcp")
    await netguard.check_url_async("http://169.254.169.254/latest")


async def test_a_host_with_any_private_address_is_refused(monkeypatch, strict):
    # Whichever address the connection would use, both are checked: one private answer is enough to refuse.
    _resolve_to(monkeypatch, {"rebind.example": ["93.184.216.34", "127.0.0.1"]})
    with pytest.raises(netguard.AddressError):
        await netguard.check_url_async("https://rebind.example/")


def test_sync_check_refuses_literal_private_addresses(strict):
    for url in ("http://127.0.0.1:8000/", "http://[::1]/", "http://169.254.169.254/latest", "http://0.0.0.0/"):
        with pytest.raises(netguard.AddressError, match="private network"):
            netguard.check_url(url)
    with pytest.raises(netguard.AddressError, match="http"):
        netguard.check_url("file:///etc/passwd")


# ------------------------------------------------------------------ the transport


async def test_transport_refuses_a_private_address_before_connecting(lab, strict):
    async with netguard.client() as c:
        with pytest.raises(netguard.AddressError):
            await c.get(f"{lab}/echo")
    assert HITS == []


async def test_transport_connects_to_the_address_it_checked(lab, monkeypatch, no_proxy_env):
    # The name resolves once; the connection goes to that address and the server still sees the name.
    port = int(lab.rsplit(":", 1)[1])
    _resolve_to(monkeypatch, {"mcp.example": ["127.0.0.1"]})
    monkeypatch.setattr(config.settings, "allow_private_hosts", "127.0.0.0/8")
    async with netguard.client() as c:
        r = await c.get(f"http://mcp.example:{port}/echo")
    assert r.json() == {"host": f"mcp.example:{port}", "path": "/echo"}
    async with httpx2.AsyncClient(transport=netguard.transport(httpx2)) as c2:
        r2 = await c2.get(f"http://mcp.example:{port}/echo")
    assert r2.json()["host"] == f"mcp.example:{port}"


def _tls_files(tmp_path, name: str) -> tuple[str, str]:
    """A self-signed certificate for `name` (it is its own CA), as (cert, key) files."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return str(cert_file), str(key_file)


async def test_tls_to_the_checked_address_verifies_the_name(tmp_path, monkeypatch, no_proxy_env):
    # Connecting to the address, not the name, keeps HTTPS whole: the server is asked for the name (SNI) and its
    # certificate is checked against the name.
    import asyncio
    import ssl

    cert, key = _tls_files(tmp_path, "mcp.example")
    server_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server_ctx.load_cert_chain(cert, key)
    names: list[str | None] = []
    server_ctx.sni_callback = lambda sock, name, ctx: names.append(name)

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while (await reader.readline()).strip():
            pass
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=server_ctx)
    port = server.sockets[0].getsockname()[1]
    _resolve_to(monkeypatch, {"mcp.example": ["127.0.0.1"], "other.example": ["127.0.0.1"]})
    monkeypatch.setattr(config.settings, "allow_private_hosts", "127.0.0.0/8")
    client_ctx = ssl.create_default_context(cafile=cert)
    async with server, httpx.AsyncClient(transport=netguard.transport(httpx, verify=client_ctx)) as c:
        assert (await c.get(f"https://mcp.example:{port}/")).text == "ok"
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED|match"):
            await c.get(f"https://other.example:{port}/")
    assert names[0] == "mcp.example"


async def test_transport_checks_every_redirect(lab):
    async with netguard.client(follow_redirects=True) as c:
        assert (await c.get(f"{lab}/redirect", params={"to": f"{lab}/echo"})).status_code == 200
        with pytest.raises(netguard.AddressError):
            await c.get(f"{lab}/redirect", params={"to": "http://169.254.169.254/latest/meta-data/"})


async def test_transport_through_a_proxy_still_checks_the_host(monkeypatch, no_proxy_env):
    import asyncio

    lines: list[str] = []

    async def proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        lines.append((await reader.readline()).decode().strip())
        while (await reader.readline()).strip():
            pass
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(proxy, "127.0.0.1", 0)
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}")
    _resolve_to(monkeypatch, {"public.example": ["93.184.216.34"], "internal.example": ["10.0.0.7"]})
    async with server, netguard.client() as c:
        assert (await c.get("http://public.example/echo")).text == "ok"
        with pytest.raises(netguard.AddressError):
            await c.get("http://internal.example/echo")
        with pytest.raises(netguard.AddressError):
            await c.get("http://10.0.0.7/echo")
    assert lines == ["GET http://public.example/echo HTTP/1.1"]


async def test_an_unknown_host_is_a_connect_error(monkeypatch, strict):
    _resolve_to(monkeypatch, {})
    async with netguard.client() as c:
        with pytest.raises(httpx.ConnectError):
            await c.get("http://nowhere.example/")


# ------------------------------------------------------------------ remote MCP sign-in (the reported flow)


async def _add_server(client, url: str) -> None:
    r = await client.put("/api/mcp/servers/x", json={"transport": "http", "url": url})
    assert r.status_code == 200, r.text


async def _start(client):
    return await client.post("/api/mcp/servers/x/oauth/start", json={"redirect_uri": "http://app.local/oauth/callback"})


async def test_sign_in_metadata_pointing_at_a_private_address_is_refused(client, user, lab):
    # The server the member saved is allowed (127.0.0.1 in tests); its metadata points at the cloud's
    # metadata address. Nothing is fetched from there, and the member gets a 400, not the response.
    LAB["prm"] = "http://169.254.169.254/latest/prm.json"
    await _add_server(client, f"{lab}/mcp")
    r = await _start(client)
    assert r.status_code == 400
    assert "private network" in r.json()["detail"]


async def test_sign_in_registration_endpoint_on_a_private_address_is_refused(client, user, lab):
    LAB["register"] = "http://10.0.0.5/internal/admin-action"
    await _add_server(client, f"{lab}/mcp")
    r = await _start(client)
    assert r.status_code == 400 and "private network" in r.json()["detail"]
    assert "register" not in HITS


async def test_a_refused_registration_does_not_show_the_answer(client, user, lab):
    await _add_server(client, f"{lab}/mcp")
    r = await _start(client)
    assert r.status_code == 400
    assert r.json()["detail"] == "Client registration failed: the sign-in server answered 403."
    assert CANARY not in r.text and "register" in HITS


@pytest.mark.parametrize(
    "answer",
    [(200, "<html>not json</html>"), (200, json.dumps({"no": "client_id"})), (201, json.dumps([1, 2]))],
)
async def test_an_unreadable_registration_is_a_400_not_a_500(client, user, lab, answer):
    LAB["register_answer"] = answer
    await _add_server(client, f"{lab}/mcp")
    r = await _start(client)
    assert r.status_code == 400
    assert r.json()["detail"] == "Client registration failed: the sign-in server's answer could not be read."


async def test_an_unreachable_registration_endpoint_is_a_400_not_a_500(client, user, lab):
    LAB["register"] = "http://127.0.0.1:1/register"
    await _add_server(client, f"{lab}/mcp")
    r = await _start(client)
    assert r.status_code == 400
    assert r.json()["detail"] == "Client registration failed: could not reach the sign-in server."


async def test_a_private_server_url_is_refused(client, user, strict):
    await _add_server(client, "http://127.0.0.1:8000/api/")
    r = await _start(client)
    assert r.status_code == 400 and "127.0.0.1 is on a private network" in r.json()["detail"]


async def test_listing_a_private_server_reports_it_without_connecting(client, user):
    await _add_server(client, "http://169.254.169.254/mcp")
    servers = (await client.get("/api/mcp/servers")).json()["servers"]
    x = next(s for s in servers if s["name"] == "x")
    assert x["state"] == "error"
    assert x["error"].startswith("169.254.169.254 is on a private network")


async def test_token_request_to_a_private_address_is_refused(client, user, lab):
    from urllib.parse import parse_qs, urlparse

    LAB["register_answer"] = (201, json.dumps({"client_id": "c1"}))
    LAB["token"] = "http://10.0.0.5/token"
    await _add_server(client, f"{lab}/mcp")
    r = await _start(client)
    assert r.status_code == 200, r.text
    state = parse_qs(urlparse(r.json()["authorize_url"]).query)["state"][0]
    r = await client.post("/api/oauth/callback", json={"code": "anything", "state": state})
    assert r.status_code == 400 and "private network" in r.json()["detail"]


# ------------------------------------------------------------------ a user's model server


async def test_a_private_model_server_address_is_refused_on_save(client, user):
    for url in ("http://169.254.169.254/v1", "http://10.0.0.1:11434/v1", "http://[::1]:8000/v1"):
        r = await client.put("/api/settings/providers/openai", json={"base_url": url, "api_key": "k"})
        assert r.status_code == 400, url
        assert "private network" in r.json()["detail"]


async def test_a_private_model_server_address_is_refused_when_used(client, user, fake_llm_url, monkeypatch):
    # Saved while it was allowed; the operator then narrowed the allowance.
    await use_model(client, "openai:local-model", base_url=f"{fake_llm_url}/v1", api_key="k")
    monkeypatch.setattr(config.settings, "allow_private_hosts", "")
    turn = await send(client, await new_chat(client), "hi")
    assert turn.error and "private network" in turn.error


async def test_the_servers_own_model_address_is_not_checked(client, user, strict):
    # ACF_LLM_BASE_URL is the operator's (here the fake model on 127.0.0.1), so it is used as it is.
    turn = await send(client, await new_chat(client), "hi")
    assert turn.error is None, turn.error
