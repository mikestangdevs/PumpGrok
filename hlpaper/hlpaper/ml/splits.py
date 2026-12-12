"""Purged, embargoed walk-forward folds.

Train rows are strictly earlier than the test slice. A train row whose label
window still overlaps the test, or falls inside the embargo, is dropped.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol


class _Timed(Protocol):
    ts: int
    label_end_ts: int
    coin: str


def purged_folds[T: _Timed](
    samples: Sequence[T],
    n_splits: int,
    embargo_ms: int,
) -> list[tuple[list[T], list[T]]]:
    ordered = sorted(samples, key=lambda row: (row.ts, row.coin))
    count = len(ordered)
    if n_splits < 1 or count < n_splits + 1:
        return []
    fold_size = count // (n_splits + 1)
    if fold_size < 1:
        return []
    folds: list[tuple[list[T], list[T]]] = []
    for index in range(n_splits):
        start = count - (n_splits - index) * fold_size
        end = count if index == n_splits - 1 else start + fold_size
        test = list(ordered[start:end])
        if not test:
            continue
        cutoff = test[0].ts - embargo_ms
        train = [row for row in ordered[:start] if row.label_end_ts <= cutoff]
        if len(train) < 4:
            continue
        folds.append((train, test))
    return folds
