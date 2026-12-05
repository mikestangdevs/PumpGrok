"""Optional external signal. Weight is applied only after every gate passes.

A signal cannot open a mint that failed a gate, and it cannot change the
ticket size. The CLI installs :class:`NullSignal`. A wrapper that embeds
this process may call :func:`install_signal_source` before the session
starts. There is no dynamic import and no network call in this module.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol

__all__ = [
    "NullSignal",
    "SignalSource",
    "current_signal_source",
    "install_signal_source",
]


class SignalSource(Protocol):
    """Non-negative weight for a mint that has already passed every gate."""

    def weight(self, mint: str) -> Decimal:
        """Return a weight. Negative values are treated as zero by the session."""


class NullSignal:
    """Stub. Adds no weight."""

    def weight(self, mint: str) -> Decimal:
        del mint
        return Decimal(0)


_installed: dict[str, SignalSource] = {"source": NullSignal()}


def install_signal_source(source: SignalSource) -> None:
    """Replace the process-wide stub. The next session reads it."""
    _installed["source"] = source


def current_signal_source() -> SignalSource:
    """The source the CLI session will consult after gates pass."""
    return _installed["source"]
