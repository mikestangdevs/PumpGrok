"""Live public feed. HTTP is scripted. No socket and no key."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from pumpgrok.funnel.config import load_funnel_config
from pumpgrok.funnel.feed import (
    LiveFeed,
    _accounts,
    _pair_present,
    _quote_sol,
    _supply_burned,
    _ticket_atoms,
)
from pumpgrok.funnel.http_json import HttpResult
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.models import TokenFacts

_MINT = "95s8VkhKGH5QWiPZswDuhTXWvmZZNoRZvzVjtgUrfAe5"
_PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"


class _Clock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self._now = now
        self.slept: list[float] = []

    def now(self) -> float:
        return self._now

    def monotonic(self) -> float:
        return self._now

    def utc_iso(self) -> str:
        return "2026-01-01T00:00:00.000000Z"

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self._now += seconds

    def advance(self, seconds: float) -> None:
        self._now += seconds

    @asynccontextmanager
    async def timeout(self, seconds: float) -> Iterator[None]:
        del seconds
        yield


class _Script:
    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self._responses = list(responses)
        self.posts: list[object] = []

    async def get(self, url: str) -> httpx.Response:
        del url
        return self._next()

    async def post(self, url: str, json: object = None) -> httpx.Response:
        del url
        self.posts.append(json)
        return self._next()

    def _next(self) -> httpx.Response:
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def aclose(self) -> None:
        return None


def _response(status: int, body: object | None = None, **headers: str) -> httpx.Response:
    text = "" if body is None else json.dumps(body)
    return httpx.Response(status, text=text, headers=headers)


def _rpc(value: object) -> httpx.Response:
    return _response(200, {"jsonrpc": "2.0", "id": 1, "result": {"value": value}})


def _pool_account() -> httpx.Response:
    raw = bytearray(211)
    raw[107:139] = b"\x02" + b"\x00" * 31
    raw[171:203] = b"\x03" + b"\x00" * 31
    encoded = base64.b64encode(bytes(raw)).decode("ascii")
    return _rpc({"data": [encoded, "base64"]})


def _dex(mint: str) -> dict[str, object]:
    return {
        "pairs": [
            {
                "chainId": "solana",
                "baseToken": {"address": mint},
                "priceUsd": "0.001",
                "liquidity": {"usd": 20000},
                "volume": {"m5": 4000, "h1": 9000},
            }
        ]
    }


def _facts() -> TokenFacts:
    return TokenFacts(
        mint=_MINT,
        symbol="TEST",
        mint_revoked=True,
        freeze_revoked=True,
        lp_locked_pct=Decimal(100),
        lp_kind="amm",
        top10_holder_pct=Decimal(10),
        insider_network_pct=Decimal(0),
        volume_m5_usd=Decimal(4000),
        volume_h1_usd=Decimal(9000),
        liquidity_usd=Decimal(20000),
        price_usd=Decimal("0.001"),
        creator="Creator",
        creator_holder_pct=Decimal(1),
        rugged=False,
        danger_risks=(),
        decimals=6,
    )


def _open(
    tmp_path: Path, responses: list[httpx.Response | Exception]
) -> tuple[LiveFeed, Ledger, _Clock]:
    cfg = replace(
        load_funnel_config(),
        ledger_path=tmp_path / "funnel.sqlite",
        kill_switch_file=tmp_path / "KILL",
    )
    clock = _Clock()
    ledger = Ledger(cfg.ledger_path, config_version=cfg.config_version)
    feed = LiveFeed(cfg, clock, ledger)
    feed._original = feed._http._client  # type: ignore[attr-defined]
    feed._http._client = _Script(responses)  # type: ignore[assignment]
    return feed, ledger, clock


async def _close(feed: LiveFeed, ledger: Ledger) -> None:
    original = getattr(feed, "_original", None)
    if original is not None:
        await original.aclose()
    await feed.aclose()
    ledger.close()


@pytest.mark.asyncio
async def test_migration_schedule_and_status_do_not_open_a_socket(tmp_path: Path) -> None:
    feed, ledger, clock = _open(tmp_path, [])
    try:
        assert feed.status() == "pumpportal_connecting"
        feed._book.note(_MINT, int(clock.now() * 1000))
        assert await feed.poll_mints() == []
        clock.advance(feed._cfg.min_age_seconds)
        assert await feed.poll_mints() == [_MINT]
        assert feed.migration_ms(_MINT) == int((clock.now() - feed._cfg.min_age_seconds) * 1000)
        assert feed.eval_slot(_MINT) == feed._cfg.min_age_seconds
        assert feed.graduations_per_hour() == 1
        assert feed.bump_migration_try(_MINT) == 1
        feed.hold_migration(_MINT, int(clock.now() * 1000) + 60_000)
        assert await feed.poll_mints() == []
        feed.ack_migration(_MINT)
        feed.finish_migration(_MINT)
        assert feed.eval_slot(_MINT) is None
    finally:
        await _close(feed, ledger)


@pytest.mark.asyncio
async def test_ghost_retry_and_missing_reports_are_visible_to_the_caller(tmp_path: Path) -> None:
    feed, ledger, clock = _open(
        tmp_path,
        [
            _rpc(None),
            _response(500),
            _response(500),
            _response(500),
            _response(500),
            _response(500),
            _response(404),
            _response(500),
            _response(400),
            _response(400),
        ],
    )
    try:
        ghost = await feed.load_checked(_MINT)
        assert ghost.ghost is True
        assert ghost.reason == "migrate_ghost"
        assert ghost.facts is None

        burned = await feed.load_checked(_MINT)
        assert burned.retryable is True
        assert burned.reason == "fetch_5xx"
        assert clock.slept[-2:] == [1.0, 2.0]

        missing = await feed.load_checked(_MINT)
        assert missing.reason == "fetch_404"
        assert missing.retryable is False

        empty = await feed.load_checked(_MINT)
        assert empty.facts is None
        assert empty.reason == "fetch_failed"
        assert empty.ghost is False
    finally:
        await _close(feed, ledger)


@pytest.mark.asyncio
async def test_a_burned_pool_and_quote_are_attached_to_the_facts(tmp_path: Path) -> None:
    feed, ledger, _clock = _open(
        tmp_path,
        [
            httpx.ConnectError("down"),
            _pool_account(),
            _rpc({"amount": "0", "decimals": 9}),
            _rpc({"amount": "1000000000", "decimals": 9}),
            _response(200, {"token": {"supply": 1}}),
            _response(200, _dex(_MINT)),
        ],
    )
    try:
        outcome = await feed.load_checked(_MINT)
    finally:
        await _close(feed, ledger)

    assert outcome.facts is not None
    assert outcome.retryable is False
    assert outcome.facts.price_usd == Decimal("0.001")
    assert outcome.facts.onchain_lp_burned is True
    assert outcome.facts.onchain_quote_sol == Decimal(1)


@pytest.mark.asyncio
async def test_marks_quotes_and_market_changes_use_the_scripted_client(tmp_path: Path) -> None:
    markets = [
        {"id": "bitcoin", "price_change_percentage_1h_in_currency": 1.5},
        {"id": "solana", "price_change_percentage_1h_in_currency": -0.5},
    ]
    quote = {
        "routePlan": [{}],
        "outAmount": "1000",
        "inAmount": "5",
        "priceImpactPct": "0.01",
    }
    feed, ledger, clock = _open(
        tmp_path,
        [
            _response(200, markets),
            _response(200, _dex(_MINT)),
            _response(200, {"price": 0.002, "rugged": False}),
            _response(500),
            _response(200, quote),
            _response(200, markets),
        ],
    )
    try:
        first = await feed.market_changes()
        cached = await feed.market_changes()
        marked = await feed.mark(_MINT, want_creator=True)
        blind = await feed.mark(_MINT, want_creator=False)
        no_size = await feed.sell_quote(replace(_facts(), price_usd=None, decimals=None))
        quoted = await feed.sell_quote(_facts(), amount_atoms=5)
        clock.advance(301)
        refreshed = await feed.market_changes()
    finally:
        rates = list(ledger._conn().execute("SELECT host, status FROM rate_limits"))
        await _close(feed, ledger)

    assert first == (Decimal("1.5"), Decimal("-0.5"))
    assert cached == first
    assert refreshed == first
    assert marked is not None and marked.price_usd == Decimal("0.001")
    assert marked.pair_present is True
    assert blind is not None and blind.dex_status == 500 and blind.pair_present is None
    assert no_size.status == "error"
    assert quoted.status == "ok"
    assert quoted.implied_slip_bps == Decimal(100)
    assert rates


@pytest.mark.asyncio
async def test_rugcheck_pressure_is_written_as_a_note(tmp_path: Path) -> None:
    feed, ledger, _clock = _open(tmp_path, [])
    try:
        host = "api.rugcheck.xyz"
        feed._rate(host, 429, "10", "0", "2")
        feed._rate(host, 200, "10", "2", "")
        feed._rate(host, 200, "10", "9", "")
        feed._rate("api.dexscreener.com", 429, "", "", "")
        notes = [str(row["note"]) for row in ledger._conn().execute("SELECT note FROM notes")]
    finally:
        await _close(feed, ledger)
    assert notes == ["alert rugcheck_429 remaining=0", "alert rugcheck_remaining 2"]


@pytest.mark.asyncio
async def test_a_portal_gap_is_logged_and_a_closed_ledger_does_not_schedule(
    tmp_path: Path,
) -> None:
    feed, ledger, _clock = _open(tmp_path, [_response(200, {"result": []})])
    try:
        feed._on_gap(1_000, 5_000, "disconnect\nline")
        pending = list(feed._gaps)
        assert len(pending) == 1
        await pending[0]
        gaps = list(ledger._conn().execute("SELECT reason, duration_ms FROM ws_gaps"))
        assert gaps[0]["reason"] == "disconnect?line"
        assert int(gaps[0]["duration_ms"]) == 4_000
    finally:
        await _close(feed, ledger)

    feed._on_gap(1_000, 2_000, "late")
    assert feed._gaps == set()


@pytest.mark.asyncio
async def test_chain_quote_and_pair_edges(tmp_path: Path) -> None:
    feed, ledger, _clock = _open(
        tmp_path,
        [
            _response(404),
            _response(200, []),
            _response(200, {"result": []}),
            _rpc({"data": "nope"}),
            _response(200, {}),
            _response(200, {"pairs": []}),
            _rpc({"data": ["!!!", "base64"]}),
            _response(200, {}),
            _response(200, "not-a-pair-list"),
            _pool_account(),
            _rpc({"amount": 0, "decimals": 9}),
            _rpc({"amount": "5", "decimals": True}),
            _response(200, {}),
            _response(200, {"pairs": []}),
            _response(200, [{"baseToken": {"address": _MINT}}]),
            _response(
                200,
                {
                    "routePlan": [{}],
                    "outAmount": "10",
                    "inAmount": "1",
                    "priceImpactPct": "0",
                },
            ),
        ],
    )
    try:
        missing = await feed.load("not-a-mint")
        ghost_list = await feed.load_checked(_MINT)
        ghost_result = await feed.load_checked(_MINT)
        present = await feed.load_checked(_MINT)
        bad_pool = await feed.load_checked(_MINT)
        burned = await feed.load_checked(_MINT)
        listed = await feed.mark(_MINT, want_creator=False)
        tiny = await feed.sell_quote(replace(_facts(), price_usd=Decimal(0), decimals=0))
        quoted = await feed.sell_quote(_facts())

        async def _hang() -> None:
            await asyncio.sleep(30)

        task = asyncio.create_task(_hang())
        feed._gaps.add(task)
        await feed.aclose()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await _close(feed, ledger)

    assert missing is None
    assert ghost_list.ghost is True
    assert ghost_result.ghost is True
    assert present.facts is not None and present.facts.onchain_lp_burned is None
    assert bad_pool.facts is not None and bad_pool.facts.onchain_quote_sol is None
    assert burned.facts is not None
    assert burned.facts.onchain_lp_burned is None
    assert listed is not None and listed.pair_present is True
    assert tiny.status == "error"
    assert quoted.status == "ok"


def test_parser_edges_for_accounts_pairs_and_ticket_size() -> None:
    assert _accounts([1]) is None
    assert _accounts({"data": ["abc", "base64"]}) is None
    assert _supply_burned({"result": 1}) is None
    assert _quote_sol({"result": {"value": 1}}) is None
    assert _pair_present(HttpResult(500, None)) is None
    assert _pair_present(HttpResult(200, [object()])) is True
    assert _pair_present(HttpResult(200, {"pairs": []})) is False
    assert _pair_present(HttpResult(200, "text")) is False
    huge = replace(_facts(), price_usd=Decimal("1000000000000"), decimals=0)
    assert _ticket_atoms(huge, Decimal(25)) is None
    assert _ticket_atoms(_facts(), Decimal(25)) is not None


@pytest.mark.asyncio
async def test_start_arms_the_portal_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    feed, ledger, _clock = _open(tmp_path, [])

    def _connect(*_args: object, **_kwargs: object) -> None:
        feed._portal._stop = True
        raise ConnectionError("down")

    monkeypatch.setattr("pumpgrok.funnel.portal_stream.connect", _connect)
    try:
        await feed.start()
        assert feed._portal._task is not None
    finally:
        await _close(feed, ledger)


def test_a_gap_without_a_running_loop_does_not_leave_a_backfill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed, ledger, _clock = _open(tmp_path, [])

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("no running loop")

    monkeypatch.setattr(asyncio, "create_task", _refuse)
    monkeypatch.setattr(feed, "_backfill_gap", lambda *_args, **_kwargs: None)
    try:
        feed._on_gap(1_000, 2_000, "offline")
        assert feed._gaps == set()
        gaps = list(ledger._conn().execute("SELECT reason FROM ws_gaps"))
        assert gaps[0]["reason"] == "offline"
    finally:
        asyncio.run(feed._original.aclose())
        ledger.close()
