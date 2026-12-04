"""A fake OpenID Connect identity provider (Discovery, JWKS, Authorization Code + PKCE, RS256 ID tokens).

Used by backend tests (FakeOidc) and Playwright e2e tests (`python -m tests.fakes.fake_oidc --port 9310`).
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _int_b64(n: int) -> str:
    length = (n.bit_length() + 7) // 8
    return _b64e(n.to_bytes(length, "big"))


class FakeOidc:
    def __init__(self, port: int = 0, client_id: str = "acf-client", client_secret: str = "acf-secret"):
        self.client_id = client_id
        self.client_secret = client_secret
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "fake-key-1"
        self.codes: dict[str, dict[str, Any]] = {}
        self.default_user: dict[str, Any] = {
            "sub": "oidc-user-1",
            "email": "alice@acme.test",
            "email_verified": True,
            "name": "Alice",
        }
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def _send_json(self, data: Any, status: int = 200) -> None:
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_html(self, content: str, status: int = 200) -> None:
                body = content.encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path == "/.well-known/openid-configuration":
                    self._send_json(
                        {
                            "issuer": outer.issuer,
                            "authorization_endpoint": f"{outer.issuer}/authorize",
                            "token_endpoint": f"{outer.issuer}/token",
                            "jwks_uri": f"{outer.issuer}/jwks.json",
                            "response_types_supported": ["code"],
                            "subject_types_supported": ["public"],
                            "id_token_signing_alg_values_supported": ["RS256"],
                        }
                    )
                    return
                if parsed.path == "/jwks.json":
                    pub = outer.key.public_key().public_numbers()
                    self._send_json(
                        {
                            "keys": [
                                {
                                    "kty": "RSA",
                                    "kid": outer.kid,
                                    "use": "sig",
                                    "alg": "RS256",
                                    "n": _int_b64(pub.n),
                                    "e": _int_b64(pub.e),
                                }
                            ]
                        }
                    )
                    return
                if parsed.path == "/authorize":
                    q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                    if q.get("client_id") != outer.client_id or q.get("code_challenge_method") != "S256":
                        self._send_html("Bad OIDC request", 400)
                        return
                    email = html.escape(outer.default_user["email"])
                    name = html.escape(outer.default_user["name"])
                    sub = html.escape(outer.default_user["sub"])
                    fields = "".join(
                        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">' for k, v in q.items()
                    )
                    self._send_html(
                        f"""<!doctype html><html><body style="font-family:sans-serif;padding:40px;max-width:420px">
<h1>Sign in with Fake IdP</h1>
<form method="post" action="/authorize">
{fields}
<label>Email <input name="email" value="{email}" style="display:block;margin:6px 0 12px;width:100%"></label>
<label>Name <input name="name" value="{name}" style="display:block;margin:6px 0 12px;width:100%"></label>
<label>Subject <input name="sub" value="{sub}" style="display:block;margin:6px 0 12px;width:100%"></label>
<button type="submit">Continue to AI Chatbot Framework</button>
</form></body></html>"""
                    )
                    return
                self.send_error(404)

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode()
                if parsed.path == "/authorize":
                    form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                    code = secrets.token_urlsafe(16)
                    outer.codes[code] = {
                        "client_id": form["client_id"],
                        "redirect_uri": form["redirect_uri"],
                        "challenge": form["code_challenge"],
                        "nonce": form["nonce"],
                        "user": {
                            "sub": form.get("sub") or outer.default_user["sub"],
                            "email": form.get("email") or outer.default_user["email"],
                            "email_verified": outer.default_user.get("email_verified", True),
                            "name": form.get("name") or outer.default_user["name"],
                        },
                    }
                    target = f"{form['redirect_uri']}?{urlencode({'code': code, 'state': form.get('state', '')})}"
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.end_headers()
                    return
                if parsed.path == "/token":
                    form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
                    info = outer.codes.pop(form.get("code", ""), None)
                    if not info:
                        self._send_json({"error": "invalid_grant"}, 400)
                        return
                    if form.get("client_id") != outer.client_id:
                        self._send_json({"error": "invalid_client"}, 401)
                        return
                    if outer.client_secret and form.get("client_secret") != outer.client_secret:
                        self._send_json({"error": "invalid_client"}, 401)
                        return
                    verifier = form.get("code_verifier", "")
                    challenge = _b64e(hashlib.sha256(verifier.encode()).digest())
                    if challenge != info["challenge"] or form.get("redirect_uri") != info["redirect_uri"]:
                        self._send_json({"error": "invalid_grant"}, 400)
                        return
                    claims = {
                        "iss": outer.issuer,
                        "aud": outer.client_id,
                        "iat": int(time.time()),
                        "exp": int(time.time()) + 300,
                        "nonce": info["nonce"],
                        **info["user"],
                    }
                    self._send_json(
                        {
                            "access_token": secrets.token_urlsafe(24),
                            "token_type": "Bearer",
                            "expires_in": 300,
                            "id_token": outer.sign_id_token(claims),
                        }
                    )
                    return
                self.send_error(404)

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    @property
    def issuer(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def sign_id_token(self, claims: dict[str, Any], header_extra: dict[str, Any] | None = None) -> str:
        header = {"alg": "RS256", "typ": "JWT", "kid": self.kid, **(header_extra or {})}
        signing_input = f"{_b64e(json.dumps(header).encode())}.{_b64e(json.dumps(claims).encode())}".encode()
        sig = self.key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return signing_input.decode() + "." + _b64e(sig)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def main() -> None:
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=9310)
    p.add_argument("--client-id", default="acf-client")
    p.add_argument("--client-secret", default="acf-secret")
    args = p.parse_args()
    fake = FakeOidc(port=args.port, client_id=args.client_id, client_secret=args.client_secret)
    print(f"fake_oidc listening on {fake.issuer}", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
