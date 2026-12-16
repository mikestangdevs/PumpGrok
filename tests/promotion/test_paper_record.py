"""Paper-record checks. Floors stay the LiveGate values; only the record changes."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.config.settings import ConfigError
from pumpgrok.execution.live.live_gate import (
    MAX_DRAWDOWN_FRACTION,
    MIN_CLOSED_TRADES,
    MIN_PAPER_DAYS,
    MIN_PROFIT_FACTOR,
)
from pumpgrok.promotion.thresholds import (
    PaperRecord,
    PromotionThresholdError,
    PromotionThresholds,
    default_thresholds_path,
    evaluate_paper_record,
    load_thresholds,
)
from pumpgrok.promotion.thresholds import _decimal as decimal_threshold
from pumpgrok.promotion.thresholds import _int_value as int_value
from pumpgrok.promotion.thresholds import _number_value as number_value
from pumpgrok.promotion.thresholds import _refuse_looser as refuse_looser

_GOOD = (
    "[promotion.thresholds]\n"
    "min_paper_days = 14\n"
    "min_closed_trades = 50\n"
    'min_profit_factor = "1.20"\n'
    'max_drawdown_fraction = "0.15"\n'
)


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "thresholds.toml"
    path.write_text(body, encoding="utf-8")
    return path


def _record(**overrides: object) -> PaperRecord:
    values: dict[str, object] = {
        "window_start": "2026-01-01T00:00:00Z",
        "paper_days": MIN_PAPER_DAYS,
        "closed_trades": MIN_CLOSED_TRADES,
        "gains_lamports": 120,
        "losses_lamports": 100,
        "max_drawdown_fraction": float(MAX_DRAWDOWN_FRACTION),
    }
    values.update(overrides)
    return PaperRecord(**values)  # type: ignore[arg-type]


def _thresholds() -> PromotionThresholds:
    return PromotionThresholds(
        min_paper_days=MIN_PAPER_DAYS,
        min_closed_trades=MIN_CLOSED_TRADES,
        min_profit_factor=Decimal(str(MIN_PROFIT_FACTOR)),
        max_drawdown_fraction=Decimal(str(MAX_DRAWDOWN_FRACTION)),
    )


def test_a_record_fails_closed_on_days_trades_and_drawdown() -> None:
    thresholds = _thresholds()
    short_days, days_reason = evaluate_paper_record(
        _record(paper_days=MIN_PAPER_DAYS - 1, losses_lamports=0), thresholds
    )
    short_trades, trades_reason = evaluate_paper_record(
        _record(closed_trades=MIN_CLOSED_TRADES - 1, losses_lamports=0), thresholds
    )
    undefined, undefined_reason = evaluate_paper_record(_record(losses_lamports=0), thresholds)
    deep, deep_reason = evaluate_paper_record(
        _record(losses_lamports=0, max_drawdown_fraction=float(MAX_DRAWDOWN_FRACTION) + 0.1),
        thresholds,
    )
    assert short_days is False and "paper days" in days_reason
    assert short_trades is False and "closed trades" in trades_reason
    assert undefined is False and "no losing closes" in undefined_reason
    assert deep is False and "drawdown" in deep_reason and "no losing closes" in deep_reason


def test_loader_rejects_a_bad_section_a_bad_decimal_and_a_missing_ratio(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="section missing"):
        load_thresholds(_write(tmp_path, "[promotion]\nthresholds = 1\n"))
    with pytest.raises(ConfigError, match="min_profit_factor"):
        load_thresholds(_write(tmp_path, _GOOD.replace('"1.20"', '"nope"')))
    body = _GOOD.replace('min_profit_factor = "1.20"\n', "")
    with pytest.raises(ConfigError, match="min_profit_factor"):
        load_thresholds(_write(tmp_path, body))
    with pytest.raises(ConfigError, match="not a decimal"):
        decimal_threshold("nope", "min_profit_factor")
    assert default_thresholds_path().name == "promotion_thresholds.toml"


def test_private_checks_refuse_a_bool_a_non_finite_number_and_a_looser_floor() -> None:
    with pytest.raises(PromotionThresholdError, match="integer"):
        int_value({"paper_days": True}, "paper_days")
    with pytest.raises(PromotionThresholdError, match="finite"):
        number_value({"max_drawdown_fraction": float("inf")}, "max_drawdown_fraction")
    with pytest.raises(PromotionThresholdError, match="number"):
        number_value({"max_drawdown_fraction": "0.1"}, "max_drawdown_fraction")
    loose = PromotionThresholds(
        min_paper_days=MIN_PAPER_DAYS - 1,
        min_closed_trades=MIN_CLOSED_TRADES,
        min_profit_factor=Decimal(str(MIN_PROFIT_FACTOR)),
        max_drawdown_fraction=Decimal(str(MAX_DRAWDOWN_FRACTION)),
    )
    with pytest.raises(PromotionThresholdError, match="min_days"):
        refuse_looser(loose)
    loose_trades = PromotionThresholds(
        min_paper_days=MIN_PAPER_DAYS,
        min_closed_trades=MIN_CLOSED_TRADES - 1,
        min_profit_factor=Decimal(str(MIN_PROFIT_FACTOR)),
        max_drawdown_fraction=Decimal(str(MAX_DRAWDOWN_FRACTION)),
    )
    with pytest.raises(PromotionThresholdError, match="min_closed_trades"):
        refuse_looser(loose_trades)
    loose_profit = PromotionThresholds(
        min_paper_days=MIN_PAPER_DAYS,
        min_closed_trades=MIN_CLOSED_TRADES,
        min_profit_factor=Decimal(str(MIN_PROFIT_FACTOR)) - Decimal("0.01"),
        max_drawdown_fraction=Decimal(str(MAX_DRAWDOWN_FRACTION)),
    )
    with pytest.raises(PromotionThresholdError, match="min_profit_factor"):
        refuse_looser(loose_profit)
    loose_draw = PromotionThresholds(
        min_paper_days=MIN_PAPER_DAYS,
        min_closed_trades=MIN_CLOSED_TRADES,
        min_profit_factor=Decimal(str(MIN_PROFIT_FACTOR)),
        max_drawdown_fraction=Decimal(str(MAX_DRAWDOWN_FRACTION)) + Decimal("0.01"),
    )
    with pytest.raises(PromotionThresholdError, match="max_drawdown_fraction"):
        refuse_looser(loose_draw)
