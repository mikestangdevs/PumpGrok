"""Leak-free labels, purged folds, and the logistic walk-forward report."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from hlpaper.ledger import Ledger
from hlpaper.ml.cli import main
from hlpaper.ml.dataset import FEATURE_NAMES, Sample, build_samples
from hlpaper.ml.labels import BarrierSpec, barrier_outcome
from hlpaper.ml.metrics import deflated_sharpe, mean_drop_top, probability_of_overfit
from hlpaper.ml.model import LOGISTIC, backend_name
from hlpaper.ml.splits import purged_folds
from hlpaper.ml.train import evaluate_samples
from tests.support import settings

SPEC = BarrierSpec(
    stop_atr=Decimal("1.5"),
    trail_atr=Decimal("1.5"),
    trail_arm_atr=Decimal("1"),
    max_hold_bars=4,
    taker_rate=Decimal("0.00045"),
)


def test_stop_hits_before_a_later_rally_and_fees_are_charged() -> None:
    stopped = barrier_outcome(
        1,
        Decimal(100),
        Decimal(10),
        ((Decimal(101), Decimal(80), Decimal(90)), (Decimal(200), Decimal(190), Decimal(200))),
        (Decimal("0.0001"),),
        SPEC,
    )
    assert stopped is not None
    assert stopped.barrier == "stop"
    assert stopped.exit_px == Decimal(85)
    assert stopped.label == 0
    assert stopped.net_return < Decimal("-0.15")


def test_vertical_barrier_uses_the_hold_and_not_a_later_bar() -> None:
    held = barrier_outcome(
        1,
        Decimal(100),
        Decimal(1),
        tuple((Decimal("100.2"), Decimal("99.8"), Decimal(100)) for _ in range(6)),
        (),
        SPEC,
    )
    assert held is not None
    assert held.barrier == "vertical"
    assert held.held == 4
    assert held.net_return == -(SPEC.taker_rate * 2)


def test_trail_arms_on_one_bar_and_exits_on_the_next() -> None:
    outcome = barrier_outcome(
        1,
        Decimal(100),
        Decimal(10),
        (
            (Decimal(130), Decimal(100), Decimal(125)),
            (Decimal(125), Decimal(100), Decimal(110)),
        ),
        (),
        SPEC,
    )
    assert outcome is not None
    assert outcome.barrier == "trail"
    assert outcome.held == 2
    assert outcome.exit_px == Decimal(115)


def test_purge_drops_a_label_that_overlaps_the_test() -> None:
    rows = [_sample(ts, ts + 5) for ts in range(0, 80, 10)]
    folds = purged_folds(rows, n_splits=1, embargo_ms=0)
    assert folds
    train, test = folds[0]
    assert test[0].ts > max(row.label_end_ts for row in train)
    assert all(row.label_end_ts <= test[0].ts for row in train)


def test_features_ignore_later_funding_and_csv_fills_gaps(tmp_path: Path) -> None:
    cfg = settings()
    ledger = Ledger(tmp_path / "ml.sqlite", cfg.config_version, cfg.config_hash)
    _decision(ledger, cfg, 3_600_000, "BTC", "long", "100", "2")
    ledger.conn.execute(
        """
        INSERT INTO tape_market (coin, ts_ms, funding, open_interest, config_version, config_hash)
        VALUES ('BTC', 1000, '0.01', '10', 'v', 'h'), ('BTC', 9000000, '0.9', '50', 'v', 'h')
        """
    )
    ledger.conn.execute(
        """
        INSERT INTO tape_books (ts_ms, coin, bids, asks, config_version, config_hash)
        VALUES (1000, 'BTC', '100:5', '101:1', 'v', 'h'), (9000000, 'BTC', '1:9', '2:1', 'v', 'h')
        """
    )
    csv_path = tmp_path / "candles.csv"
    csv_path.write_text(
        "coin,interval,t,o,h,l,c,v\nBTC,1h,0,100,101,99,100,1\nBTC,1h,3600000,100,101,99,100,1\n",
        encoding="utf-8",
    )
    samples = build_samples(ledger, SPEC, csv_path)
    assert len(samples) == 1
    sample = samples[0]
    assert sample.features[FEATURE_NAMES.index("funding_rate")] == 0.01
    assert sample.features[FEATURE_NAMES.index("obi")] > 0
    assert sample.label_end_ts >= sample.ts


def test_walk_forward_reports_expectancy_without_lightgbm() -> None:
    assert backend_name() == LOGISTIC
    samples = []
    for index in range(24):
        good = index % 2 == 0
        samples.append(
            Sample(
                ts=index * 3_600_000,
                label_end_ts=index * 3_600_000 + 3_600_000,
                features=(1.0 if good else -1.0, 0.0, 0.0, 0.1, 1.0, 1.0, 1.0),
                label=1 if good else 0,
                net_return=Decimal("0.02") if good else Decimal("-0.01"),
                coin="BTC",
                barrier="vertical",
            )
        )
    report = evaluate_samples(samples, n_splits=2, embargo_ms=0, thresholds=(0.5, 0.6))
    assert report.backend == LOGISTIC
    assert report.trial_count == 2
    assert report.folds >= 1
    assert report.taken > 0
    assert report.expectancy == Decimal("0.02")
    assert report.expectancy_ex_top3 == Decimal("0.02")
    assert report.pbo == 0.0
    text = "\n".join(report.lines())
    assert "oos_expectancy_ex_top3:" in text
    assert "pbo:" in text
    assert "live_trading: off" in text


def test_metrics_helpers() -> None:
    assert mean_drop_top([Decimal(10), Decimal(4), Decimal(1), Decimal(-3)], 3) == Decimal(-3)
    assert probability_of_overfit([([10.0, 1.0], [-1.0, 5.0])]) == 1.0
    assert probability_of_overfit([([10.0, 1.0], [5.0, -1.0])]) == 0.0
    strong = [0.02 + (index % 3) * 0.001 for index in range(30)]
    assert deflated_sharpe(strong, 1) > 0.5


def test_cli_on_an_empty_ledger_exits_2(tmp_path: Path) -> None:
    path = tmp_path / "empty.sqlite"
    cfg = settings()
    ledger = Ledger(path, cfg.config_version, cfg.config_hash)
    ledger.close()
    assert main(["--ledger", str(path)]) == 2


def test_package_does_not_name_a_foundation_model() -> None:
    root = Path(__file__).resolve().parents[1]
    banned = ("kronos", "chronos", "huggingface", "10.20.10.18", "dgx01")
    for path in root.rglob("*"):
        if path.name == "test_ml.py":
            continue
        if path.suffix not in {".py", ".yaml", ".toml", ".md"} or "var" in path.parts:
            continue
        text = path.read_text(encoding="utf-8").lower()
        for word in banned:
            assert word not in text, path


def _sample(index: int, end: int) -> Sample:
    return Sample(
        ts=index,
        label_end_ts=end,
        features=(0.0,) * len(FEATURE_NAMES),
        label=1,
        net_return=Decimal(1),
        coin="BTC",
        barrier="vertical",
    )


def _decision(
    ledger: Ledger,
    cfg: object,
    ts_ms: int,
    coin: str,
    bias: str,
    mark: str,
    atr: str,
) -> None:
    version = cfg.config_version
    digest = cfg.config_hash
    ledger.insert_decision(
        (
            "2026-12-05T01:00:00Z",
            ts_ms,
            version,
            digest,
            coin,
            bias,
            bias,
            0,
            "",
            "",
            0,
            "0",
            "10",
            mark,
            atr,
            "0.5",
            "none",
            "",
            bias,
            bias,
            1,
        )
    )
    ledger.commit()
