"""OAuth 2.1 client for remote MCP servers (authorization code + PKCE).

Flow (the browser does the redirect part):
1. Frontend calls POST /api/mcp/servers/{name}/oauth/start with its origin.
2. AI Chatbot Framework discovers the authorization server (RFC 9728 + RFC 8414), registers itself as a client
   (RFC 7591 dynamic registration) unless a client_id is configured, and returns the authorize URL.
3. The user signs in; the provider redirects to <origin>/oauth/callback?code=…&state=….
4. That frontend page posts code+state to POST /api/oauth/callback; AI Chatbot Framework exchanges the code for tokens.
5. Tokens are refreshed automatically before they expire.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

from acf import bus, netguard
from acf.db import OAuthToken, session_scope, utcnow

TIMEOUT = 20
# The wait for another refresh of the same connection: longer than one refresh request can take, as httpx's
# timeout applies to each phase (connect, write, read, pool).
HOLD_TIMEOUT = 4 * TIMEOUT + 10

log = logging.getLogger("acf.oauth")


class OAuthError(RuntimeError):
    pass


# Every request here goes to an address a user chose (the server, or one its metadata names), from this process:
# netguard keeps them to public addresses, and a reply's body is logged, never shown, so a refused request can't
# read a page back to the user.
def _refused(what: str, r: httpx.Response) -> OAuthError:
    log.warning("%s refused by %s (%s): %r", what, r.request.url, r.status_code, r.text[:300])
    return OAuthError(f"{what} failed: the sign-in server answered {r.status_code}.")


def _unreadable(what: str, r: httpx.Response) -> OAuthError:
    log.warning("%s: unreadable answer from %s: %r", what, r.request.url, r.text[:300])
    return OAuthError(f"{what} failed: the sign-in server's answer could not be read.")


def _json(r: httpx.Response) -> dict | None:
    try:
        data = r.json()
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def _path(url: str) -> str:
    p = urlparse(url).path.rstrip("/")
    return p


def parse_www_authenticate(header: str) -> dict[str, str]:
    return {k.lower(): v for k, v in re.findall(r'(\w+)="([^"]*)"', header or "")}


async def _get_json(client: httpx.AsyncClient, url: str) -> dict | None:
    try:
        r = await client.get(url, headers={"Accept": "application/json"})
    except (httpx.HTTPError, httpx.InvalidURL):
        return None
    if r.status_code != 200:
        return None
    return _json(r)


async def probe(server_url: str, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str]]:
    """Send a bare initialize request; return (status, parsed WWW-Authenticate)."""
    body = {
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "acf", "version": "1"},
        },
    }
    async with netguard.client(timeout=TIMEOUT) as client:
        try:
            r = await client.post(
                server_url,
                json=body,
                headers={"Accept": "application/json, text/event-stream", **(headers or {})},
            )
        except (httpx.HTTPError, httpx.InvalidURL):
            return 0, {}
    return r.status_code, parse_www_authenticate(r.headers.get("www-authenticate", ""))


async def discover(server_url: str) -> dict[str, Any]:
    """Return authorization-server metadata for an MCP server URL."""
    _, www = await probe(server_url)
    async with netguard.client(timeout=TIMEOUT, follow_redirects=True) as client:
        prm = None
        candidates = []
        if www.get("resource_metadata"):
            candidates.append(www["resource_metadata"])
        origin, path = _origin(server_url), _path(server_url)
        if path:
            candidates.append(f"{origin}/.well-known/oauth-protected-resource{path}")
        candidates.append(f"{origin}/.well-known/oauth-protected-resource")
        for url in candidates:
            prm = await _get_json(client, url)
            if prm:
                break
        servers = (prm or {}).get("authorization_servers")
        issuer = servers[0] if isinstance(servers, list) and servers and isinstance(servers[0], str) else origin
        iorigin, ipath = _origin(issuer), _path(issuer)
        meta_urls = []
        if ipath:
            meta_urls += [
                f"{iorigin}/.well-known/oauth-authorization-server{ipath}",
                f"{iorigin}/.well-known/openid-configuration{ipath}",
                f"{issuer.rstrip('/')}/.well-known/openid-configuration",
            ]
        meta_urls += [
            f"{iorigin}/.well-known/oauth-authorization-server",
            f"{iorigin}/.well-known/openid-configuration",
        ]
        meta = None
        for url in meta_urls:
            meta = await _get_json(client, url)
            if meta:
                break
        if not meta:
            meta = {
                "issuer": issuer,
                "authorization_endpoint": f"{iorigin}/authorize",
                "token_endpoint": f"{iorigin}/token",
                "registration_endpoint": f"{iorigin}/register",
            }
        meta["_resource"] = (prm or {}).get("resource") or server_url
        if prm and prm.get("scopes_supported") and not meta.get("scopes_supported"):
            meta["scopes_supported"] = prm["scopes_supported"]
        return meta


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _row(db, user_id: int, name: str) -> OAuthToken | None:
    return db.query(OAuthToken).filter_by(user_id=user_id, server_name=name).one_or_none()


async def start(user_id: int, name: str, server_url: str, oauth_cfg: dict, redirect_uri: str) -> str:
    try:
        return await _start(user_id, name, server_url, oauth_cfg, redirect_uri)
    except netguard.AddressError as e:
        raise OAuthError(str(e)) from None


async def _start(user_id: int, name: str, server_url: str, oauth_cfg: dict, redirect_uri: str) -> str:
    meta = await discover(server_url)
    if not isinstance(meta.get("authorization_endpoint"), str):
        raise OAuthError("Sign-in failed: the server's sign-in settings name no authorization endpoint.")
    with session_scope() as db:
        row = _row(db, user_id, name)
        if row is None:
            row = OAuthToken(user_id=user_id, server_name=name, server_url=server_url)
            db.add(row)
        client_info = row.get("client_json") if row.server_url == server_url else {}
        if oauth_cfg.get("client_id"):
            client_info = {
                "client_id": oauth_cfg["client_id"],
                "client_secret": oauth_cfg.get("client_secret", ""),
            }
        elif not client_info.get("client_id") or redirect_uri not in client_info.get("redirect_uris", []):
            reg = meta.get("registration_endpoint")
            if not reg:
                raise OAuthError(
                    "This server does not support automatic sign-up. Add an oauth.client_id to its configuration."
                )
            try:
                async with netguard.client(timeout=TIMEOUT) as client:
                    r = await client.post(
                        str(reg),
                        json={
                            "client_name": "AI Chatbot Framework",
                            "redirect_uris": [redirect_uri],
                            "grant_types": ["authorization_code", "refresh_token"],
                            "response_types": ["code"],
                            "token_endpoint_auth_method": "none",
                        },
                    )
            except (httpx.HTTPError, httpx.InvalidURL):
                raise OAuthError("Client registration failed: could not reach the sign-in server.") from None
            if r.status_code >= 400:
                raise _refused("Client registration", r)
            client_info = _json(r)
            if not client_info or not isinstance(client_info.get("client_id"), str):
                raise _unreadable("Client registration", r)
            client_info.setdefault("redirect_uris", [redirect_uri])
        verifier, challenge = _pkce()
        state = secrets.token_urlsafe(24)
        row.server_url = server_url
        row.put("metadata_json", meta)
        row.put("client_json", {**client_info, "redirect_uri": redirect_uri})
        row.pending_state = state
        row.pending_verifier = verifier
        row.updated_at = utcnow()

    # First, so a configuration can't replace the parameters the flow depends on.
    extra = oauth_cfg.get("authorize_params")
    params = {
        **(extra if isinstance(extra, dict) else {}),
        "response_type": "code",
        "client_id": client_info["client_id"],
        "redirect_uri": redirect_uri,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "resource": meta["_resource"],
    }
    scopes = oauth_cfg.get("scopes") or meta.get("scopes_supported")
    if scopes:
        params["scope"] = " ".join(scopes) if isinstance(scopes, list) else str(scopes)
    sep = "&" if "?" in meta["authorization_endpoint"] else "?"
    return f"{meta['authorization_endpoint']}{sep}{urlencode(params)}"


async def _token_request(meta: dict, client_info: dict, data: dict) -> dict:
    data = {**data, "client_id": client_info["client_id"]}
    auth = None
    if client_info.get("client_secret"):
        auth = (client_info["client_id"], client_info["client_secret"])
    try:
        async with netguard.client(timeout=TIMEOUT) as client:
            r = await client.post(
                str(meta.get("token_endpoint") or ""), data=data, auth=auth, headers={"Accept": "application/json"}
            )
    except netguard.AddressError as e:
        raise OAuthError(str(e)) from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise OAuthError("Token request failed: could not reach the sign-in server.") from None
    if r.status_code >= 400:
        raise _refused("Token request", r)
    tokens = _json(r)
    if not tokens or not isinstance(tokens.get("access_token"), str):
        raise _unreadable("Token request", r)
    try:
        if tokens.get("expires_in"):
            tokens["expires_at"] = time.time() + float(tokens["expires_in"])  # some servers send a string
    except (TypeError, ValueError):
        pass
    return tokens


async def complete(user_id: int, state: str, code: str) -> str:
    """Finish the flow. Returns the server name."""
    with session_scope() as db:
        row = db.query(OAuthToken).filter_by(user_id=user_id, pending_state=state).one_or_none()
        if row is None:
            raise OAuthError("This sign-in link is invalid or has expired. Please try again.")
        meta, client_info, verifier, name = (
            row.get("metadata_json"),
            row.get("client_json"),
            row.pending_verifier,
            row.server_name,
        )
    tokens = await _token_request(
        meta,
        client_info,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": client_info["redirect_uri"],
            "code_verifier": verifier,
            "resource": meta["_resource"],
        },
    )
    with session_scope() as db:
        row = db.query(OAuthToken).filter_by(user_id=user_id, pending_state=state).one()
        row.put("tokens_json", tokens)
        row.pending_state = None
        row.pending_verifier = None
        row.updated_at = utcnow()
    return name


def _stored(user_id: int, name: str, server_url: str) -> tuple[dict, dict, dict] | None:
    """(tokens, metadata, client) of a signed-in server, or None."""
    with session_scope() as db:
        row = _row(db, user_id, name)
        if row is None or row.server_url != server_url:
            return None
        tokens, meta, client_info = row.get("tokens_json"), row.get("metadata_json"), row.get("client_json")
    return (tokens, meta, client_info) if tokens.get("access_token") else None


def _expired(tokens: dict) -> bool:
    return bool(tokens.get("expires_at")) and tokens["expires_at"] - 60 < time.time()


async def access_token(user_id: int, name: str, server_url: str) -> str | None:
    """Return a valid access token for the server, refreshing it when needed."""
    stored = _stored(user_id, name, server_url)
    if stored is None:
        return None
    if not _expired(stored[0]):
        return stored[0]["access_token"]
    # One refresh at a time per connection, across processes: a provider that rotates refresh tokens
    # refuses the second use of one, which would sign the user out. Whoever waited reads the new token.
    try:
        async with bus.current().hold(f"oauth:{user_id}:{name}", timeout=HOLD_TIMEOUT):
            stored = _stored(user_id, name, server_url)
            if stored is None:
                return None
            if not _expired(stored[0]):
                return stored[0]["access_token"]
            tokens, meta, client_info = stored
            if not tokens.get("refresh_token"):
                return None
            try:
                new = await _token_request(
                    meta,
                    client_info,
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": tokens["refresh_token"],
                        "resource": meta["_resource"],
                    },
                )
            except OAuthError:
                return None
            new.setdefault("refresh_token", tokens["refresh_token"])
            with session_scope() as db:
                row = _row(db, user_id, name)
                if row:
                    row.put("tokens_json", new)
                    row.updated_at = utcnow()
            return new["access_token"]
    except TimeoutError:
        # The other refresh is still going, or its process died holding the turn: the sign-in itself is fine.
        stored = _stored(user_id, name, server_url)
        if stored is not None and not _expired(stored[0]):
            return stored[0]["access_token"]
        raise OAuthError("Could not refresh the sign-in. Please try again in a moment.") from None


def has_tokens(user_id: int, name: str) -> bool:
    with session_scope() as db:
        row = _row(db, user_id, name)
        return bool(row and row.get("tokens_json").get("access_token"))


def forget(user_id: int, name: str) -> None:
    with session_scope() as db:
        row = _row(db, user_id, name)
        if row:
            db.delete(row)
