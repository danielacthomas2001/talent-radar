"""S6.2: sending the digest. SMTP and Discord are always faked."""

from __future__ import annotations

import io
import json
import smtplib
import ssl
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from email.message import EmailMessage

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from talent_radar.cli import app
from talent_radar.config import ConfigError, Settings
from talent_radar.db.models import Run, RunKind
from talent_radar.logging import configure_logging
from talent_radar.notify.base import NotifyError
from talent_radar.notify.deliver import notifiers_for, send_digest
from talent_radar.notify.email import EmailNotifier
from talent_radar.notify.webhook import DiscordNotifier, split_message
from talent_radar.pipeline.digest import Digest, DigestJob, render_html, render_markdown

ME = "me@example.com"
SENDER = "radar@example.com"
TOKEN = "s3cret-token"
WEBHOOK = f"https://discord.com/api/webhooks/123/{TOKEN}"

JOB = DigestJob(
    job_id=1,
    company="Evil\r\nBcc: other@example.com",
    title="Engineer @everyone, mail other@example.com",
    url="https://example.com/1",
    score=80,
    decision="apply",
    reason="Strong match.",
    caveats=[],
    locations=["New York"],
)
DIGEST = Digest(
    built_at=datetime(2026, 12, 28, 15, tzinfo=UTC),
    jobs=[JOB],
    more_jobs=0,
    drafts=[],
    filtered={},
    budget_reached=False,
    waiting_to_score=0,
)


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql+psycopg://u:p@localhost:5432/db",
        "digest_to": ME,
        "smtp_host": "smtp.example.com",
        "smtp_port": 587,
        "smtp_username": SENDER,
        "smtp_password": "app-password",
        "smtp_from": SENDER,
        "webhook_url": WEBHOOK,
        "digest_channel": "email",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


class FakeSMTP:
    """Records what would have gone to a mail server."""

    log: list[tuple[str, object]] = []
    sent: list[tuple[EmailMessage, str, list[str]]] = []
    fail_at: dict[str, Exception] = {}

    def __init__(self, host: str, port: int, *, timeout: float, context: object = None) -> None:
        self._step("connect", (type(self).__name__, host, port, context))

    def _step(self, name: str, detail: object = None) -> None:
        self.log.append((name, detail))
        if name in self.fail_at:
            raise self.fail_at[name]

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *args: object) -> None:
        self._step("quit")

    def close(self) -> None:
        self._step("close")

    def starttls(self, *, context: object = None) -> None:
        self._step("starttls", context)

    def login(self, username: str, password: str) -> None:
        self._step("login", (username, password))

    def send_message(self, message: EmailMessage, *, from_addr: str, to_addrs: list[str]) -> None:
        self._step("send")
        self.sent.append((message, from_addr, to_addrs))


class FakeSMTPSSL(FakeSMTP):
    pass


@pytest.fixture(autouse=True)
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSMTP]:
    monkeypatch.setattr(FakeSMTP, "log", [])
    monkeypatch.setattr(FakeSMTP, "sent", [])
    monkeypatch.setattr(FakeSMTP, "fail_at", {})
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    return FakeSMTP


def discord(
    handler: Callable[[httpx.Request], httpx.Response], **overrides: object
) -> DiscordNotifier:
    return DiscordNotifier(make_settings(**overrides), transport=httpx.MockTransport(handler))


# --- Email ---


def test_email_goes_only_to_digest_to(smtp: type[FakeSMTP]) -> None:
    EmailNotifier(make_settings()).send(DIGEST)

    [(message, from_addr, to_addrs)] = smtp.sent
    assert to_addrs == [ME]
    assert from_addr == SENDER
    assert message.get_all("To") == [ME]
    assert set(message.keys()) == {
        *("Subject", "From", "To", "Date", "Message-ID", "MIME-Version", "Content-Type")
    }
    assert "other@example.com" not in "".join(str(value) for value in message.values())


def test_email_has_text_and_html_versions(smtp: type[FakeSMTP]) -> None:
    digest = replace(DIGEST, jobs=[replace(JOB, company="Acme")])

    EmailNotifier(make_settings()).send(digest)

    message = smtp.sent[0][0]
    assert message["Subject"] == "Talent Radar: 1 new match (Dec 28)"
    assert message.get_body(("plain",)).get_content() == render_markdown(digest)
    assert message.get_body(("html",)).get_content() == render_html(digest)


