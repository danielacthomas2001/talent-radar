"""Post the digest to my own Discord channel through `WEBHOOK_URL`.

Anyone with the webhook URL can post to the channel, so it is treated like a password: it
must not reach logs or error messages.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager

import httpx

from talent_radar.config import ConfigError, Settings
from talent_radar.notify.base import NotifyError
from talent_radar.pipeline.digest import Digest, render_markdown

MESSAGE_LIMIT = 1900  # Discord allows 2,000 characters
TIMEOUT_SECONDS = 30
_SUPPRESS_EMBEDS = 4  # message flag: no preview card for every job link
_DISCORD_URL = re.compile(
    r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+"
)


class DiscordNotifier:
    name = "webhook"

    def __init__(self, settings: Settings, *, transport: httpx.BaseTransport | None = None) -> None:
        if settings.webhook_url is None:
            raise ConfigError("Webhook digest needs WEBHOOK_URL. Set it in .env.")
        url = settings.webhook_url.get_secret_value()
        if not _DISCORD_URL.fullmatch(url):
            raise ConfigError(
                "WEBHOOK_URL must be a Discord webhook, like "
                "https://discord.com/api/webhooks/<id>/<token>. Other services aren't supported."
            )
        self._url = url
        self._transport = transport

    def send(self, digest: Digest) -> None:
        messages = split_message(render_markdown(digest))
        # No retries: after a timeout, the message may already have been posted.
        with (
            _quiet_http_logs(),
            httpx.Client(timeout=TIMEOUT_SECONDS, transport=self._transport) as client,
        ):
            for done, content in enumerate(messages):
                problem = self._post(client, content)
                if problem:
                    raise NotifyError(f"{problem} ({done} of {len(messages)} messages were sent)")

    def _post(self, client: httpx.Client, content: str) -> str | None:
        """Post one message. Returns what went wrong, if anything."""
        try:
            response = client.post(
                self._url,
                params={"wait": "true"},  # otherwise Discord doesn't report unsaved messages
                json={
                    "content": content,
                    "allowed_mentions": {"parse": []},  # "@everyone" in a posting pings nobody
                    "flags": _SUPPRESS_EMBEDS,
                },
            )
        except httpx.HTTPError as error:
            return f"could not reach Discord: {type(error).__name__}"
        if response.is_success:
            return None
        hint = ". Check WEBHOOK_URL" if response.status_code in {401, 403, 404} else ""
        return f"Discord answered HTTP {response.status_code}{hint}"


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Split Markdown into messages of at most `limit` characters, keeping each job whole."""
    blocks: list[str] = []
    for line in text.strip().split("\n"):
        # Indented lines belong to the list item above them.
        if blocks and line.startswith(" ") and len(blocks[-1]) + 1 + len(line) <= limit:
            blocks[-1] += f"\n{line}"
        else:
            blocks.extend(line[i : i + limit] for i in range(0, len(line) or 1, limit))

    messages: list[str] = []
    current = ""
    for block in blocks:
        joined = f"{current}\n{block}" if current else block
        if len(joined) > limit:
            messages.append(current.strip())
            joined = block
        current = joined
    messages.append(current.strip())
    return [message for message in messages if message]


@contextmanager
def _quiet_http_logs() -> Iterator[None]:
    """Hide httpx's request logs, which contain the full URL, secret token included."""
    loggers = [logging.getLogger(name) for name in ("httpx", "httpcore")]
    levels = [item.level for item in loggers]
    for item in loggers:
        item.setLevel(logging.WARNING)
    try:
        yield
    finally:
        for item, level in zip(loggers, levels, strict=True):
            item.setLevel(level)
