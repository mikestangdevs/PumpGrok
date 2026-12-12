"""Pure-Python grading formulas.

Adapted from DipperPol/quant-formulas-trading (MIT License):
https://github.com/DipperPol/quant-formulas-trading

Skipped on purpose: Black-Scholes option pricing and Almgren-Chriss impact.
Sharpe ratios here are per-observation, not annualized. Kurtosis is the raw
fourth standardized moment (a normal sample is about 3).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

__all__ = [
    "cvar",
    "deflated_sharpe",
    "ewma_vol",
    "fractional_kelly",
    "garman_klass_vol",
    "probabilistic_sharpe",
    "sortino",
]

_EULER = 0.5772156649015329


def probabilistic_sharpe(
    returns: Sequence[float],
    *,
    benchmark: float = 0.0,
) -> float | None:
    """Probability the true Sharpe beats ``benchmark`` (Bailey and Lopez de Prado)."""
    moments = _sharpe_moments(returns)
    if moments is None:
        return None
    sharpe, count, skew, kurtosis = moments
    return _psr(sharpe, count, skew, kurtosis, benchmark)


def deflated_sharpe(returns: Sequence[float], *, n_trials: int) -> float | None:
    """Sharpe deflated for the best of ``n_trials`` tries, then passed through PSR."""
    if n_trials < 1:
        raise ValueError("n_trials must be at least 1")
    moments = _sharpe_moments(returns)
    if moments is None:
        return None
    sharpe, count, skew, kurtosis = moments
    variance = _sr_variance(sharpe, skew, kurtosis)
    sigma = math.sqrt(variance / (count - 1))
    benchmark = sigma * _expected_max_z(n_trials)
    return _psr(sharpe, count, skew, kurtosis, benchmark)


def cvar(returns: Sequence[float], *, alpha: float = 0.05) -> float:
    """Mean of the worst ``alpha`` fraction of returns. More negative is worse."""
    if not returns:
        raise ValueError("cvar needs at least one return")
    if not 0 < alpha <= 1:
        raise ValueError("alpha must be in (0, 1]")
    ordered = sorted(float(item) for item in returns)
    count = max(1, math.ceil(len(ordered) * alpha))
    tail = ordered[:count]
    return sum(tail) / len(tail)


def sortino(returns: Sequence[float], *, target: float = 0.0) -> float | None:
    """Mean excess over ``target`` divided by downside deviation. None if undefined."""
    if len(returns) < 2:
        return None
    values = [float(item) for item in returns]
    mean = sum(values) / len(values)
    downside = math.sqrt(sum(min(item - target, 0.0) ** 2 for item in values) / len(values))
    if downside == 0:
        return None
    return (mean - target) / downside


def fractional_kelly(win_rate: float, payoff_ratio: float, *, fraction: float = 0.25) -> float:
    """Fraction of full Kelly. Negative edge sizes to zero. Never above 1."""
    if not 0 <= win_rate <= 1:
        raise ValueError("win_rate must be in [0, 1]")
    if payoff_ratio <= 0 or fraction <= 0:
        raise ValueError("payoff_ratio and fraction must be positive")
    full = win_rate - (1 - win_rate) / payoff_ratio
    sized = fraction * full
    if sized < 0:
        return 0.0
    if sized > 1:
        return 1.0
    return sized


def garman_klass_vol(bars: Sequence[tuple[float, float, float, float]]) -> float:
    """Garman-Klass volatility from (open, high, low, close) bars. Zero if flat."""
    if not bars:
        raise ValueError("garman_klass_vol needs at least one bar")
    total = 0.0
    for opened, high, low, closed in bars:
        if min(opened, high, low, closed) <= 0 or high < low:
            raise ValueError("bar prices must be positive and high must cover low")
        log_hl = math.log(high / low)
        log_co = math.log(closed / opened)
        total += 0.5 * log_hl**2 - (2 * math.log(2) - 1) * log_co**2
    return math.sqrt(max(0.0, total / len(bars)))


def ewma_vol(returns: Sequence[float], *, lam: float = 0.94) -> float:
    """RiskMetrics EWMA volatility. ``lam`` is the decay, typically 0.94."""
    if not returns:
        raise ValueError("ewma_vol needs at least one return")
    if not 0 < lam < 1:
        raise ValueError("lam must be in (0, 1)")
    variance = 0.0
    for item in returns:
        variance = lam * variance + (1 - lam) * float(item) ** 2
    return math.sqrt(variance)


def _sharpe_moments(
    returns: Sequence[float],
) -> tuple[float, int, float, float] | None:
    count = len(returns)
    if count < 2:
        return None
    values = [float(item) for item in returns]
    mean = sum(values) / count
    variance = sum((item - mean) ** 2 for item in values) / (count - 1)
    if variance <= 0:
        return None
    std = math.sqrt(variance)
    skew = sum((item - mean) ** 3 for item in values) / count / std**3
    kurtosis = sum((item - mean) ** 4 for item in values) / count / std**4
    return mean / std, count, skew, kurtosis


def _sr_variance(sharpe: float, skew: float, kurtosis: float) -> float:
    raw = 1 - skew * sharpe + ((kurtosis - 1) / 4) * sharpe**2
    return raw if raw > 1e-12 else 1e-12


def _psr(sharpe: float, count: int, skew: float, kurtosis: float, benchmark: float) -> float:
    sigma = math.sqrt(_sr_variance(sharpe, skew, kurtosis) / (count - 1))
    if sigma <= 0:
        return 0.0
    return _norm_cdf((sharpe - benchmark) / sigma)


def _expected_max_z(n_trials: int) -> float:
    if n_trials == 1:
        return 0.0
    first = _norm_ppf(1 - 1 / n_trials)
    second = _norm_ppf(1 - 1 / (n_trials * math.e))
    return (1 - _EULER) * first + _EULER * second


def _norm_cdf(value: float) -> float:
    return 0.5 * (1 + math.erf(value / math.sqrt(2)))


def _norm_ppf(probability: float) -> float:
    if not 0 < probability < 1:
        raise ValueError("probability must be in (0, 1)")
    low = -12.0
    high = 12.0
    for _ in range(80):
        mid = (low + high) / 2
        if _norm_cdf(mid) < probability:
            low = mid
        else:
            high = mid
    return (low + high) / 2
