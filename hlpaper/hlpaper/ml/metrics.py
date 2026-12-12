"""Out-of-sample expectancy, deflated Sharpe, and a small PBO estimate.

Sharpe inputs are per-trade net returns after fees and funding. The deflated
Sharpe is the probability the observed Sharpe beats the expected maximum of
`n_trials` independent tries (Bailey and Lopez de Prado). PBO here is the
fraction of walk-forward folds whose in-sample-best threshold lands below the
out-of-sample median.
"""

from __future__ import annotations

import math
from decimal import Decimal

from ..decimals import ZERO

_EULER = 0.5772156649015329


def mean(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum(values, ZERO) / Decimal(len(values))


def mean_drop_top(values: list[Decimal], drop: int) -> Decimal | None:
    if len(values) <= drop:
        return None
    kept = sorted(values, reverse=True)[drop:]
    return sum(kept, ZERO) / Decimal(len(kept))


def median(values: list[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def probability_of_overfit(folds: list[tuple[list[float], list[float]]]) -> float:
    """Fraction of folds where the best in-sample trial is below the OOS median."""
    hits = 0
    used = 0
    for insample, oos in folds:
        if len(insample) < 2 or len(insample) != len(oos):
            continue
        best = max(range(len(insample)), key=lambda index: insample[index])
        used += 1
        if oos[best] < median(oos):
            hits += 1
    if used == 0:
        return 0.0
    return hits / used


def sharpe(returns: list[float]) -> float:
    count = len(returns)
    if count < 2:
        return 0.0
    avg = sum(returns) / count
    var = sum((item - avg) ** 2 for item in returns) / (count - 1)
    if var <= 0:
        return 0.0
    return avg / math.sqrt(var)


def deflated_sharpe(returns: list[float], n_trials: int) -> float:
    """Probability the Sharpe exceeds the multiple-testing benchmark."""
    count = len(returns)
    if count < 2 or n_trials < 1:
        return 0.0
    observed = sharpe(returns)
    variance = _sharpe_variance(returns, observed)
    if variance <= 0:
        return 1.0 if observed > 0 else 0.0
    benchmark = _expected_max_sharpe(variance, n_trials)
    score = (observed - benchmark) / math.sqrt(variance)
    return _norm_cdf(score)


def _sharpe_variance(returns: list[float], observed: float) -> float:
    count = len(returns)
    avg = sum(returns) / count
    second = sum((item - avg) ** 2 for item in returns) / count
    if second <= 0:
        return 0.0
    third = sum((item - avg) ** 3 for item in returns) / count
    fourth = sum((item - avg) ** 4 for item in returns) / count
    skew = third / (second**1.5)
    kurt = fourth / (second**2)
    numerator = 1.0 - skew * observed + ((kurt - 1.0) / 4.0) * observed * observed
    return numerator / (count - 1)


def _expected_max_sharpe(variance: float, n_trials: int) -> float:
    if n_trials <= 1:
        return 0.0
    first = _norm_ppf(1.0 - 1.0 / n_trials)
    second = _norm_ppf(1.0 - 1.0 / (n_trials * math.e))
    return math.sqrt(variance) * ((1.0 - _EULER) * first + _EULER * second)


def _norm_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def _norm_ppf(probability: float) -> float:
    """Acklam's inverse normal. Inputs are clamped to (0, 1)."""
    if probability <= 0.0:
        return -10.0
    if probability >= 1.0:
        return 10.0
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411385e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    plow = 0.02425
    phigh = 1 - plow
    if probability < plow:
        q = math.sqrt(-2 * math.log(probability))
        return _tail(q, c, d)
    if probability > phigh:
        q = math.sqrt(-2 * math.log(1 - probability))
        return -_tail(q, c, d)
    q = probability - 0.5
    r = q * q
    num = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
    den = ((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1
    return num / den


def _tail(q: float, c: tuple[float, ...], d: tuple[float, ...]) -> float:
    num = ((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]
    den = (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
    return num / den
