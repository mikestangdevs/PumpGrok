"""Commands: run, report, status, replay. Non-paper mode exits 3."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from pathlib import Path

from oishadow.book import run_once
from oishadow.config import REPO_ROOT, Settings, load_settings
from oishadow.feed import channel_page
from oishadow.hl import PublicInfo
from oishadow.http import DataError
from oishadow.parse import alerts_from_csv
from oishadow.report import render_report, render_status
from oishadow.store import Store

log = logging.getLogger("oishadow")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "run" and str(args.mode) != "paper":
        sys.stderr.write(
            "oishadow: refusing non-paper mode. Paper log only; there is no order path.\n"
        )
        return 3
    try:
        cfg = load_settings(args.config)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"oishadow: config: {exc}\n")
        return 2
    db_path = _db_path(cfg, args)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command == "replay":
        return _replay(cfg, db_path, Path(args.csv))
    if args.command == "report":
        return _print_report(cfg, db_path)
    if args.command == "status":
        return _print_status(cfg, db_path)
    if args.command == "run":
        return _run(cfg, db_path, once=bool(args.once))
    sys.stderr.write("oishadow: unknown command\n")
    return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oishadow")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--mode", default="paper")
    run.add_argument("--once", action="store_true")
    sub.add_parser("report")
    sub.add_parser("status")
    replay = sub.add_parser("replay")
    replay.add_argument("--csv", type=Path, required=True)
    return parser


def _db_path(cfg: Settings, args: argparse.Namespace) -> Path:
    raw = getattr(args, "db", None)
    command = str(getattr(args, "command", ""))
    if raw is None and command == "replay":
        return REPO_ROOT / "oishadow" / "var" / "oishadow-replay.sqlite"
    if raw is None:
        return cfg.db_path
    chosen = raw if isinstance(raw, Path) else Path(str(raw))
    if chosen.is_absolute():
        return chosen
    return REPO_ROOT / chosen


def _print_report(cfg: Settings, db_path: Path) -> int:
    store = Store(db_path)
    try:
        sys.stdout.write(render_report(store, cfg))
    finally:
        store.close()
    return 0


def _print_status(cfg: Settings, db_path: Path) -> int:
    store = Store(db_path)
    try:
        sys.stdout.write(render_status(store, cfg))
    finally:
        store.close()
    return 0


def _replay(cfg: Settings, db_path: Path, csv_path: Path) -> int:
    if not csv_path.is_file():
        sys.stderr.write(f"oishadow: csv not found: {csv_path}\n")
        return 2
    store = Store(db_path)
    try:
        rows = alerts_from_csv(csv_path)
        inserted = store.insert_alerts(rows, cfg.config_version)
        log.info("csv_rows=%s inserted=%s", len(rows), inserted)
        client = PublicInfo(cfg.info_timeout_seconds, cfg.request_gap_seconds)
        run_once(store, cfg, now_ms=int(time.time() * 1000), market=client)
        sys.stdout.write(render_report(store, cfg))
    except DataError as exc:
        sys.stderr.write(f"oishadow: replay failed: {exc}\n")
        return 1
    finally:
        store.close()
    return 0


def _run(cfg: Settings, db_path: Path, *, once: bool) -> int:
    store = Store(db_path)
    client = PublicInfo(cfg.info_timeout_seconds, cfg.request_gap_seconds)
    stop = {"flag": False}

    def _stop(_signum: int, _frame: object) -> None:
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    try:
        while not stop["flag"]:
            try:
                run_once(
                    store,
                    cfg,
                    now_ms=int(time.time() * 1000),
                    fetch_page=lambda before: channel_page(cfg, before),
                    market=client,
                )
            except DataError as exc:
                log.warning("cycle failed: %s", exc)
            if once or stop["flag"]:
                break
            _wait(cfg.poll_seconds, stop)
    finally:
        store.close()
    return 0


def _wait(seconds: int, stop: dict[str, bool]) -> None:
    slept = 0.0
    while slept < seconds and not stop["flag"]:
        step = min(1.0, seconds - slept)
        time.sleep(step)
        slept += step
