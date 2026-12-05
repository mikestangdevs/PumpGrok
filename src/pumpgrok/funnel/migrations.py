"""Migration times. A mint is evaluated on a fixed schedule, not when it is created."""

from __future__ import annotations

__all__ = ["MigrationBook", "eval_offsets"]


class MigrationBook:
    """One clock per mint. Slots are offsets in seconds from the migrate event."""

    def __init__(self) -> None:
        self._seen_ms: dict[str, int] = {}
        self._slot: dict[str, int] = {}

    def note(self, mint: str, now_ms: int) -> bool:
        """Record the first time this mint migrates. Later events do not move the clock."""
        if mint in self._seen_ms:
            return False
        self._seen_ms[mint] = now_ms
        self._slot[mint] = 0
        return True

    def due(self, now_ms: int, offsets: tuple[int, ...], limit: int) -> list[str]:
        """Mints whose next offset has arrived, oldest first."""
        if limit <= 0 or not offsets:
            return []
        ready: list[tuple[int, str]] = []
        for mint, started in self._seen_ms.items():
            slot = self._slot.get(mint, 0)
            if slot >= len(offsets):
                continue
            when = started + offsets[slot] * 1000
            if now_ms >= when:
                ready.append((when, mint))
        ready.sort()
        return [mint for _when, mint in ready[:limit]]

    def ack(self, mint: str) -> None:
        """The current slot was attempted. The next offset stays in the future."""
        if mint in self._slot:
            self._slot[mint] += 1

    def seen_ms(self, mint: str) -> int | None:
        return self._seen_ms.get(mint)

    def pending(self) -> int:
        return sum(1 for mint, slot in self._slot.items() if slot == 0)


def eval_offsets(min_age_seconds: int, followups: tuple[int, ...]) -> tuple[int, ...]:
    """First look is min_age after migration, then each later offset."""
    return tuple(sorted({min_age_seconds, *followups}))
