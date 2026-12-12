"""Report math, the promotion bar, and the command line."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from hlpaper.cli import _parser, main
from hlpaper.config import load_settings
from hlpaper.ledger import Ledger
from hlpaper.report import render_report, render_status
from tests.support import ROOT, settings


def _ledger(tmp_path: Path) -> tuple[Ledger, object]:
    cfg = settings()
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    return ledger, cfg


def _close(ledger: Ledger, variant: int, pnl: str, ts_ms: int) -> None:
    ledger.insert_trade(
        (
            "2026-12-05T00:00:00Z",
            ts_ms,
            ledger.version,
            ledger.config_hash,
            variant,
            "BTC",
            "long",
            "close",
            "1",
            "100",
            "0.1",
            "100",
            "test",
            pnl,
        )
    )


def test_expectancy_excludes_top_trades_and_live_stays_off(tmp_path: Path) -> None:
    ledger, cfg = _ledger(tmp_path)
    for index, pnl in enumerate(("10", "4", "1", "-3")):
        _close(ledger, 3, pnl, index)
    for equity in ("100", "130", "100"):
        ledger.insert_equity(
            (
                "2026-12-05T00:00:00Z",
                0,
                ledger.version,
                ledger.config_hash,
                3,
                equity,
                equity,
                "0",
                "0",
                "",
            )
        )
    text = render_report(ledger, cfg)
    assert "expectancy_usd: 3" in text
    assert (
        "expectancy_ex_top1_usd: 0.6666666666666666666666666667" in text
        or "expectancy_ex_top1_usd: 0.6666" in text
    )
    assert "expectancy_ex_top3_usd: -3" in text
    assert "max_drawdown_usd: 30" in text
    assert "live_trading: off" in text
    assert "win_rate: 0.75" in text


def test_whale_study_flags_a_thin_sample(tmp_path: Path) -> None:
    ledger, cfg = _ledger(tmp_path)
    ledger.insert_whale(
        (
            "2026-12-05T00:00:00Z",
            0,
            ledger.version,
            ledger.config_hash,
            "BTC",
            "2000000",
            "0",
            "100",
            "2000000",
            2,
            "100",
        )
    )
    ledger.insert_tick(
        ("2026-12-05T04:00:00Z", 4 * 3_600_000, ledger.version, ledger.config_hash, "BTC", "110")
    )
    text = render_report(ledger, cfg)
    assert "net_long: n=1" in text
    assert "too_thin" in text
    assert "mean_forward_return=0.1" in text
    assert "not a gate" in text


def test_status_counts_today(tmp_path: Path) -> None:
    ledger, cfg = _ledger(tmp_path)
    _close(ledger, 3, "2", 1)
    ledger.save_variant(
        (3, "10000", "2", "2026-12-05", "10000", "daily_loss", cfg.config_version, cfg.config_hash)
    )
    text = render_status(ledger, cfg, Path("no-kill"), "2026-12-05")
    assert "today_trades: 1" in text
    assert "realized_pnl_usd: 2" in text
    assert "halt: daily_loss" in text


def test_default_config_and_doctor(capsys) -> None:
    cfg = load_settings(ROOT / "config" / "default.yaml")
    assert cfg.taker_rate == Decimal("0.00045")
    assert cfg.leverages == (3,)
    assert cfg.maker_rate == Decimal("0.00015")
    assert cfg.xsmom_top_k == 2
    assert cfg.maker_allow_same_side_replace is False
    assert cfg.universe == (
        "BTC",
        "ETH",
        "SOL",
        "HYPE",
        "XRP",
        "kPEPE",
        "kBONK",
        "WIF",
        "POPCAT",
        "PENGU",
        "FARTCOIN",
        "PUMP",
    )
    assert cfg.liq_distance_multiple == Decimal(2)
    code = main(["--config", str(ROOT / "config" / "default.yaml"), "doctor"])
    assert code == 0
    out = capsys.readouterr().out
    assert "0.00045" in out
    assert "live_trading: off" in out
    assert "exchange" not in out


def test_config_rejects_a_mode_key(tmp_path: Path) -> None:
    text = (ROOT / "config" / "default.yaml").read_text(encoding="utf-8")
    path = tmp_path / "bad.yaml"
    path.write_text("mode: live\n" + text, encoding="utf-8")
    try:
        load_settings(path)
    except ValueError as exc:
        assert "paper-only" in str(exc)
    else:
        raise AssertionError("mode key was accepted")


def test_missing_config_exits_2() -> None:
    assert main(["--config", "no-such.yaml", "doctor"]) == 2


def test_config_flag_works_on_either_side_of_run() -> None:
    before = _parser().parse_args(["--config", "a.yaml", "run", "--mode", "paper"])
    after = _parser().parse_args(["run", "--mode", "paper", "--config", "a.yaml"])
    assert before.config == "a.yaml"
    assert after.config == "a.yaml"
    assert after.mode == "paper"
    assert after.ledger == "var/hlpaper.sqlite"


def test_doctor_accepts_config_after_the_command(capsys) -> None:
    code = main(["doctor", "--config", str(ROOT / "config" / "default.yaml")])
    assert code == 0
    out = capsys.readouterr().out
    assert "2026-12-11.1" in out
    assert "xsmom" in out
    assert "maker_3x" in out
    assert "HYPE" in out
    assert "XRP" in out


def test_unit_puts_config_before_run_and_restarts_always() -> None:
    text = (ROOT / "deploy" / "hlpaper.service").read_text(encoding="utf-8")
    assert "hlpaper-run/src-repo/hlpaper" in text
    assert "--config config/default.yaml run --mode paper" in text
    assert "Restart=always" in text
    assert "run --mode paper --config" not in text


def test_status_flags_precede_the_command(capsys, tmp_path: Path) -> None:
    code = main(
        [
            "--config",
            str(ROOT / "config" / "default.yaml"),
            "--ledger",
            str(tmp_path / "missing.sqlite"),
            "status",
        ]
    )
    assert code == 0
    assert "ledger: missing" in capsys.readouterr().out
