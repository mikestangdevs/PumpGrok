"""Migration times. A mint is evaluated on a fixed schedule, not when it is created."""

from __future__ import annotations

__all__ = ["MigrationBook", "eval_offsets"]


class MigrationBook:
    """One clock per mint. Slots are offsets in seconds from the migrate event."""

    def __init__(self) -> None:
        self._seen_ms: dict[str, int] = {}
        self._slot: dict[str, int] = {}
        self._hold_until: dict[str, int] = {}
        self._tries: dict[str, int] = {}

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
            if self._hold_until.get(mint, 0) > now_ms:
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

    def hold(self, mint: str, until_ms: int) -> None:
        """Do not spend the slot. The mint stays due after until_ms."""
        self._hold_until[mint] = until_ms

    def tries(self, mint: str) -> int:
        return self._tries.get(mint, 0)

    def bump_try(self, mint: str) -> int:
        count = self._tries.get(mint, 0) + 1
        self._tries[mint] = count
        return count

    def finish(self, mint: str) -> None:
        """Drop every remaining slot. Used for a ghost migration."""
        self._slot[mint] = 1_000_000
        self._hold_until.pop(mint, None)

    def seen_ms(self, mint: str) -> int | None:
        return self._seen_ms.get(mint)

    def pending(self) -> int:
        return sum(1 for mint, slot in self._slot.items() if slot == 0)

    def slot_seconds(self, mint: str, offsets: tuple[int, ...]) -> int | None:
        """The offset about to be evaluated, before ack."""
        slot = self._slot.get(mint)
        if slot is None or slot >= len(offsets):
            return None
        return offsets[slot]

    def count_since(self, now_ms: int, window_ms: int) -> int:
        start = now_ms - window_ms
        return sum(1 for seen in self._seen_ms.values() if seen >= start)


def eval_offsets(min_age_seconds: int, followups: tuple[int, ...]) -> tuple[int, ...]:
    """First look is min_age after migration, then each later offset."""
    return tuple(sorted({min_age_seconds, *followups}))
