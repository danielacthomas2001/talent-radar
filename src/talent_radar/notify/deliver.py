"""Build the digest, send it to the channels in `DIGEST_CHANNEL`, and record it."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from talent_radar.config import Settings
from talent_radar.notify.base import Notifier, NotifyError
from talent_radar.notify.email import EmailNotifier
from talent_radar.notify.webhook import DiscordNotifier
from talent_radar.pipeline.digest import Digest, build_digest, record_digest

logger = logging.getLogger(__name__)


@dataclass
class Delivery:
    digest: Digest
    sent: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)  # channel -> what went wrong


def notifiers_for(settings: Settings) -> list[Notifier]:
    """The chosen channels. Raises `ConfigError` if any of them isn't fully set up."""
    notifiers: list[Notifier] = []
    if settings.digest_channel in {"email", "both"}:
        notifiers.append(EmailNotifier(settings))
    if settings.digest_channel in {"webhook", "both"}:
        notifiers.append(DiscordNotifier(settings))
    return notifiers


def send_digest(
    session: Session, notifiers: list[Notifier], *, top_n: int, problems: Sequence[str] = ()
) -> Delivery:
    """Send today's digest everywhere. One channel is enough for its jobs to count as shown."""
    delivery = Delivery(build_digest(session, top_n=top_n, problems=problems))
    for notifier in notifiers:
        try:
            notifier.send(delivery.digest)
        except NotifyError as error:
            delivery.failed[notifier.name] = str(error)
        except Exception as error:
            # A bug in one channel mustn't undo another's delivery. Its text could hold a secret.
            delivery.failed[notifier.name] = f"unexpected {type(error).__name__}"
        else:
            delivery.sent.append(notifier.name)
    if delivery.sent:
        record_digest(session, delivery.digest)
    logger.info(
        "digest",
        extra={"stage": "digest", "sent": delivery.sent, "failed": list(delivery.failed)},
    )
    return delivery
