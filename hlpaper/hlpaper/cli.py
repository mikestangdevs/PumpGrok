"""Command line. `--mode live` exits 3 and does not open a socket."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from .config import Settings, load_settings
from .engine import boot, run_loop
from .ledger import Ledger
from .macro import status_lines
from .net import PublicClient
from .report import doctor_text, render_report, render_status


def cli() -> None:
    sys.exit(main())


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    mode = str(getattr(args, "mode", "paper"))
    if args.command == "run" and mode.lower() != "paper":
        sys.stderr.write(
            "hlpaper: refusing --mode live. Paper fills only; there is no order path.\n"
        )
        return 3
    try:
        cfg = load_settings(Path(args.config))
    except (OSError, ValueError, TypeError) as exc:
        sys.stderr.write(f"hlpaper: config: {exc}\n")
        return 2
    if args.command == "doctor":
        sys.stdout.write(doctor_text(cfg, Path(args.kill_file)))
        return 0
    if args.command == "report":
        return _report(cfg, Path(args.ledger))
    if args.command == "status":
        sys.stdout.write(_status_text(cfg, Path(args.ledger), Path(args.kill_file)))
        return 0
    if args.command == "run":
        return _run(cfg, args)
    sys.stderr.write("hlpaper: unknown command\n")
    return 2


_GLOBAL_FLAGS = (
    ("--config", "config/default.yaml"),
    ("--ledger", "var/hlpaper.sqlite"),
    ("--kill-file", "var/KILL"),
    ("--log-file", "var/hlpaper.log"),
    ("--pid-file", "var/hlpaper.pid"),
)


def _add_globals(parser: argparse.ArgumentParser, *, suppress: bool) -> None:
    """Register process flags. Subparsers suppress defaults so a leading flag survives."""
    for flag, default in _GLOBAL_FLAGS:
        parser.add_argument(flag, default=argparse.SUPPRESS if suppress else default)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hlpaper")
    _add_globals(parser, suppress=False)
    sub = parser.add_subparsers(dest="command", required=True)
    child = argparse.ArgumentParser(add_help=False)
    _add_globals(child, suppress=True)
    run = sub.add_parser("run", parents=[child])
    run.add_argument("--mode", default="paper")
    run.add_argument("--duration", type=int, default=0)
    for name in ("report", "status", "doctor"):
        sub.add_parser(name, parents=[child])
    return parser


def _report(cfg: Settings, path: Path) -> int:
    if not path.exists():
        sys.stderr.write("hlpaper: ledger is missing\n")
        return 2
    ledger = Ledger(path, cfg.config_version, cfg.config_hash)
    try:
        sys.stdout.write(render_report(ledger, cfg))
    finally:
        ledger.close()
    return 0


def _status_text(cfg: Settings, path: Path, kill_file: Path) -> str:
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    if not path.exists():
        macro = "\n".join(status_lines(cfg.macro_events, datetime.now(UTC)))
        return (
            f"ledger: missing\ntoday: {today}\ntoday_trades: 0\nhalt: clear\n"
            "cross_book_net_exposure:\n  net_usd: 0\n  gross_long_usd: 0\n  gross_short_usd: 0\n"
            f"{macro}\nlive_trading: off\n"
        )
    ledger = Ledger(path, cfg.config_version, cfg.config_hash)
    try:
        return render_status(ledger, cfg, kill_file, today)
    finally:
        ledger.close()


def _run(cfg: Settings, args: argparse.Namespace) -> int:
    _configure_log(Path(args.log_file))
    ledger = Ledger(Path(args.ledger), cfg.config_version, cfg.config_hash)
    source = PublicClient(float(cfg.info_timeout_seconds), float(cfg.request_gap_seconds))
    app = boot(cfg, source, ledger, Path(args.kill_file))
    stop = _Stop()
    _install_signals(stop)
    pid = Path(args.pid_file)
    _write_pid(pid)
    try:
        run_loop(app, int(args.duration), stop.is_set)
        sys.stdout.write(render_report(ledger, cfg))
    finally:
        ledger.close()
        _clear_pid(pid)
    return 0


class _Stop:
    def __init__(self) -> None:
        self.flag = False

    def set(self, *_args: object) -> None:
        self.flag = True

    def is_set(self) -> bool:
        return self.flag


def _install_signals(stop: _Stop) -> None:
    signal.signal(signal.SIGTERM, stop.set)
    signal.signal(signal.SIGINT, stop.set)


def _write_pid(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(os.getpid()), encoding="utf-8")


def _clear_pid(path: Path) -> None:
    if path.is_file() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
        path.unlink()


def _configure_log(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("hlpaper")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    formatter.converter = time.gmtime  # type: ignore[assignment]
    file_handler = logging.FileHandler(path)
    stream = logging.StreamHandler(sys.stderr)
    file_handler.setFormatter(formatter)
    stream.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(stream)
    logger.propagate = False
