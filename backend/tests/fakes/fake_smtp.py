"""A tiny SMTP server for tests: it keeps what it is sent instead of delivering it.

Optional STARTTLS (with a self-signed certificate from `certificate`), AUTH PLAIN with one user, and a mode that
refuses every recipient. One thread per connection.
"""

from __future__ import annotations

import base64
import datetime
import ipaddress
import socketserver
import ssl
import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Mail:
    sender: str
    recipients: list[str]
    data: str  # the message as sent (headers and body)
    tls: bool  # sent after STARTTLS
    user: str | None  # who signed in, if anyone


class _Handler(socketserver.StreamRequestHandler):
    server: _Server

    def reply(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")
        self.wfile.flush()

    def handle(self) -> None:
        fake = self.server.fake
        tls, user, sender, recipients = False, None, "", []
        self.reply("220 fake-smtp ready")
        while line := self.rfile.readline():
            cmd, _, arg = line.decode().rstrip("\r\n").partition(" ")
            cmd = cmd.upper()
            if cmd in ("EHLO", "HELO"):
                lines = ["fake-smtp"]
                if fake.tls and not tls:
                    lines.append("STARTTLS")
                if fake.user:
                    lines.append("AUTH PLAIN")
                for i, text in enumerate(lines):
                    self.reply(f"250{'-' if i < len(lines) - 1 else ' '}{text}")
            elif cmd == "STARTTLS" and fake.tls and not tls:
                self.reply("220 go ahead")
                self.request = fake.tls.wrap_socket(self.request, server_side=True)
                self.rfile, self.wfile = self.request.makefile("rb"), self.request.makefile("wb")
                tls = True
            elif cmd == "AUTH" and fake.user:
                _, _, given = arg.partition(" ")
                _, name, password = base64.b64decode(given).decode().split("\0")
                if (name, password) == (fake.user, fake.password):
                    user = name
                    self.reply("235 signed in")
                else:
                    self.reply("535 wrong user or password")
            elif cmd == "MAIL":
                if fake.user and user is None:
                    self.reply("530 sign in first")
                    continue
                sender, recipients = arg.split(":", 1)[1].strip("<> "), []
                self.reply("250 ok")
            elif cmd == "RCPT":
                if fake.refuse:
                    self.reply("550 no such user")
                    continue
                recipients.append(arg.split(":", 1)[1].strip("<> "))
                self.reply("250 ok")
            elif cmd == "DATA":
                self.reply("354 end with a dot")
                body: list[str] = []
                while (part := self.rfile.readline().decode()) not in (".\r\n", ""):
                    body.append(part[1:] if part.startswith("..") else part)
                fake.mails.append(Mail(sender, recipients, "".join(body), tls, user))
                self.reply("250 queued")
            elif cmd == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok" if cmd in ("RSET", "NOOP") else "502 not here")


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    fake: FakeSMTP


class FakeSMTP:
    def __init__(
        self, tls: ssl.SSLContext | None = None, user: str = "", password: str = "", refuse: bool = False
    ) -> None:
        self.tls, self.user, self.password, self.refuse = tls, user, password, refuse
        self.mails: list[Mail] = []
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.fake = self
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def certificate(folder: Path) -> tuple[Path, ssl.SSLContext]:
    """A self-signed certificate for 127.0.0.1 and localhost: its file (for a client to trust) and a server context."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = folder / "smtp-cert.pem", folder / "smtp-key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_file, key_file)
    return cert_file, ctx


def main() -> None:
    """Run FakeSMTP alongside a tiny HTTP control endpoint (GET /_mails, POST /_reset) for e2e tests."""
    import argparse
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    p = argparse.ArgumentParser()
    p.add_argument("--smtp-port", type=int, default=0)
    p.add_argument("--http-port", type=int, default=9300)
    args = p.parse_args()

    fake = FakeSMTP()
    if args.smtp_port and args.smtp_port != fake.port:
        fake.close()
        fake._server = _Server(("127.0.0.1", args.smtp_port), _Handler)
        fake._server.fake = fake
        threading.Thread(target=fake._server.serve_forever, daemon=True).start()

    class Http(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            pass

        def do_GET(self) -> None:
            if self.path != "/_mails":
                self.send_error(404)
                return
            payload = json.dumps(
                {
                    "smtp_port": fake.port,
                    "mails": [{"sender": m.sender, "recipients": m.recipients, "data": m.data} for m in fake.mails],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:
            if self.path == "/_reset":
                fake.mails.clear()
                self.send_response(200)
                self.end_headers()
                return
            self.send_error(404)

    ThreadingHTTPServer(("127.0.0.1", args.http_port), Http).serve_forever()


if __name__ == "__main__":
    main()
