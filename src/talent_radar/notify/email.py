"""Send the digest by email, only ever to `DIGEST_TO`."""

from __future__ import annotations

import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

from talent_radar.config import ConfigError, Settings
from talent_radar.notify.base import NotifyError
from talent_radar.pipeline.digest import Digest, render_html, render_markdown

logger = logging.getLogger(__name__)

SMTP_SSL_PORT = 465  # encrypted from the first byte; every other port uses STARTTLS
TIMEOUT_SECONDS = 30
# One plain address: no lists, display names or line breaks.
_ONE_ADDRESS = re.compile(r"[^\s@,;:<>\"]+@[^\s@,;:<>\"]+")


class EmailNotifier:
    name = "email"

    def __init__(self, settings: Settings) -> None:
        required = {
            "DIGEST_TO": settings.digest_to,
            "SMTP_HOST": settings.smtp_host,
            "SMTP_USERNAME": settings.smtp_username,
            "SMTP_PASSWORD": settings.smtp_password,
            "SMTP_FROM": settings.smtp_from,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ConfigError(f"Email digest needs {', '.join(missing)}. Set them in .env.")
        for name in ("DIGEST_TO", "SMTP_FROM"):
            if not _ONE_ADDRESS.fullmatch(str(required[name])):
                raise ConfigError(f"{name} must be exactly one plain email address.")
        self._settings = settings

    def send(self, digest: Digest) -> None:
        settings = self._settings
        message = _build_message(digest, sender=settings.smtp_from, recipient=settings.digest_to)
        accepted = False
        try:
            with self._connect() as smtp:
                smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
                smtp.send_message(
                    message, from_addr=settings.smtp_from, to_addrs=[settings.digest_to]
                )
                accepted = True
        except smtplib.SMTPAuthenticationError as error:
            raise NotifyError(
                "the mail server refused the login. Check SMTP_USERNAME and SMTP_PASSWORD "
                "(Gmail needs an app password)."
            ) from error
        except (smtplib.SMTPException, OSError) as error:
            if accepted:
                # Only the goodbye failed. Reporting an error would send the digest again.
                logger.warning("mail server closed badly after accepting the digest")
                return
            raise NotifyError(f"{type(error).__name__}: {error}") from error

    def _connect(self) -> smtplib.SMTP:
        """An encrypted connection to a server whose certificate has been checked."""
        host, port = self._settings.smtp_host, self._settings.smtp_port
        context = ssl.create_default_context()  # smtplib skips certificate checks without this
        if port == SMTP_SSL_PORT:
            return smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=context)
        smtp = smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS)
        try:
            smtp.starttls(context=context)  # raises if the server can't encrypt
        except BaseException:
            smtp.close()
            raise
        return smtp


def _build_message(digest: Digest, *, sender: str, recipient: str) -> EmailMessage:
    day = digest.built_at.astimezone()
    count = len(digest.jobs)
    message = EmailMessage()
    # Headers hold only settings, counts and dates, never text from a posting.
    message["Subject"] = (
        f"Talent Radar: {count or 'no'} new match{'' if count == 1 else 'es'} ({day:%b} {day.day})"
    )
    message["From"] = sender
    message["To"] = recipient
    message["Date"] = format_datetime(day)
    message["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2])
    message.set_content(render_markdown(digest))
    message.add_alternative(render_html(digest), subtype="html")
    return message
