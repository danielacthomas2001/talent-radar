"""What every digest channel has in common."""

from typing import Protocol

from talent_radar.pipeline.digest import Digest


class NotifyError(Exception):
    """The digest wasn't delivered. The message never contains a secret."""


class Notifier(Protocol):
    """One way to reach me. The destination comes from settings, never from a digest."""

    name: str

    def send(self, digest: Digest) -> None:
        """Deliver `digest`, or raise `NotifyError`."""
        ...
