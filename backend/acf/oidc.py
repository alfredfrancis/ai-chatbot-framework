"""OIDC single sign-on: authorization code flow with PKCE, state, nonce, and ID token validation.

One identity provider is configured per install on the organization row (with client_secret in an
EncryptedText column). First-time sign-in creates a member account when the verified email's domain matches
the allowed domains (if any are listed). Optional SSO-only mode hides/blocks password sign-in for everyone
except owners, who keep password sign-in as a recovery path.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from sqlalchemy.orm import Session

from acf import admin, config, invites, skills, workspace
from acf.auth import active, allowed_domains, create_session, normal_email
from acf.db import ORG_ID, OidcLogin, Organization, User, session_scope, utcnow

log = logging.getLogger("acf.oidc")
TIMEOUT = 15
LOGIN_TTL = timedelta(minutes=10)
CLOCK_SKEW_S = 60
OIDC_COOKIE = "acf_oidc"

_RSA_HASHES: dict[str, Any] = {
    "RS256": hashes.SHA256,
    "RS384": hashes.SHA384,
    "RS512": hashes.SHA512,
}
_EC_HASHES: dict[str, Any] = {
    "ES256": hashes.SHA256,
    "ES384": hashes.SHA384,
    "ES512": hashes.SHA512,
}


class OidcError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _b64d(part: str) -> bytes:
    pad = "=" * (-len(part) % 4)
    return base64.urlsafe_b64decode(part + pad)


def _b64uint(part: str) -> int:
    return int.from_bytes(_b64d(part), "big")


def redirect_uri() -> str:
    return f"{config.settings.public_url.rstrip('/')}/api/auth/sso/callback"


def sso_only(db: Session) -> bool:
    org = db.get(Organization, ORG_ID)
    if not org or not org.oidc_issuer or not org.oidc_client_id:
        return False
    return bool((org.settings or {}).get("sso_only"))


def public_view(db: Session) -> dict[str, Any]:
    """What the sign-in screen needs before authentication."""
    org = db.get(Organization, ORG_ID)
    enabled = bool(org and org.oidc_issuer and org.oidc_client_id)
    return {
        "enabled": enabled,
        "name": (org.oidc_name or "SSO") if org and enabled else "SSO",
        "only": enabled and bool((org.settings or {}).get("sso_only")) if org else False,
    }


def admin_view(db: Session) -> dict[str, Any]:
    """What admins and owners see on Admin -> Sign-in (never returns the client secret)."""
    org = db.get(Organization, ORG_ID)
    enabled = bool(org and org.oidc_issuer and org.oidc_client_id)
    return {
        "enabled": enabled,
        "issuer": (org.oidc_issuer or "") if org else "",
        "client_id": (org.oidc_client_id or "") if org else "",
        "has_secret": bool(org and org.oidc_client_secret),
        "name": (org.oidc_name or "") if org else "",
        "sso_only": enabled and bool((org.settings or {}).get("sso_only")) if org else False,
    }


async def discover(issuer: str, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    base = issuer.strip().rstrip("/")
    url = f"{base}/.well-known/openid-configuration"
    own = client is None
    c = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) if own else client
    try:
        r = await c.get(url, headers={"Accept": "application/json"})
        if r.status_code != 200:
            raise OidcError(502, "Could not reach the SSO provider's discovery document.")
        meta = r.json()
    except OidcError:
        raise
    except Exception as e:  # noqa: BLE001
        raise OidcError(502, "Could not reach the SSO provider's discovery document.") from e
    finally:
        if own:
            await c.aclose()
    meta_issuer = str(meta.get("issuer") or "").rstrip("/")
    if meta_issuer != base:
        raise OidcError(502, "The SSO provider's issuer did not match its configuration.")
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not meta.get(key):
            raise OidcError(502, f"The SSO provider's discovery document is missing {key}.")
    return meta


def _save_login(state: str, nonce: str, verifier: str) -> None:
    now = utcnow()
    with session_scope() as db:
        db.query(OidcLogin).filter(OidcLogin.expires_at <= now).delete(synchronize_session=False)
        db.add(
            OidcLogin(
                state_hash=_hash(state),
                nonce=nonce,
                code_verifier=verifier,
                expires_at=now + LOGIN_TTL,
            )
        )


def _read_provider() -> tuple[str, str]:
    with session_scope() as db:
        org = db.get(Organization, ORG_ID)
        if not org or not org.oidc_issuer or not org.oidc_client_id:
            raise OidcError(404, "Single sign-on is not configured.")
        return org.oidc_issuer, org.oidc_client_id


async def start() -> tuple[str, str]:
    """Build the authorization redirect URL and store PKCE + state + nonce in oidc_logins."""
    issuer, client_id = await asyncio.to_thread(_read_provider)
    meta = await discover(issuer)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    await asyncio.to_thread(_save_login, state, nonce, verifier)
    params = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri(),
            "scope": "openid email profile",
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    sep = "&" if "?" in meta["authorization_endpoint"] else "?"
    return f"{meta['authorization_endpoint']}{sep}{params}", state


def _key_for_jwk(jwk: dict[str, Any]) -> Any:
    kty = jwk.get("kty")
    if kty == "RSA":
        pub = rsa.RSAPublicNumbers(_b64uint(jwk["e"]), _b64uint(jwk["n"]))
        return pub.public_key()
    if kty == "EC":
        curves = {"P-256": ec.SECP256R1(), "P-384": ec.SECP384R1(), "P-521": ec.SECP521R1()}
        curve = curves.get(jwk.get("crv", ""))
        if curve is None:
            raise OidcError(401, "Unsupported SSO signing curve.")
        pub = ec.EllipticCurvePublicNumbers(_b64uint(jwk["x"]), _b64uint(jwk["y"]), curve)
        return pub.public_key()
    if kty == "OKP" and jwk.get("crv") == "Ed25519":
        return ed25519.Ed25519PublicKey.from_public_bytes(_b64d(jwk["x"]))
    raise OidcError(401, "Unsupported SSO signing key type.")


def _verify_signature(signing_input: bytes, signature: bytes, alg: str, jwk: dict[str, Any]) -> None:
    key = _key_for_jwk(jwk)
    try:
        if alg in _RSA_HASHES and isinstance(key, rsa.RSAPublicKey):
            key.verify(signature, signing_input, padding.PKCS1v15(), _RSA_HASHES[alg]())
        elif alg in _EC_HASHES and isinstance(key, ec.EllipticCurvePublicKey):
            half = len(signature) // 2
            if len(signature) == 0 or len(signature) % 2 != 0:
                raise InvalidSignature()
            der = encode_dss_signature(int.from_bytes(signature[:half], "big"), int.from_bytes(signature[half:], "big"))
            key.verify(der, signing_input, ec.ECDSA(_EC_HASHES[alg]()))
        elif alg == "EdDSA" and isinstance(key, ed25519.Ed25519PublicKey):
            key.verify(signature, signing_input)
        else:
            raise OidcError(401, "Unsupported SSO token signature algorithm.")
    except InvalidSignature as e:
        raise OidcError(401, "Could not verify the SSO sign-in token.") from e


async def verify_id_token(
    id_token: str, meta: dict[str, Any], client_id: str, expected_nonce: str, client: httpx.AsyncClient
) -> dict[str, Any]:
    """Validate JWT signature against the provider's JWKS and check iss, aud, exp, nonce, email_verified."""
    parts = id_token.split(".")
    if len(parts) != 3:
        raise OidcError(401, "Invalid SSO sign-in token.")
    try:
        header = json.loads(_b64d(parts[0]))
        claims = json.loads(_b64d(parts[1]))
        signature = _b64d(parts[2])
    except Exception as e:  # noqa: BLE001
        raise OidcError(401, "Invalid SSO sign-in token.") from e

    alg = header.get("alg")
    if alg not in (*_RSA_HASHES, *_EC_HASHES, "EdDSA"):
        raise OidcError(401, "Unsupported SSO token algorithm.")

    r = await client.get(meta["jwks_uri"], headers={"Accept": "application/json"})
    if r.status_code != 200:
        raise OidcError(502, "Could not fetch the SSO provider's signing keys.")
    keys = r.json().get("keys") or []
    kid = header.get("kid")
    candidates = [k for k in keys if (not kid or k.get("kid") == kid) and k.get("use", "sig") == "sig"]
    if not candidates:
        raise OidcError(401, "No matching signing key from the SSO provider.")
    last_err: OidcError | None = None
    for jwk in candidates:
        try:
            _verify_signature(f"{parts[0]}.{parts[1]}".encode(), signature, alg, jwk)
            last_err = None
            break
        except OidcError as e:
            last_err = e
    if last_err is not None:
        raise last_err

    now = int(time.time())
    if str(claims.get("iss") or "").rstrip("/") != str(meta["issuer"]).rstrip("/"):
        raise OidcError(401, "SSO token issuer did not match.")
    aud = claims.get("aud")
    if isinstance(aud, list):
        if client_id not in aud or (len(aud) > 1 and claims.get("azp") != client_id):
            raise OidcError(401, "SSO token audience did not match.")
    elif aud != client_id:
        raise OidcError(401, "SSO token audience did not match.")
    exp = claims.get("exp")
    if not isinstance(exp, int | float) or exp <= now - CLOCK_SKEW_S:
        raise OidcError(401, "SSO sign-in token has expired.")
    nbf = claims.get("nbf")
    if isinstance(nbf, int | float) and nbf > now + CLOCK_SKEW_S:
        raise OidcError(401, "SSO sign-in token is not valid yet.")
    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, expected_nonce):
        raise OidcError(401, "SSO sign-in check failed. Try signing in again.")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise OidcError(401, "SSO token is missing a subject.")
    if claims.get("email_verified") is not True:
        raise OidcError(403, "Your SSO account does not have a verified email address.")
    email = normal_email(str(claims.get("email") or ""))
    if email is None:
        raise OidcError(403, "Your SSO account did not provide a valid email address.")
    return {**claims, "sub": sub, "email": email}


