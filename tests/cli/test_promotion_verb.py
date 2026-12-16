"""``promotion demote`` prints the new stage or refuses an unknown strategy."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from pumpgrok.cli.codes import EXIT_OK
from pumpgrok.cli.promotion_verb import _promotion_verb
from pumpgrok.config.settings import Settings
from pumpgrok.ledger.store import LedgerStore
from pumpgrok.promotion.stages import Stage, StageRow, append_stage_row
from pumpgrok.replay.clock import FixtureClock, format_ts_utc

_START = 1_800_000_000.0


def _args(cmd: str, strategy: str = "s1") -> argparse.Namespace:
    return argparse.Namespace(cmd=cmd, strategy=strategy, by="human:operator")


def test_unknown_strategy_and_a_non_demote_command_exit_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = tmp_path / "ledger.sqlite"
    monkeypatch.setattr("pumpgrok.cli.promotion_verb.PAPER_LEDGER_PATH", ledger)
    settings = Settings(mode="paper")
    assert _promotion_verb(_args("status"), settings) == 1
    assert capsys.readouterr().out == ""

    code = _promotion_verb(_args("demote", "missing"), settings)
    captured = capsys.readouterr()
    assert code == 1
    assert "unknown strategy 'missing'" in captured.err
    assert ledger.is_file()


def test_demote_rolls_paper_back_one_stage_and_prints_the_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = tmp_path / "ledger.sqlite"
    monkeypatch.setattr("pumpgrok.cli.promotion_verb.PAPER_LEDGER_PATH", ledger)
    store = LedgerStore(str(ledger))
    try:
        store.set_meta("initial_equity_lamports", "10000000000")
        append_stage_row(
            store,
            StageRow(strategy_id="s1", stage=Stage.PAPER, version_id="v1", param_hash="a" * 64),
            by="gate:promotion",
            ts_utc=format_ts_utc(FixtureClock(start=_START).now()),
        )
    finally:
        store.close()

    code = _promotion_verb(_args("demote", "s1"), Settings(mode="paper"))
    captured = capsys.readouterr()
    assert code == EXIT_OK
    body = json.loads(captured.out)
    assert body == {"ok": True, "strategy": "s1", "stage": "BACKTEST", "by": "human:operator"}
