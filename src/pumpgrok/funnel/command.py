"""CLI entry for ``paper session`` and ``paper report``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys

from pumpgrok.cli.codes import EXIT_CONFIG, EXIT_LIVE, EXIT_OK
from pumpgrok.cli.errors import _say
from pumpgrok.config.settings import Settings
from pumpgrok.funnel.config import FunnelConfig, FunnelConfigError, load_funnel_config
from pumpgrok.funnel.feed import LiveFeed
from pumpgrok.funnel.judge import PaperJudge, install_judge
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.report import render_report
from pumpgrok.funnel.session import run_session
from pumpgrok.funnel.shadow_judge import arm_shadow
from pumpgrok.funnel.signals import ConfigSignal, install_signal_source
from pumpgrok.funnel.smart_wallets import SmartWalletBook, install_wallet_book
from pumpgrok.funnel.telegram_calls import arm_telegram
from pumpgrok.replay.clock import WallClock

__all__ = ["paper_funnel_command"]

log = logging.getLogger("pumpgrok.funnel")

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def paper_funnel_command(args: argparse.Namespace, settings: Settings) -> int:
    """Run the unattended paper session, or print the blotter report."""
    if args.cmd == "session" and _refuses_live(args, settings):
        _say(sys.stderr, "refused: paper funnel session does not run in live mode")
        return EXIT_LIVE
    try:
        cfg = load_funnel_config(args.config)
    except FunnelConfigError as exc:
        _say(sys.stderr, f"config error: {exc}")
        return EXIT_CONFIG
    if args.cmd == "report":
        return _report(args, cfg)
    return _session(args, cfg)


def _report(args: argparse.Namespace, cfg: FunnelConfig) -> int:
    day = args.day
    if day is not None and _DAY.fullmatch(str(day)) is None:
        _say(sys.stderr, "usage error: --day must be YYYY-MM-DD")
        return EXIT_CONFIG
    _say(sys.stdout, render_report(cfg, day=None if day is None else str(day)).rstrip("\n"))
    return EXIT_OK


def _session(args: argparse.Namespace, cfg: FunnelConfig) -> int:
    clock = WallClock()
    ledger = Ledger(
        cfg.ledger_path,
        config_version=cfg.config_version,
        count_versions=cfg.count_versions,
    )
    feed = LiveFeed(cfg, clock, ledger)
    signal = ConfigSignal(cfg.callers)
    install_signal_source(signal)
    install_wallet_book(
        SmartWalletBook(
            cfg.smart_wallets,
            per_wallet=cfg.smart_weight_per_wallet,
            cap=cfg.smart_weight_cap,
        )
    )
    install_judge(PaperJudge())
    _arm_optional(cfg)
    try:
        asyncio.run(
            run_session(
                feed,
                ledger,
                cfg,
                clock=clock,
                signal=signal,
                minutes=int(args.minutes),
            )
        )
    except KeyboardInterrupt:
        _say(sys.stderr, "paper session stopped")
    finally:
        ledger.close()
    _say(sys.stdout, render_report(cfg).rstrip("\n"))
    return EXIT_OK


def _arm_optional(cfg: FunnelConfig) -> None:
    """Shadow judge and Telegram stay optional. A failure does not stop paper mode."""
    if cfg.judge_shadow:
        try:
            arm_shadow(cfg.judge_base_url, cfg.judge_provider, WallClock())
        except Exception as exc:
            log.info("shadow judge not armed error=%s", type(exc).__name__)
    try:
        arm_telegram()
    except Exception as exc:
        log.info("telegram listener not armed error=%s", type(exc).__name__)


def _refuses_live(args: argparse.Namespace, settings: Settings) -> bool:
    if getattr(args, "mode", None) == "live":
        return True
    return settings.effective_mode == "live"
