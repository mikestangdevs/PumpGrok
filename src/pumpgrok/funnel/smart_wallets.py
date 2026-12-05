"""Smart-wallet observations. A list in the threshold file, logged like callers.

An empty list adds no weight. ``gate_enabled`` turns "wallets inside, none
selling" into a hard gate. Token launching is not part of this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

__all__ = [
    "SmartHit",
    "SmartWalletBook",
    "current_wallet_book",
    "install_wallet_book",
    "note_smart_wallet",
]


@dataclass(frozen=True)
class SmartHit:
    """One observed wallet on one mint."""

    wallet: str
    mint: str
    selling: bool


class SmartWalletBook:
    """Listed wallets count. Any wallet can be logged for a later rescore."""

    def __init__(
        self,
        addresses: tuple[str, ...],
        *,
        per_wallet: Decimal,
        cap: Decimal,
    ) -> None:
        self._listed = set(addresses)
        self._per = per_wallet
        self._cap = cap
        self._inside: dict[str, set[str]] = {}
        self._selling: dict[str, set[str]] = {}
        self._pending: list[SmartHit] = []

    def submit(self, wallet: str, mint: str, *, selling: bool) -> None:
        name = _label(wallet, 64)
        token = _label(mint, 64)
        if not name or not token:
            return
        self._pending.append(SmartHit(name, token, selling))
        if name not in self._listed:
            return
        if selling:
            self._selling.setdefault(token, set()).add(name)
            self._inside.get(token, set()).discard(name)
            return
        self._inside.setdefault(token, set()).add(name)

    def inside(self, mint: str) -> int:
        return len(self._inside.get(mint, ()))

    def selling(self, mint: str) -> int:
        return len(self._selling.get(mint, ()))

    def weight(self, mint: str) -> Decimal:
        """Tiebreaker only. A selling listed wallet contributes nothing."""
        if self.selling(mint):
            return Decimal(0)
        raw = self._per * Decimal(self.inside(mint))
        if raw > self._cap:
            return self._cap
        return raw

    def take_hits(self) -> tuple[SmartHit, ...]:
        pending = tuple(self._pending)
        self._pending.clear()
        return pending


_installed: dict[str, SmartWalletBook] = {
    "book": SmartWalletBook((), per_wallet=Decimal(0), cap=Decimal(0))
}


def install_wallet_book(book: SmartWalletBook) -> None:
    """Replace the process-wide book. The session reads it."""
    _installed["book"] = book


def current_wallet_book() -> SmartWalletBook:
    """The book the session stamps onto facts before the gates."""
    return _installed["book"]


def note_smart_wallet(wallet: str, mint: str, *, selling: bool = False) -> None:
    """Queue one observation. There is no chain client in this module."""
    current_wallet_book().submit(wallet, mint, selling=selling)


def _label(value: str, limit: int) -> str:
    cleaned = "".join(char if 32 <= ord(char) < 127 else "" for char in value)
    return " ".join(cleaned.split())[:limit]