def _claim_login(state: str) -> tuple[str, str, str, str, str]:
    """Consume the pending OidcLogin row atomically and read the OIDC configuration."""
    now = utcnow()
    digest = _hash(state)
    with session_scope() as db:
        row = db.query(OidcLogin).filter(OidcLogin.state_hash == digest).first()
        if row is None:
            raise OidcError(400, "This sign-in link has expired or was already used. Try again.")
        nonce, verifier, expires_at = row.nonce, row.code_verifier, row.expires_at
        db.delete(row)
        if expires_at <= now:
            raise OidcError(400, "This sign-in session expired. Try again.")
        org = db.get(Organization, ORG_ID)
        if not org or not org.oidc_issuer or not org.oidc_client_id:
            raise OidcError(404, "Single sign-on is not configured.")
        return nonce, verifier, org.oidc_issuer, org.oidc_client_id, org.oidc_client_secret or ""


def _sign_in_or_create(sub: str, email: str, name: str) -> tuple[dict[str, Any], str]:
    """Find or create the account for a verified OIDC identity and create a session."""
    with session_scope() as db:
        admin.lock(db)
        user = db.query(User).filter(User.oidc_sub == sub).first()
        if user is None:
            user = db.query(User).filter(User.email == email).first()
            if user is not None:
                if user.oidc_sub is not None and user.oidc_sub != sub:
                    raise OidcError(403, "This email address is linked to a different SSO account.")
                if active(user) is None:
                    raise OidcError(403, "This account is deactivated. Ask an admin to turn it back on.")
                user.oidc_sub = sub
                admin.record(db, user, "sso_linked", user)
            else:
                domains = allowed_domains(db)
                if domains and email.partition("@")[2] not in domains:
                    listed = " or ".join(domains)
                    raise OidcError(403, f"Only email addresses at {listed} can sign in with SSO.")
                user = invites.new_account(db, email, name, "", "member")
                user.oidc_sub = sub
                db.flush()
                workspace.workspace_dir(user.id)
                skills.seed(user.id)
                admin.record(db, user, "sso_joined", user, role="member")
        elif active(user) is None:
            raise OidcError(403, "This account is deactivated. Ask an admin to turn it back on.")
        token = create_session(db, user)
        return {
            "id": user.id,
            "email": user.email,
            "name": user.name,
            "role": user.role,
            "must_change_password": user.must_change_password,
        }, token


async def finish(code: str, state: str, cookie_state: str | None) -> tuple[dict[str, Any], str]:
    """Exchange the authorization code, validate the ID token, and sign in or create the account."""
    if not state or not cookie_state or not hmac.compare_digest(state, cookie_state):
        raise OidcError(400, "Sign-in check failed. Try signing in again.")
    nonce, verifier, issuer, client_id, client_secret = await asyncio.to_thread(_claim_login, state)
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as client:
        meta = await discover(issuer, client)
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri(),
            "client_id": client_id,
            "code_verifier": verifier,
        }
        if client_secret:
            form["client_secret"] = client_secret
        r = await client.post(meta["token_endpoint"], data=form, headers={"Accept": "application/json"})
        if r.status_code != 200:
            raise OidcError(401, "Could not complete SSO sign-in with your provider.")
        id_token = r.json().get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OidcError(401, "The SSO provider did not return an ID token.")
        claims = await verify_id_token(id_token, meta, client_id, nonce, client)
    display_name = str(claims.get("name") or "").strip()[:200]
    return await asyncio.to_thread(_sign_in_or_create, claims["sub"], claims["email"], display_name)
