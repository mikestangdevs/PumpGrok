"""Walk-forward fit and the out-of-sample report.

The primary threshold is the first one. The full threshold list is the trial
count used by the deflated Sharpe and by PBO.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from ..decimals import ZERO, s
from ..ledger import Ledger
from .dataset import Sample, build_samples
from .labels import BarrierSpec
from .metrics import deflated_sharpe, mean, mean_drop_top, probability_of_overfit
from .model import fit_proba
from .splits import purged_folds


@dataclass(frozen=True)
class Report:
    backend: str
    samples: int
    folds: int
    taken: int
    expectancy: Decimal | None
    expectancy_ex_top3: Decimal | None
    deflated_sharpe: float
    trial_count: int
    pbo: float

    def lines(self) -> list[str]:
        return [
            f"backend: {self.backend}",
            f"samples: {self.samples}",
            f"folds: {self.folds}",
            f"oos_taken: {self.taken}",
            f"oos_expectancy: {_opt(self.expectancy)}",
            f"oos_expectancy_ex_top3: {_opt(self.expectancy_ex_top3)}",
            f"deflated_sharpe: {self.deflated_sharpe:.6f}",
            f"trial_count: {self.trial_count}",
            f"pbo: {self.pbo:.6f}",
            "live_trading: off",
        ]


def evaluate_ledger(
    ledger: Ledger,
    *,
    spec: BarrierSpec,
    candles_csv: Path | None = None,
    n_splits: int = 4,
    embargo_bars: int = 48,
    thresholds: tuple[float, ...] = (0.5, 0.55, 0.6),
) -> Report:
    samples = build_samples(ledger, spec, candles_csv)
    return evaluate_samples(
        samples,
        n_splits=n_splits,
        embargo_ms=embargo_bars * 3_600_000,
        thresholds=thresholds,
    )


def evaluate_samples(
    samples: list[Sample],
    *,
    n_splits: int,
    embargo_ms: int,
    thresholds: tuple[float, ...],
) -> Report:
    folds = purged_folds(samples, n_splits, embargo_ms)
    taken: list[Decimal] = []
    scored: list[tuple[list[float], list[float]]] = []
    backend = "logistic"
    primary = thresholds[0] if thresholds else 0.5
    for train, test in folds:
        name, train_p, test_p = fit_proba(_matrix(train), _labels(train), _matrix(test))
        backend = name
        taken.extend(_selected(test, test_p, primary))
        scored.append(
            (
                [_score(train, train_p, threshold) for threshold in thresholds],
                [_score(test, test_p, threshold) for threshold in thresholds],
            )
        )
    returns = [float(item) for item in taken]
    return Report(
        backend=backend,
        samples=len(samples),
        folds=len(folds),
        taken=len(taken),
        expectancy=mean(taken),
        expectancy_ex_top3=mean_drop_top(taken, 3),
        deflated_sharpe=deflated_sharpe(returns, len(thresholds)),
        trial_count=len(thresholds),
        pbo=probability_of_overfit(scored),
    )


def _matrix(samples: list[Sample]) -> list[list[float]]:
    return [list(sample.features) for sample in samples]


def _labels(samples: list[Sample]) -> list[int]:
    return [sample.label for sample in samples]


def _selected(samples: list[Sample], probs: list[float], threshold: float) -> list[Decimal]:
    chosen: list[Decimal] = []
    for sample, prob in zip(samples, probs, strict=True):
        if prob >= threshold:
            chosen.append(sample.net_return)
    return chosen


def _score(samples: list[Sample], probs: list[float], threshold: float) -> float:
    chosen = _selected(samples, probs, threshold)
    if not chosen:
        return 0.0
    return float(sum(chosen, ZERO) / Decimal(len(chosen)))


def _opt(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return s(value)
