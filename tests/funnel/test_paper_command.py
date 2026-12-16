"""Paper funnel CLI. Live mode is refused. A report reads the blotter."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

import pytest

from pumpgrok.cli.codes import EXIT_CONFIG, EXIT_LIVE, EXIT_OK
from pumpgrok.funnel import command as command_mod
from pumpgrok.funnel.command import paper_funnel_command
from pumpgrok.funnel.config import load_funnel_config


class _Settings:
    def __init__(self, mode: str) -> None:
        self.effective_mode = mode


def _args(cmd: str, **extra: object) -> argparse.Namespace:
    values = {"cmd": cmd, "config": None, "day": None, "mode": "paper", "minutes": 1}
    values.update(extra)
    return argparse.Namespace(**values)


def test_session_refuses_live_from_the_flag_or_the_effective_mode(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = paper_funnel_command(_args("session", mode="live"), _Settings("paper"))
    assert code == EXIT_LIVE
    assert "does not run in live mode" in capsys.readouterr().err

    code = paper_funnel_command(_args("session"), _Settings("live"))
    assert code == EXIT_LIVE
    assert "does not run in live mode" in capsys.readouterr().err


def test_missing_config_is_a_config_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = tmp_path / "missing.toml"
    code = paper_funnel_command(_args("report", config=missing), _Settings("paper"))
    assert code == EXIT_CONFIG
    assert "config error" in capsys.readouterr().err


def test_report_rejects_a_bad_day_and_prints_an_empty_ledger(
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad = paper_funnel_command(_args("report", day="yesterday"), _Settings("paper"))
    assert bad == EXIT_CONFIG
    assert "--day must be YYYY-MM-DD" in capsys.readouterr().err

    good = paper_funnel_command(_args("report", day="2026-01-01"), _Settings("paper"))
    captured = capsys.readouterr()
    assert good == EXIT_OK
    assert "paper funnel ledger" in captured.out


def test_session_prints_the_report_and_survives_optional_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _load(path: object = None) -> object:
        cfg = load_funnel_config(path)  # type: ignore[arg-type]
        return replace(
            cfg,
            ledger_path=tmp_path / "funnel.sqlite",
            kill_switch_file=tmp_path / "KILL",
        )

    async def _quiet(*_args: object, **_kwargs: object) -> None:
        return None

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("optional hook down")

    monkeypatch.setattr(command_mod, "load_funnel_config", _load)
    monkeypatch.setattr(command_mod, "run_session", _quiet)
    monkeypatch.setattr(command_mod, "arm_shadow", _boom)
    monkeypatch.setattr(command_mod, "arm_telegram", _boom)

    code = paper_funnel_command(_args("session", minutes=1), _Settings("paper"))
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "PumpGrok paper funnel" in captured.out
    assert "funnel.sqlite" in captured.out
    assert (tmp_path / "funnel.sqlite").is_file()


def test_session_stops_cleanly_on_keyboard_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _load(path: object = None) -> object:
        cfg = load_funnel_config(path)  # type: ignore[arg-type]
        return replace(
            cfg,
            ledger_path=tmp_path / "funnel.sqlite",
            kill_switch_file=tmp_path / "KILL",
            judge_shadow=False,
        )

    async def _stop(*_args: object, **_kwargs: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(command_mod, "load_funnel_config", _load)
    monkeypatch.setattr(command_mod, "run_session", _stop)

    code = paper_funnel_command(_args("session"), _Settings("paper"))
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "paper session stopped" in captured.err
    assert "PumpGrok paper funnel" in captured.out
