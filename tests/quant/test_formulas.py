"""Quant formulas stay pure-Python and match the published identities."""

from __future__ import annotations

import math

import pytest

from pumpgrok.quant.formulas import (
    _norm_ppf,
    cvar,
    deflated_sharpe,
    ewma_vol,
    fractional_kelly,
    garman_klass_vol,
    probabilistic_sharpe,
    sortino,
)


def test_fractional_kelly_clips_negative_edge_and_caps_at_one() -> None:
    assert fractional_kelly(0.6, 1.0, fraction=1.0) == pytest.approx(0.2)
    assert fractional_kelly(0.6, 1.0, fraction=0.25) == pytest.approx(0.05)
    assert fractional_kelly(0.4, 1.0) == 0.0
    assert fractional_kelly(0.8, 1.0, fraction=2.0) == 1.0


def test_cvar_averages_the_worst_tail() -> None:
    assert cvar([-10.0, -1.0, 0.0, 1.0], alpha=0.25) == pytest.approx(-10.0)
    assert cvar([1.0, 2.0, 3.0, 4.0], alpha=0.5) == pytest.approx(1.5)


def test_sortino_and_ewma_and_garman_klass() -> None:
    assert sortino([0.1, 0.1, -0.1, -0.1]) == pytest.approx(0.0, abs=1e-9)
    assert ewma_vol([0.0, 0.0]) == 0.0
    assert garman_klass_vol([(10.0, 10.0, 10.0, 10.0)]) == 0.0
    vol = garman_klass_vol([(10.0, 12.0, 9.0, 11.0)])
    assert vol > 0


def test_probabilistic_sharpe_rises_when_the_sample_is_consistently_positive() -> None:
    weak = probabilistic_sharpe([0.01, -0.01, 0.02, -0.015])
    strong = probabilistic_sharpe([0.02, 0.021, 0.019] * 20)
    assert weak is not None and strong is not None
    assert strong > weak
    assert 0.9 < strong <= 1.0


def test_deflated_sharpe_is_below_the_raw_probability_when_many_trials_were_tried() -> None:
    returns = [0.01, 0.02, -0.005, 0.015, 0.012, 0.008]
    raw = probabilistic_sharpe(returns)
    deflated = deflated_sharpe(returns, n_trials=50)
    assert raw is not None and deflated is not None
    assert deflated < raw


def test_edge_inputs_are_refused_or_undefined() -> None:
    assert deflated_sharpe([0.01, 0.02, -0.01], n_trials=1) is not None
    assert deflated_sharpe([0.1], n_trials=2) is None
    with pytest.raises(ValueError):
        deflated_sharpe([0.1, 0.2], n_trials=0)
    with pytest.raises(ValueError):
        cvar([0.1], alpha=0)
    with pytest.raises(ValueError):
        fractional_kelly(0.5, 0)
    with pytest.raises(ValueError):
        garman_klass_vol([(1.0, 1.0, 2.0, 1.0)])
    with pytest.raises(ValueError):
        ewma_vol([])
    assert sortino([0.1, 0.2, 0.3]) is None
    assert probabilistic_sharpe([0.2, 0.2]) is None
    with pytest.raises(ValueError):
        _norm_ppf(0)


def test_short_samples_and_bad_inputs_are_refused() -> None:
    assert probabilistic_sharpe([0.1]) is None
    assert sortino([0.1]) is None
    with pytest.raises(ValueError):
        fractional_kelly(1.2, 1.0)
    with pytest.raises(ValueError):
        cvar([], alpha=0.05)
    with pytest.raises(ValueError):
        ewma_vol([0.1], lam=1.0)
    with pytest.raises(ValueError):
        garman_klass_vol([])
    assert math.isfinite(ewma_vol([0.1, -0.2, 0.05]))
