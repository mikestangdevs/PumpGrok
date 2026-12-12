"""Config-driven caller weights. A weight never bypasses a gate or changes size.

The session ranks mints that already passed every gate. Kit0's positive
weight and TrashBoat's negative weight only break that tie. Ticket size
stays the configured fixed ticket. There is no Telegram client here: a
future adapter calls :func:`note_external_call`.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

__all__ = [
    "CallerWeight",
    "ConfigSignal",
    "ExternalCall",
    "NullSignal",
    "SignalSource",
    "current_signal_source",
    "install_signal_source",
    "note_external_call",
]


@dataclass(frozen=True)
class CallerWeight:
    """One configured caller. Weight is a tiebreaker, not a size."""

    name: str
    weight: Decimal


@dataclass(frozen=True)
class ExternalCall:
    """One call the bot received. ``weight`` is the config value at receipt."""

    caller: str
    mint: str
    weight: Decimal


class SignalSource:
    """Weight for a mint that has already passed every gate, plus queued calls."""

    def weight(self, mint: str) -> Decimal:
        """Sum of configured caller weights for this mint. Missing callers add zero."""
        del mint
        return Decimal(0)

    def take_calls(self) -> tuple[ExternalCall, ...]:
        """Hand the session the calls received since the last drain."""
        return ()

    def caller_count(self, mint: str) -> int:
        """How many distinct configured callers have named this mint."""
        del mint
        return 0

    def caller_names(self, mint: str) -> tuple[str, ...]:
        """Caller labels for this mint. Empty when nothing has been noted."""
        del mint
        return ()


class NullSignal(SignalSource):
    """No callers and no queued calls."""


class ConfigSignal(SignalSource):
    """Weights from the threshold file. Each caller contributes at most once per mint."""

    def __init__(self, callers: tuple[CallerWeight, ...]) -> None:
        self._weights = {caller.name: caller.weight for caller in callers}
        self._by_mint: dict[str, dict[str, Decimal]] = {}
        self._pending: list[ExternalCall] = []

    def submit(self, caller: str, mint: str) -> None:
        """Record one call. Unknown callers are logged at weight zero."""
        name = _label(caller, 64)
        token = _label(mint, 64)
        if not name or not token:
            return
        weight = self._weights.get(name, Decimal(0))
        self._by_mint.setdefault(token, {})[name] = weight
        self._pending.append(ExternalCall(name, token, weight))

    def weight(self, mint: str) -> Decimal:
        per_caller = self._by_mint.get(mint, {})
        return sum(per_caller.values(), start=Decimal(0))

    def caller_count(self, mint: str) -> int:
        return len(self._by_mint.get(mint, {}))

    def caller_names(self, mint: str) -> tuple[str, ...]:
        return tuple(sorted(self._by_mint.get(mint, {})))

    def take_calls(self) -> tuple[ExternalCall, ...]:
        pending = tuple(self._pending)
        self._pending.clear()
        return pending


_installed: dict[str, SignalSource] = {"source": NullSignal()}


def install_signal_source(source: SignalSource) -> None:
    """Replace the process-wide source. The next session reads it."""
    _installed["source"] = source


def current_signal_source() -> SignalSource:
    """The source the CLI session consults after gates pass."""
    return _installed["source"]


def note_external_call(caller: str, mint: str) -> None:
    """Queue one call on the installed config source. Other sources ignore it."""
    source = current_signal_source()
    if isinstance(source, ConfigSignal):
        source.submit(caller, mint)


def _label(value: str, limit: int) -> str:
    cleaned = "".join(char if 32 <= ord(char) < 127 else "" for char in value)
    return " ".join(cleaned.split())[:limit]
