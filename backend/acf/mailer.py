"""Optional outgoing email (ACF_SMTP_*), for invite links. Sending is best-effort: callers keep working on a failure."""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage

from acf import config

log = logging.getLogger("acf.mailer")
TIMEOUT = 20  # seconds for each step of talking to the mail server


def configured() -> bool:
    return bool(config.settings.smtp_host)


def tls_context() -> ssl.SSLContext:
    """Verifies the server's certificate and name (smtplib's own default verifies neither)."""
    return ssl.create_default_context()


def _send(to: str, subject: str, body: str) -> None:
    s = config.settings
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.smtp_from, to, subject
    msg.set_content(body)
    if s.smtp_tls == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=TIMEOUT, context=tls_context())
    else:
        server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=TIMEOUT)
    with server:
        if s.smtp_tls == "starttls":
            server.starttls(context=tls_context())
        if s.smtp_user:
            server.login(s.smtp_user, s.smtp_password)
        server.send_message(msg)


async def send(to: str, subject: str, body: str) -> str | None:
    """Send a plain-text email in a worker thread. Returns None when the server took it, else why not."""
    try:
        await asyncio.to_thread(_send, to, subject, body)
        return None
    except (OSError, smtplib.SMTPException, ValueError) as e:
        log.warning("could not send an email to %s: %s", to, e)
        if isinstance(e, smtplib.SMTPAuthenticationError):
            return "The mail server refused the sign-in. Check ACF_SMTP_USER and ACF_SMTP_PASSWORD."
        if isinstance(e, smtplib.SMTPRecipientsRefused):
            return "The mail server refused this address."
        if isinstance(e, ssl.SSLError | smtplib.SMTPNotSupportedError):
            return "Couldn't set up a secure connection to the mail server. Check ACF_SMTP_TLS and ACF_SMTP_PORT."
        if isinstance(e, OSError) and not isinstance(e, smtplib.SMTPException):  # refused, unreachable, timed out
            return "Couldn't reach the mail server."
        return "The mail server didn't accept the email."
