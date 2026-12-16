"""Per-close performance statistics.

Sharpe ratios are per close, not annualized. The deflated Sharpe ratio is the
probabilistic Sharpe ratio at the expected maximum Sharpe under N independent
trials (Bailey and Lopez de Prado, Journal of Portfolio Management, 2014).
Drift uses Welch's two-sample t-test (Welch, Biometrika, 1947).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

from deskeval.models import BookReport, BookSample, Close, DeskData

_EULER = 0.5772156649015328606
_WEEK = timedelta(days=7)
_DRIFT_ALPHA = 0.05
_MIN_DRIFT = 20
_DSR_BAR = 0.95
_TOP_WINNERS = 3
_BETACF_ITERS = 200
_BETACF_EPS = 3e-14
_BETACF_FPMIN = 1e-300
_PPF_ITERS = 80

__all__ = [
    "deflated_sharpe",
    "evaluate_desk",
    "expectancy",
    "expectancy_without_top_winners",
    "max_drawdown",
    "norm_cdf",
    "norm_ppf",
    "sharpe_ratio",
    "student_t_two_sided",
]


def evaluate_desk(data: DeskData) -> tuple[BookReport, ...]:
    """Score every book. Trial count is desk-wide versions plus the number of books."""
    trials = max(len(data.versions) + len(data.books), 1)
    return tuple(_evaluate_book(book, trials) for book in data.books)


def expectancy(pnls: Sequence[Decimal]) -> Decimal | None:
    """Mean pnl per close. ``None`` when there are no closes."""
    if not pnls:
        return None
    return sum(pnls, start=Decimal(0)) / Decimal(len(pnls))


def expectancy_without_top_winners(
    pnls: Sequence[Decimal],
    *,
    drop: int = _TOP_WINNERS,
) -> Decimal | None:
    """Mean pnl after the largest winning closes are removed.

    A winner has pnl above zero. Fewer winners than ``drop`` removes every winner.
    ``None`` when nothing remains.
    """
    if not pnls:
        return None
    winners = sorted((pnl for pnl in pnls if pnl > 0), reverse=True)
    remaining = list(pnls)
    for pnl in winners[:drop]:
        remaining.remove(pnl)
    return expectancy(remaining)


def max_drawdown(pnls: Sequence[Decimal]) -> Decimal | None:
    """Peak-to-trough decline of cumulative pnl, starting from zero. Dollars."""
    if not pnls:
        return None
    equity = Decimal(0)
    peak = Decimal(0)
    worst = Decimal(0)
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        worst = max(worst, peak - equity)
    return worst


def stressed_expectancy(closes: Sequence[Close], scale: int) -> Decimal | None:
    """Mean pnl when recorded fees and slippage are multiplied by ``scale``."""
    if scale < 1:
        raise ValueError("scale must be at least 1")
    if not closes:
        return None
    extra = Decimal(scale - 1)
    pnls = [close.pnl - extra * (close.fee + close.slippage) for close in closes]
    return expectancy(pnls)


def sharpe_ratio(returns: Sequence[float]) -> float | None:
    """Mean divided by the sample standard deviation. ``None`` when undefined."""
    moments = _sharpe_moments(returns)
    if moments is None:
        return None
    return moments[0]


def deflated_sharpe(returns: Sequence[float], *, n_trials: int) -> float | None:
    """Probability the true Sharpe beats the expected maximum of ``n_trials`` tries."""
    if n_trials < 1:
        raise ValueError("n_trials must be at least 1")
    moments = _sharpe_moments(returns)
    if moments is None:
        return None
    sharpe, count, skew, kurtosis = moments
    sigma = _sharpe_sigma(sharpe, count, skew, kurtosis)
    if sigma is None:
        return None
    benchmark = 0.0 if n_trials == 1 else sigma * _expected_max_z(n_trials)
    return norm_cdf((sharpe - benchmark) / sigma)


def student_t_two_sided(statistic: float, degrees: float) -> float:
    """Two-sided tail probability of a Student t random variable."""
    if degrees <= 0:
        raise ValueError("degrees of freedom must be positive")
    if statistic == 0:
        return 1.0
    x = degrees / (degrees + statistic * statistic)
    return _regularized_incomplete_beta(x, degrees / 2, 0.5)


def norm_cdf(value: float) -> float:
    """Standard normal cumulative distribution function."""
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def norm_ppf(probability: float) -> float:
    """Inverse of ``norm_cdf``, by bisection on a wide bracket."""
    if not 0.0 < probability < 1.0:
        raise ValueError("probability must be in (0, 1)")
    low = -12.0
    high = 12.0
    for _ in range(_PPF_ITERS):
        mid = (low + high) / 2
        if norm_cdf(mid) < probability:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def _evaluate_book(sample: BookSample, trials: int) -> BookReport:
    ordered = tuple(sorted(sample.closes, key=lambda close: close.closed_at))
    pnls = [close.pnl for close in ordered]
    mean = expectancy(pnls)
    mean_2x = stressed_expectancy(ordered, 2)
    mean_3x = stressed_expectancy(ordered, 3)
    returns = _returns(ordered)
    sharpe = sharpe_ratio(returns)
    dsr = deflated_sharpe(returns, n_trials=trials)
    drift, drift_p = _drift(ordered, _current_version(ordered, sample.configured_version))
    return BookReport(
        desk=sample.desk,
        book=sample.book,
        closes=len(ordered),
        expectancy=mean,
        expectancy_without_top3=expectancy_without_top_winners(pnls),
        max_drawdown=max_drawdown(pnls),
        sharpe_per_close=sharpe,
        trials=trials,
        dsr=dsr,
        survives_trials=_survives(dsr),
        expectancy_cost_2x=mean_2x,
        expectancy_cost_3x=mean_3x,
        cost_stress_2x=_stress_label(mean_2x),
        cost_stress_3x=_stress_label(mean_3x),
        drift=drift,
        drift_p=drift_p,
        benchmark_note=sample.benchmark_note,
        benchmark=sample.benchmark,
        reconciliation=sample.reconciliation,
        mismatches=sample.mismatches,
    )


def _returns(closes: Sequence[Close]) -> list[float]:
    values: list[float] = []
    for close in closes:
        if close.basis <= 0:
            continue
        values.append(float(close.pnl / close.basis))
    return values


def _current_version(closes: Sequence[Close], configured: str | None) -> str | None:
    if not closes:
        return configured
    if configured is not None:
        return configured
    return max(closes, key=lambda close: close.closed_at).config_version


def _drift(closes: Sequence[Close], version: str | None) -> tuple[str, float | None]:
    if version is None:
        return "insufficient", None
    chosen = [close for close in closes if close.config_version == version]
    if not chosen:
        return "insufficient", None
    start = min(close.closed_at for close in chosen)
    end = max(close.closed_at for close in chosen)
    early = [close for close in chosen if start <= close.closed_at < start + _WEEK]
    recent = [close for close in chosen if end - _WEEK < close.closed_at <= end]
    if len(early) < _MIN_DRIFT or len(recent) < _MIN_DRIFT:
        return "insufficient", None
    p_value = _welch_p(_pnls(early), _pnls(recent))
    label = "flag" if p_value < _DRIFT_ALPHA else "ok"
    return label, p_value


def _pnls(closes: Sequence[Close]) -> list[float]:
    return [float(close.pnl) for close in closes]


def _welch_p(left: Sequence[float], right: Sequence[float]) -> float:
    n1 = len(left)
    n2 = len(right)
    mean1 = sum(left) / n1
    mean2 = sum(right) / n2
    if n1 < 2 or n2 < 2:
        return 0.0 if mean1 != mean2 else 1.0
    var1 = sum((item - mean1) ** 2 for item in left) / (n1 - 1)
    var2 = sum((item - mean2) ** 2 for item in right) / (n2 - 1)
    se2 = var1 / n1 + var2 / n2
    if se2 <= 0:
        return 0.0 if mean1 != mean2 else 1.0
    statistic = (mean1 - mean2) / math.sqrt(se2)
    df_den = (var1 / n1) ** 2 / (n1 - 1) + (var2 / n2) ** 2 / (n2 - 1)
    if df_den <= 0:
        return 0.0 if mean1 != mean2 else 1.0
    return student_t_two_sided(statistic, (se2**2) / df_den)


def _stress_label(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    if value > 0:
        return "pass"
    return "fail"


def _survives(dsr: float | None) -> str:
    if dsr is not None and dsr >= _DSR_BAR:
        return "yes"
    return "no"


def _sharpe_moments(
    returns: Sequence[float],
) -> tuple[float, int, float, float] | None:
    count = len(returns)
    if count < 2:
        return None
    mean = sum(returns) / count
    centered = [item - mean for item in returns]
    variance = sum(item * item for item in centered) / (count - 1)
    if variance <= 0:
        return None
    std = math.sqrt(variance)
    skew = sum(item**3 for item in centered) / count / std**3
    kurtosis = sum(item**4 for item in centered) / count / std**4
    return mean / std, count, skew, kurtosis


def _sharpe_sigma(sharpe: float, count: int, skew: float, kurtosis: float) -> float | None:
    """Standard error of the Sharpe estimator (Mertens, as used by Bailey and Lopez de Prado)."""
    factor = 1.0 - skew * sharpe + ((kurtosis - 1.0) / 4.0) * sharpe * sharpe
    if factor <= 0 or count < 2:
        return None
    return math.sqrt(factor / (count - 1))


def _expected_max_z(n_trials: int) -> float:
    """Expected maximum of N standard normals, Euler-Mascheroni approximation."""
    first = norm_ppf(1.0 - 1.0 / n_trials)
    second = norm_ppf(1.0 - 1.0 / (n_trials * math.e))
    return (1.0 - _EULER) * first + _EULER * second


def _regularized_incomplete_beta(x: float, a: float, b: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_beta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(a * math.log(x) + b * math.log(1.0 - x) + log_beta)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _betacf(a: float, b: float, x: float) -> float:
    """Lentz continued fraction for the incomplete beta."""
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = _nz(1.0 - qab * x / qap)
    d = 1.0 / d
    h = d
    for m in range(1, _BETACF_ITERS + 1):
        h, c, d, done = _betacf_pair(h, c, d, m * (b - m) * x / ((qam + 2 * m) * (a + 2 * m)))
        if done:
            return h
        num = -(a + m) * (qab + m) * x / ((a + 2 * m) * (qap + 2 * m))
        h, c, d, done = _betacf_pair(h, c, d, num)
        if done:
            return h
    return h


def _betacf_pair(h: float, c: float, d: float, aa: float) -> tuple[float, float, float, bool]:
    d = _nz(1.0 + aa * d)
    c = _nz(1.0 + aa / c)
    d = 1.0 / d
    delta = d * c
    return h * delta, c, d, abs(delta - 1.0) < _BETACF_EPS


def _nz(value: float) -> float:
    if abs(value) < _BETACF_FPMIN:
        return _BETACF_FPMIN
    return value
