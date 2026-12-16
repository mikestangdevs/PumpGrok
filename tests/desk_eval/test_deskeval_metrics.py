"""Hand-checked statistics. Expected values are written out, not copied from the scorer."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from deskeval.metrics import (
    deflated_sharpe,
    evaluate_desk,
    expectancy,
    expectancy_without_top_winners,
    max_drawdown,
    norm_cdf,
    norm_ppf,
    sharpe_ratio,
    student_t_two_sided,
)
from deskeval.models import BookSample, Close, DeskData

_PNLS = [
    Decimal(10),
    Decimal(-2),
    Decimal(5),
    Decimal(-1),
    Decimal(8),
    Decimal(-4),
    Decimal(1),
    Decimal(3),
]


def test_expectancy_and_drawdown_match_the_running_sum() -> None:
    # 10-2+5-1+8-4+1+3 = 20, and 20/8 = 2.5.
    assert expectancy(_PNLS) == Decimal("2.5")
    # Winners above zero, largest first: 10, 8, 5. Left: -2, -1, -4, 1, 3 = -3/5.
    assert expectancy_without_top_winners(_PNLS) == Decimal("-0.6")
    # Equity 10, 8, 13, 12, 20, 16, 17, 20. The trough under 20 is 16, so the gap is 4.
    assert max_drawdown(_PNLS) == Decimal(4)


def test_fewer_than_three_winners_drops_every_winner() -> None:
    # One winner. Remaining -5 and -1, mean -3.
    assert expectancy_without_top_winners([Decimal(1), Decimal(-5), Decimal(-1)]) == Decimal(-3)
    assert expectancy_without_top_winners([Decimal(1), Decimal(2)]) is None
    assert expectancy([]) is None
    assert max_drawdown([]) is None


def test_sharpe_uses_the_sample_standard_deviation() -> None:
    returns = [0.10, -0.02, 0.05, -0.01, 0.08, -0.04, 0.01, 0.03]
    mean = sum(returns) / len(returns)
    variance = sum((item - mean) ** 2 for item in returns) / (len(returns) - 1)
    assert sharpe_ratio(returns) == mean / math.sqrt(variance)
    assert sharpe_ratio([0.01]) is None
    assert sharpe_ratio([0.02, 0.02]) is None


def test_normal_quantile_and_student_t_match_published_tables() -> None:
    assert norm_cdf(0.0) == 0.5
    # Published standard-normal quantile for a two-sided 5 percent test.
    assert norm_ppf(0.975) == pytest.approx(1.959963984540054, abs=1e-6)
    # Two-sided 5 percent critical value of t with 10 degrees of freedom is 2.228.
    assert student_t_two_sided(2.228, 10) == pytest.approx(0.05, abs=0.001)
    assert student_t_two_sided(0.0, 10) == 1.0


def test_deflated_sharpe_is_the_probabilistic_sharpe_at_the_expected_maximum() -> None:
    returns = [0.10, -0.02, 0.05, -0.01, 0.08, -0.04, 0.01, 0.03]
    trials = 5
    mean = sum(returns) / len(returns)
    centered = [item - mean for item in returns]
    variance = sum(item * item for item in centered) / (len(returns) - 1)
    std = math.sqrt(variance)
    sharpe = mean / std
    skew = sum(item**3 for item in centered) / len(returns) / std**3
    kurtosis = sum(item**4 for item in centered) / len(returns) / std**4
    factor = 1.0 - skew * sharpe + ((kurtosis - 1.0) / 4.0) * sharpe * sharpe
    sigma = math.sqrt(factor / (len(returns) - 1))
    euler = 0.5772156649015328606
    z_bar = (1.0 - euler) * norm_ppf(1.0 - 1.0 / trials) + euler * norm_ppf(
        1.0 - 1.0 / (trials * math.e)
    )
    expected = norm_cdf((sharpe - sigma * z_bar) / sigma)
    assert deflated_sharpe(returns, n_trials=trials) == expected


def test_drift_flags_a_shift_and_stays_quiet_when_the_windows_match() -> None:
    flagged = _desk(_closes(Decimal(1), Decimal(-1)))
    quiet = _desk(_closes(Decimal(1), Decimal(1)))
    thin = _desk(_closes(Decimal(1), Decimal(-1), early=19))
    flag_book = evaluate_desk(flagged)[0]
    quiet_book = evaluate_desk(quiet)[0]
    thin_book = evaluate_desk(thin)[0]
    assert flag_book.drift == "flag"
    assert flag_book.drift_p == 0.0
    assert quiet_book.drift == "ok"
    assert quiet_book.drift_p == 1.0
    assert thin_book.drift == "insufficient"
    assert thin_book.drift_p is None


def _closes(early_pnl: Decimal, recent_pnl: Decimal, *, early: int = 20) -> tuple[Close, ...]:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    recent_at = start + timedelta(days=10)
    rows = [_close(early_pnl, start, index) for index in range(early)]
    rows.extend(_close(recent_pnl, recent_at, index) for index in range(20))
    return tuple(rows)


def _close(pnl: Decimal, moment: datetime, index: int) -> Close:
    return Close(
        pnl=pnl,
        fee=Decimal(0),
        slippage=Decimal(0),
        basis=Decimal(1),
        closed_at=moment + timedelta(seconds=index),
        config_version="v",
    )


def _desk(closes: tuple[Close, ...]) -> DeskData:
    book = BookSample(
        desk="pumpgrok",
        book="s0",
        closes=closes,
        configured_version="v",
        benchmark=None,
        benchmark_note="n/a",
        reconciliation="ok",
        mismatches=(),
    )
    return DeskData("pumpgrok", "memory", (book,), frozenset({"v"}))
