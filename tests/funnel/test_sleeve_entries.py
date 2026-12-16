"""Sleeve entries. S0 thresholds stay as packaged. These books are test copies."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from pumpgrok.funnel.config import Sleeve, load_funnel_config
from pumpgrok.funnel.judge import JudgeView
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import Judgement, Mark, TokenFacts
from pumpgrok.funnel.shadow_judge import ShadowAnswer, current_shadow, install_shadow
from pumpgrok.funnel.signals import NullSignal
from pumpgrok.funnel.sleeve_runner import advance_sleeves

_MINT = "A" * 40 + "pump"
_MINT_B = "B" * 40 + "pump"


class _Marks:
    def __init__(self, mark: Mark | None) -> None:
        self.mark_value = mark

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None:
        del mint, want_creator
        return self.mark_value


class _Names:
    def caller_count(self, mint: str) -> object:
        del mint
        return "not-a-count"

    def caller_names(self, mint: str) -> tuple[str, ...]:
        del mint
        return ("Kit", "Boat")


class _Router:
    def assess(self, mint: str, text: str) -> object:
        del mint
        if "skip" in text:
            return "nope"
        return ShadowAnswer(
            JudgeView(Decimal("0.2"), Decimal("0.3"), Decimal("0.4"), Decimal("0.8")),
            "story",
        )


def _facts(mint: str, **overrides: object) -> TokenFacts:
    base: dict[str, object] = {
        "mint": mint,
        "symbol": "TEST",
        "mint_revoked": True,
        "freeze_revoked": True,
        "lp_locked_pct": Decimal(100),
        "lp_kind": "amm",
        "top10_holder_pct": Decimal(10),
        "insider_network_pct": Decimal(0),
        "volume_m5_usd": Decimal(4000),
        "volume_h1_usd": Decimal(9000),
        "liquidity_usd": Decimal(20000),
        "price_usd": Decimal(1),
        "creator": "Creator",
        "creator_holder_pct": Decimal(1),
        "rugged": False,
        "danger_risks": (),
        "social_text": "hello",
    }
    base.update(overrides)
    return TokenFacts(**base)  # type: ignore[arg-type]


def _judgement(mint: str, *, passed: bool = True, **overrides: object) -> Judgement:
    return Judgement(_facts(mint, **overrides), passed, () if passed else ("no",), Decimal("0.1"))


def _cfg(tmp_path: Path, sleeve: Sleeve, **overrides: object):
    loaded = load_funnel_config()
    values: dict[str, object] = {
        "ledger_path": tmp_path / "funnel.sqlite",
        "kill_switch_file": tmp_path / "KILL",
        "sleeves": (sleeve,),
        "max_open_positions": 1,
    }
    values.update(overrides)
    return replace(loaded, **values)  # type: ignore[arg-type]


def _ledger(path: Path, version: str) -> Ledger:
    return Ledger(path, config_version=version)


@pytest.mark.asyncio
async def test_immediate_entry_opens_one_book_and_a_kill_opens_none(tmp_path: Path) -> None:
    sleeve = Sleeve("s1", "test-immediate", True, "immediate", "s1")
    cfg = _cfg(tmp_path, sleeve)
    ledger = _ledger(cfg.ledger_path, sleeve.config_version)
    passed = [_judgement(_MINT), _judgement(_MINT_B), _judgement("C" * 40, passed=False)]
    try:
        await advance_sleeves(
            _Marks(None),
            ledger,
            cfg,
            passed,
            [],
            ts="2026-01-02T00:00:00.000000Z",
            now_ms=1,
            kill=False,
            signal=NullSignal(),
        )
        open_mints = [pos.mint for pos in ledger.open_positions()]
        await advance_sleeves(
            _Marks(None),
            ledger,
            cfg,
            [_judgement(_MINT_B)],
            [],
            ts="2026-01-02T00:00:00.000000Z",
            now_ms=2,
            kill=True,
            signal=NullSignal(),
        )
    finally:
        ledger.close()
    assert open_mints == [_MINT]


@pytest.mark.asyncio
async def test_pullback_enters_on_a_dip_and_skips_a_blind_price(tmp_path: Path) -> None:
    sleeve = Sleeve("s2", "test-pullback", True, "pullback", "s1")
    cfg = _cfg(tmp_path, sleeve, max_open_positions=4)
    ledger = _ledger(cfg.ledger_path, sleeve.config_version)
    mark = Mark(Decimal("0.70"), Decimal(20000), None, None)
    try:
        await advance_sleeves(
            _Marks(mark),
            ledger,
            cfg,
            [_judgement(_MINT), _judgement(_MINT_B, price_usd=None, liquidity_usd=None)],
            [],
            ts="2026-01-02T00:00:00.000000Z",
            now_ms=10_000,
            kill=False,
            signal=NullSignal(),
        )
        await advance_sleeves(
            _Marks(mark),
            ledger,
            cfg,
            [_judgement(_MINT)],
            ledger.open_positions(),
            ts="2026-01-02T00:00:01.000000Z",
            now_ms=11_000,
            kill=False,
            signal=NullSignal(),
        )
        watches = list(
            ledger._conn().execute(
                "SELECT mint, status, reason FROM pullback_watches ORDER BY mint"
            )
        )
        opened = [pos.mint for pos in ledger.open_positions()]
    finally:
        ledger.close()
    assert opened == [_MINT]
    assert [(row["mint"], row["status"], row["reason"]) for row in watches] == [
        (_MINT, "entered", "pullback")
    ]


@pytest.mark.asyncio
async def test_shadow_logs_the_judge_and_a_bad_assess_is_blank(tmp_path: Path) -> None:
    sleeve = Sleeve("s3", "test-shadow", True, "shadow", "none")
    cfg = _cfg(tmp_path, sleeve)
    ledger = _ledger(cfg.ledger_path, sleeve.config_version)
    previous = current_shadow()
    install_shadow(_Router())
    try:
        await advance_sleeves(
            _Marks(None),
            ledger,
            cfg,
            [_judgement(_MINT), _judgement(_MINT_B, social_text="skip this")],
            [],
            ts="2026-01-02T00:00:00.000000Z",
            now_ms=1,
            kill=False,
            signal=_Names(),  # type: ignore[arg-type]
        )
        rows = [
            (row["mint"], row["judge_take"], row["narrative_text"], row["caller_hits"])
            for row in ledger._conn().execute(
                "SELECT mint, judge_take, narrative_text, caller_hits "
                "FROM ct_features ORDER BY mint"
            )
        ]
        assert ledger.open_positions() == []
    finally:
        install_shadow(previous)
        ledger.close()
    assert rows == [
        (_MINT, "0.8", "story", "Kit Boat"),
        (_MINT_B, "", "", "Kit Boat"),
    ]


@pytest.mark.asyncio
async def test_ct_gate_and_tiebreak_follow_the_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gated = Sleeve("s4", "test-gated", True, "ct_gated", "s1")
    cfg = _cfg(tmp_path, gated, max_open_positions=4)
    ledger = _ledger(cfg.ledger_path, gated.config_version)
    try:
        await advance_sleeves(
            _Marks(None),
            ledger,
            cfg,
            [_judgement(_MINT)],
            [],
            ts="2026-01-02T00:00:00.000000Z",
            now_ms=1,
            kill=False,
            signal=_Names(),  # type: ignore[arg-type]
        )
        assert list(ledger._conn().execute("SELECT mint FROM pullback_watches")) == []
        monkeypatch.setenv("PUMPGROK_GROK__API_KEY", "present")
        await advance_sleeves(
            _Marks(None),
            ledger,
            cfg,
            [_judgement(_MINT)],
            [],
            ts="2026-01-02T00:00:01.000000Z",
            now_ms=2,
            kill=False,
            signal=_Names(),  # type: ignore[arg-type]
        )
        assert list(ledger._conn().execute("SELECT mint FROM pullback_watches")) == []

        tie = Sleeve("s5", "test-tie", True, "smart_tiebreak", "s1")
        tie_cfg = _cfg(tmp_path, tie, smart_weight_cap=Decimal("0.5"), max_open_positions=4)
        ledger.add_signal_call(
            caller="Kit",
            mint=_MINT,
            ts="2026-01-02T00:00:00.000000Z",
            epoch_ms=1,
            configured_weight=Decimal("0.1"),
        )
        ledger._conn().execute("UPDATE signal_calls SET return_from_call = '0.25'")
        ledger._conn().commit()
        await advance_sleeves(
            _Marks(None),
            ledger,
            tie_cfg,
            [_judgement(_MINT)],
            [],
            ts="2026-01-02T00:00:02.000000Z",
            now_ms=3,
            kill=False,
            signal=NullSignal(),
        )
        notes = [str(row["note"]) for row in ledger._conn().execute("SELECT note FROM notes")]
        opened = [pos.mint for pos in ledger.open_positions()]
    finally:
        ledger.close()
    assert notes == ["s5_tiebreak 0.25"]
    assert opened == [_MINT]


@pytest.mark.asyncio
async def test_a_closed_ledger_and_a_blind_watch_do_not_escape(tmp_path: Path) -> None:
    sleeve = Sleeve("s2", "test-pullback", True, "pullback", "s1")
    cfg = _cfg(tmp_path, sleeve)
    ledger = _ledger(cfg.ledger_path, sleeve.config_version)
    ledger.add_watch(
        mint=_MINT,
        config_version=sleeve.config_version,
        started_ms=1,
        high=Decimal(1),
        liquidity=Decimal(10),
        snapshot="{}",
    )
    ledger._conn().execute("UPDATE pullback_watches SET high_price = ''")
    ledger._conn().commit()
    try:
        await advance_sleeves(
            _Marks(Mark(Decimal("0.8"), Decimal(10), None, None)),
            ledger,
            cfg,
            [],
            [],
            ts="2026-01-02T00:00:00.000000Z",
            now_ms=2,
            kill=False,
            signal=NullSignal(),
        )
        reason = ledger._conn().execute("SELECT reason FROM pullback_watches").fetchone()
        assert reason is not None
        assert reason["reason"] == "blind"
        ledger.close()
        await advance_sleeves(
            _Marks(None),
            ledger,
            cfg,
            [_judgement(_MINT)],
            [],
            ts="2026-01-02T00:00:00.000000Z",
            now_ms=3,
            kill=False,
            signal=NullSignal(),
        )
    finally:
        if ledger._db is not None:
            ledger.close()