def test_email_subject_for_a_quiet_day(smtp: type[FakeSMTP]) -> None:
    EmailNotifier(make_settings()).send(replace(DIGEST, jobs=[]))

    assert smtp.sent[0][0]["Subject"] == "Talent Radar: no new matches (Dec 28)"


@pytest.mark.parametrize(("port", "kind"), [(587, "FakeSMTP"), (465, "FakeSMTPSSL")])
def test_email_connection_is_encrypted_and_verified_before_login(
    smtp: type[FakeSMTP], port: int, kind: str
) -> None:
    EmailNotifier(make_settings(smtp_port=port)).send(DIGEST)

    steps = [name for name, _ in smtp.log]
    connect = smtp.log[0][1]
    context = connect[3] if port == 465 else dict(smtp.log)["starttls"]
    assert connect[0] == kind
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert ("starttls" in steps) == (port == 587)
    assert steps.index("login") > steps.index("starttls" if port == 587 else "connect")


def test_email_is_not_sent_without_encryption(smtp: type[FakeSMTP]) -> None:
    smtp.fail_at["starttls"] = smtplib.SMTPNotSupportedError("STARTTLS not supported")

    with pytest.raises(NotifyError, match="STARTTLS"):
        EmailNotifier(make_settings()).send(DIGEST)

    assert [name for name, _ in smtp.log] == ["connect", "starttls", "close"]


def test_email_login_failure_is_explained_without_the_password(smtp: type[FakeSMTP]) -> None:
    smtp.fail_at["login"] = smtplib.SMTPAuthenticationError(535, b"bad credentials")

    with pytest.raises(NotifyError, match="app password") as caught:
        EmailNotifier(make_settings()).send(DIGEST)

    assert "app-password" not in str(caught.value)


def test_error_after_the_email_was_accepted_still_counts_as_sent(smtp: type[FakeSMTP]) -> None:
    smtp.fail_at["quit"] = smtplib.SMTPResponseException(421, b"closing")

    EmailNotifier(make_settings()).send(DIGEST)

    assert len(smtp.sent) == 1


@pytest.mark.parametrize(
    "address", ["a@example.com, b@example.com", "a@example.com;b@example.com", "Me <a@b.co>", "me"]
)
def test_digest_to_must_be_one_address(address: str) -> None:
    with pytest.raises(ConfigError, match="DIGEST_TO"):
        EmailNotifier(make_settings(digest_to=address))


def test_missing_email_settings_are_all_named() -> None:
    with pytest.raises(ConfigError, match="DIGEST_TO, SMTP_PASSWORD"):
        EmailNotifier(make_settings(digest_to=None, smtp_password=None))


# --- Discord ---


def test_discord_post_pings_nobody_and_goes_only_to_the_webhook() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    discord(handler).send(DIGEST)

    [request] = requests
    body = json.loads(request.content)
    assert str(request.url) == f"{WEBHOOK}?wait=true"
    assert body["allowed_mentions"] == {"parse": []}
    assert body["content"] == render_markdown(DIGEST).strip()


@pytest.mark.parametrize("status", [404, 429, 500])
def test_discord_errors_are_reported_once_without_the_url(status: int) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status)

    with pytest.raises(NotifyError, match=f"HTTP {status}.*0 of 1") as caught:
        discord(handler).send(DIGEST)

    assert calls == 1
    assert TOKEN not in str(caught.value)


def test_webhook_url_never_reaches_the_logs() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    stream = io.StringIO()
    configure_logging(verbose=True, stream=stream)
    try:
        discord(lambda request: httpx.Response(200)).send(DIGEST)
        with pytest.raises(NotifyError) as caught:
            discord(refuse).send(DIGEST)
    finally:
        configure_logging()

    assert TOKEN not in stream.getvalue()
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.slack.com/services/T/B/x",
        "http://discord.com/api/webhooks/123/abc",
        "https://discord.com.evil.example/api/webhooks/123/abc",
    ],
)
def test_only_discord_webhooks_are_accepted(url: str) -> None:
    with pytest.raises(ConfigError, match="Discord") as caught:
        DiscordNotifier(make_settings(webhook_url=url))

    assert url not in str(caught.value)


