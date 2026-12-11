"""Sending email: a durable outbox, delivered over SMTP.

``queue`` writes a message to the outbox in the caller's transaction (so nothing is sent
for a change that is rolled back). After the request that queued it, a short background
thread delivers whatever is due; the factory worker also sweeps the outbox every few
seconds, which is what retries a message after the SMTP server failed. Each attempt
locks its row (``FOR UPDATE SKIP LOCKED``), so several processes never send a message
twice.

With no SMTP server configured (``YMER_EMAIL_BACKEND=auto`` and no ``YMER_SMTP_HOST``)
email is off: ``queue`` stores nothing and everything else works as before.
"""

import logging
import smtplib
import ssl
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage as MimeMessage
from email.utils import formatdate, make_msgid, parseaddr

from flask import Flask, current_app, has_app_context
from sqlalchemy import select
from sqlalchemy.orm import Session

from ymer.config import Settings, get_settings
from ymer.models import EmailMessage, EmailStatus

log = logging.getLogger(__name__)

QUEUED_FLAG = "ymer_mail_queued"
# Pauses before each retry: 1, 4, 16 and 64 minutes, then every 4 hours.
FIRST_RETRY = timedelta(minutes=1)
LONGEST_RETRY = timedelta(hours=4)

# The memory backend's sent messages (tests read and clear it).
sent: list["Outgoing"] = []


class MailError(Exception):
    """Sending failed; the message is tried again later."""


@dataclass(frozen=True)
class Outgoing:
    to: str
    subject: str
    body: str
    reply_to: str | None
    kind: str


def current_settings() -> Settings:
    return current_app.extensions["ymer_settings"] if has_app_context() else get_settings()


def backend_of(settings: Settings) -> str:
    """The backend in use: smtp, log, memory or off."""
    if settings.email_backend == "auto":
        return "smtp" if settings.smtp_host and settings.smtp_from else "off"
    return settings.email_backend


def enabled(settings: Settings) -> bool:
    return backend_of(settings) != "off"


def public_url(settings: Settings) -> str:
    """Where people open Ymer, without a trailing slash ("" when unknown)."""
    base = settings.public_url or (settings.cors_origins[0] if settings.cors_origins else "")
    return base.rstrip("/")


def absolute(settings: Settings, path: str) -> str:
    return public_url(settings) + path


def one_line(text: str, limit: int = 300) -> str:
    """A header value: one line, no control characters, at most ``limit`` characters."""
    flat = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def queue(
    session: Session,
    *,
    to: str,
    subject: str,
    body: str,
    kind: str,
    workspace_id=None,
    reply_to: str | None = None,
    settings: Settings | None = None,
) -> EmailMessage | None:
    """Put a message in the outbox (in the caller's transaction). ``None`` when email is
    off or the address is unusable."""
    settings = settings or current_settings()
    to = to.strip()
    if not enabled(settings) or not _plausible(to):
        return None
    message = EmailMessage(
        workspace_id=workspace_id,
        kind=kind,
        to_address=to,
        reply_to=reply_to.strip() if reply_to and _plausible(reply_to.strip()) else None,
        subject=one_line(subject),
        body=body,
        status=EmailStatus.PENDING.value,
        attempts=0,
        next_attempt_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
    )
    session.add(message)
    session.info[QUEUED_FLAG] = True
    return message


def _plausible(address: str) -> bool:
    name, addr = parseaddr(address)
    return (
        bool(addr)
        and addr == address
        and "@" in addr
        and all(c.isprintable() and not c.isspace() for c in addr)
    )


# --- delivery --------------------------------------------------------------------------


def _retry_after(attempts: int) -> timedelta:
    return min(FIRST_RETRY * (4 ** max(attempts - 1, 0)), LONGEST_RETRY)


def deliver_due(session: Session, settings: Settings, *, limit: int = 100) -> int:
    """Send the messages that are due, one transaction each. Returns how many were sent."""
    backend = backend_of(settings)
    if backend == "off":
        return 0
    done = 0
    for _ in range(limit):
        now = datetime.now(UTC)
        message = session.scalars(
            select(EmailMessage)
            .where(
                EmailMessage.status == EmailStatus.PENDING.value,
                EmailMessage.next_attempt_at <= now,
            )
            .order_by(EmailMessage.next_attempt_at, EmailMessage.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        ).first()
        if message is None:
            break
        message.attempts += 1
        try:
            send(settings, _outgoing(message), backend=backend)
        except Exception as exc:  # noqa: BLE001 - any failure is retried, never raised
            message.last_error = f"{exc.__class__.__name__}: {exc}"[:2000]
            if message.attempts >= settings.email_max_attempts:
                message.status, message.body = EmailStatus.FAILED.value, ""
                log.warning(
                    "Gave up on email %s (%s) after %d attempts: %s",
                    message.id,
                    message.kind,
                    message.attempts,
                    message.last_error,
                )
            else:
                message.next_attempt_at = now + _retry_after(message.attempts)
                log.info("Email %s failed, retrying: %s", message.id, message.last_error)
        else:
            message.status, message.sent_at = EmailStatus.SENT.value, datetime.now(UTC)
            message.body, message.last_error = "", None
            done += 1
        session.commit()
    return done


def _outgoing(message: EmailMessage) -> Outgoing:
    return Outgoing(
        to=message.to_address,
        subject=message.subject,
        body=message.body,
        reply_to=message.reply_to,
        kind=message.kind,
    )


def send(settings: Settings, message: Outgoing, *, backend: str | None = None) -> None:
    """Send one message now, with the configured backend."""
    backend = backend or backend_of(settings)
    if backend == "memory":
        sent.append(message)
    elif backend == "log":
        log.info("Email to %s: %s\n\n%s", message.to, message.subject, message.body)
    elif backend == "smtp":
        _send_smtp(settings, message)
    else:
        raise MailError("Email is off.")


def mime(settings: Settings, message: Outgoing) -> MimeMessage:
    sender = settings.smtp_from or ""
    domain = parseaddr(sender)[1].rpartition("@")[2] or None
    mail = MimeMessage()
    mail["From"] = sender
    mail["To"] = message.to
    if message.reply_to:
        mail["Reply-To"] = message.reply_to
    mail["Subject"] = message.subject
    mail["Date"] = formatdate(localtime=False)
    mail["Message-ID"] = make_msgid(domain=domain)
    # Notices, not conversation: ask autoresponders to stay quiet.
    mail["Auto-Submitted"] = "auto-generated"
    mail.set_content(message.body)
    return mail


def _server(settings: Settings) -> tuple[str, int]:
    host = (settings.smtp_host or "").strip()
    if not host:
        raise MailError("Set YMER_SMTP_HOST to send email.")
    name, sep, port = host.rpartition(":")
    if not sep:
        name, port = host, ""
    try:
        return name, int(port) if port else 587
    except ValueError as exc:
        raise MailError(f"YMER_SMTP_HOST has a bad port: {host}") from exc


def _send_smtp(settings: Settings, message: Outgoing) -> None:
    if not settings.smtp_from:
        raise MailError("Set YMER_SMTP_FROM to send email.")
    host, port = _server(settings)
    security = settings.smtp_security
    if security == "auto":
        security = "ssl" if port == 465 else "starttls-if-offered"
    context = ssl.create_default_context()
    timeout = settings.smtp_timeout
    smtp: smtplib.SMTP
    if security == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
    else:
        smtp = smtplib.SMTP(host, port, timeout=timeout)
    with smtp:
        smtp.ehlo()
        if security in ("starttls", "starttls-if-offered"):
            if smtp.has_extn("starttls"):
                smtp.starttls(context=context)
                smtp.ehlo()
            elif security == "starttls" or settings.smtp_password:
                # Never hand a password over a connection anyone on the way can read.
                raise MailError(
                    f"{host}:{port} does not offer STARTTLS. Use port 465, or set "
                    "YMER_SMTP_SECURITY=none for a relay on this machine."
                )
        if settings.smtp_user:
            smtp.login(settings.smtp_user, settings.smtp_password or "")
        smtp.send_message(mime(settings, message))


# --- after a request -------------------------------------------------------------------

_lock = threading.Lock()
_again = threading.Event()


def init_mail(app: Flask) -> None:
    """Deliver what a request queued once it has answered (or before, with
    ``YMER_EMAIL_SEND_INLINE``)."""

    @app.after_request
    def _deliver_queued(response):
        from ymer.db import db_session

        if not db_session.registry.has() or not db_session.info.pop(QUEUED_FLAG, False):
            return response
        settings = app.extensions["ymer_settings"]
        if settings.email_send_inline:
            try:
                deliver_due(db_session, settings)
            except Exception:  # noqa: BLE001 - mail never breaks the answer
                log.exception("Sending queued email failed")
                db_session.rollback()
        else:
            start_delivery(app)
        return response


def start_delivery(app: Flask) -> None:
    """Deliver due mail in a background thread; at most one runs per process."""
    _again.set()
    if not _lock.acquire(blocking=False):
        return
    threading.Thread(target=_deliver_loop, args=(app,), name="ymer-mail", daemon=True).start()


def _deliver_loop(app: Flask) -> None:
    from ymer.db import db_session

    while True:
        try:
            while _again.is_set():
                _again.clear()
                with app.app_context():
                    try:
                        deliver_due(db_session, app.extensions["ymer_settings"])
                    except Exception:  # noqa: BLE001 - the worker's sweep tries again
                        log.exception("Sending queued email failed")
                    finally:
                        db_session.remove()
        finally:
            _lock.release()
        # Mail queued between the last pass and the release above is not left behind.
        if not _again.is_set() or not _lock.acquire(blocking=False):
            return