def test_long_digest_is_split_between_jobs() -> None:
    jobs = [replace(JOB, job_id=n, reason=f"Reason {n} " + "x" * 300) for n in range(1, 13)]
    text = render_markdown(replace(DIGEST, jobs=jobs))

    messages = split_message(text)

    assert len(messages) > 1
    assert all(len(message) <= 1900 for message in messages)
    for number in range(1, 13):
        [message] = [item for item in messages if f"job #{number}\n" in item]
        assert f"Reason {number} " in message
    assert [line for item in messages for line in item.split("\n") if line] == [
        line for line in text.split("\n") if line
    ]


def test_a_line_longer_than_a_message_is_cut() -> None:
    assert split_message("x" * 25, limit=10) == ["x" * 10, "x" * 10, "x" * 5]


# --- Choosing channels and recording ---


@pytest.mark.parametrize(
    ("channel", "names"),
    [("email", ["email"]), ("webhook", ["webhook"]), ("both", ["email", "webhook"])],
)
def test_digest_channel_picks_the_notifiers(channel: str, names: list[str]) -> None:
    notifiers = notifiers_for(make_settings(digest_channel=channel))

    assert [notifier.name for notifier in notifiers] == names


def test_both_needs_both_set_up() -> None:
    with pytest.raises(ConfigError, match="WEBHOOK_URL"):
        notifiers_for(make_settings(digest_channel="both", webhook_url=None))


class StubNotifier:
    def __init__(self, name: str, error: Exception | None = None) -> None:
        self.name = name
        self.error = error

    def send(self, digest: Digest) -> None:
        if self.error:
            raise self.error


def digest_runs(session: Session) -> int:
    return len(session.scalars(select(Run).where(Run.kind == RunKind.DIGEST)).all())


@pytest.mark.db
def test_one_working_channel_is_enough_to_record(db_session: Session) -> None:
    channels = [StubNotifier("email"), StubNotifier("webhook", RuntimeError(WEBHOOK))]

    delivery = send_digest(db_session, channels, top_n=5)

    assert delivery.sent == ["email"]
    assert delivery.failed == {"webhook": "unexpected RuntimeError"}
    assert digest_runs(db_session) == 1


@pytest.mark.db
def test_nothing_is_recorded_when_every_channel_fails(db_session: Session) -> None:
    channels = [StubNotifier("email", NotifyError("a")), StubNotifier("webhook", NotifyError("b"))]

    delivery = send_digest(db_session, channels, top_n=5)

    assert delivery.sent == []
    assert delivery.failed == {"email": "a", "webhook": "b"}
    assert digest_runs(db_session) == 0


@pytest.fixture
def cli_settings(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    @contextmanager
    def fake_scope() -> Iterator[Session]:
        yield db_session

    def use(**overrides: object) -> None:
        settings = make_settings(**overrides)
        monkeypatch.setattr("talent_radar.cli.get_settings", lambda: settings)

    monkeypatch.setattr("talent_radar.cli.session_scope", fake_scope)
    return use


@pytest.mark.db
def test_cli_preview_prints_and_saves_nothing(
    db_session: Session, cli_settings: Callable[..., None], smtp: type[FakeSMTP]
) -> None:
    cli_settings(digest_to=None, smtp_host=None)

    result = CliRunner().invoke(app, ["digest", "--preview"])

    assert result.exit_code == 0, result.output
    assert "No new matches." in result.output
    assert smtp.log == []
    assert digest_runs(db_session) == 0


@pytest.mark.db
def test_cli_sends_and_records(
    db_session: Session, cli_settings: Callable[..., None], smtp: type[FakeSMTP]
) -> None:
    cli_settings()

    result = CliRunner().invoke(app, ["digest"])

    assert result.exit_code == 0, result.output
    assert "digest sent by email: 0 jobs" in result.output
    assert len(smtp.sent) == 1
    assert digest_runs(db_session) == 1


@pytest.mark.db
def test_cli_reports_failure_and_missing_settings(
    db_session: Session, cli_settings: Callable[..., None], smtp: type[FakeSMTP]
) -> None:
    smtp.fail_at["send"] = smtplib.SMTPServerDisconnected("lost")
    cli_settings()
    failed = CliRunner().invoke(app, ["digest"])
    cli_settings(digest_to=None)
    not_set_up = CliRunner().invoke(app, ["digest"])

    assert failed.exit_code == 1
    assert "email failed" in failed.output
    assert not_set_up.exit_code == 1
    assert "DIGEST_TO" in not_set_up.output
    assert digest_runs(db_session) == 0
