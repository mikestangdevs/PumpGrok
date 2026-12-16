"""Public JSON client and mint queues. No network and no wallet."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import asynccontextmanager
from decimal import Decimal

import httpx
import pytest

from pumpgrok.funnel.http_json import MintQueues, PublicJson

_MINT_A = "1" * 32
_MINT_B = "2" * 32
_MINT_C = "3" * 32


class _Clock:
    def __init__(self) -> None:
        self.mono = 10.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.mono

    def monotonic(self) -> float:
        return self.mono

    def utc_iso(self) -> str:
        return "2026-01-01T00:00:10.000000Z"

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.mono += seconds

    @asynccontextmanager
    async def timeout(self, seconds: float) -> Iterator[None]:
        del seconds
        yield


class _Script:
    def __init__(self, responses: list[httpx.Response | Exception]) -> None:
        self._responses = list(responses)
        self.gets: list[str] = []
        self.posts: list[tuple[str, object]] = []

    async def get(self, url: str) -> httpx.Response:
        self.gets.append(url)
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def post(self, url: str, json: object = None) -> httpx.Response:
        self.posts.append((url, json))
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def aclose(self) -> None:
        return None


def _client(
    clock: _Clock, responses: list[httpx.Response | Exception]
) -> tuple[PublicJson, _Script, list]:
    seen: list[tuple[str, int, str, str, str]] = []
    client = PublicJson(clock, 5.0, {"example.test": 2.0}, lambda *args: seen.append(args))
    script = _Script(responses)
    client._client = script  # type: ignore[assignment]
    return client, script, seen


def test_queues_prefer_listed_names_and_drop_invalid_duplicates() -> None:
    queues = MintQueues()
    queues.add_listed([_MINT_A, "not-a-mint", _MINT_A, _MINT_B])
    queues.add_fresh([_MINT_B, _MINT_C, "short"])
    assert queues.take(0) == []
    assert queues.take(1) == [_MINT_A]
    assert queues.take(3) == [_MINT_B, _MINT_C]
    queues.add_listed([_MINT_A, _MINT_B])
    queues.add_fresh([_MINT_C])
    assert queues.take(3) == [_MINT_A, _MINT_B, _MINT_C]


def _mint(index: int) -> str:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    return alphabet[index // 58] + alphabet[index % 58] + ("A" * 30)


def test_queue_cap_forgets_the_oldest_name_so_it_can_be_added_again() -> None:
    queues = MintQueues()
    names = [_mint(index) for index in range(401)]
    queues.add_listed(names)
    queues.add_listed([names[0]])
    taken = queues.take(400)
    assert names[0] in taken
    assert len(taken) == 400


@pytest.mark.asyncio
async def test_get_parses_decimals_paces_the_host_and_drops_error_bodies() -> None:
    clock = _Clock()
    ok = httpx.Response(
        200,
        text='{"price": 1.5}',
        headers={"x-rate-limit-limit": "10", "x-rate-limit-remaining": "9", "retry-after": " 4 "},
    )
    limited = httpx.Response(429, text='{"error": true}', headers={"retry-after": "soon"})
    client, script, seen = _client(
        clock,
        [ok, limited, httpx.Response(200, text='{"n": 1}')],
    )
    try:
        first = await client.get("https://example.test/markets")
        second = await client.get("https://example.test/markets")
        body = await client.get_json("https://quiet.example/once")
    finally:
        await client.aclose()

    assert first.status == 200
    assert first.body == {"price": Decimal("1.5")}
    assert first.retry_after == 4.0
    assert first.elapsed_ms == 0
    assert second.status == 429
    assert second.body is None
    assert second.retry_after is None
    assert clock.slept == [2.0]
    assert seen[0][0] == "example.test"
    assert seen[0][1] == 200
    assert script.gets[0].endswith("/markets")
    assert body == {"n": Decimal(1)}


@pytest.mark.asyncio
async def test_transport_and_json_failures_are_empty_results() -> None:
    clock = _Clock()
    client, _script, seen = _client(
        clock,
        [httpx.ConnectError("down"), httpx.Response(200, text="not-json")],
    )
    try:
        failed = await client.get("https://example.test/down")
        broken = await client.post("https://example.test/rpc", {"method": "getAccountInfo"})
    finally:
        await client.aclose()

    assert failed.status == 0
    assert failed.body is None
    assert failed.retry_after is None
    assert broken.status == 200
    assert broken.body is None
    assert [row[1] for row in seen] == [0, 200]


@pytest.mark.asyncio
async def test_post_keeps_a_200_body_and_drops_any_other_status() -> None:
    clock = _Clock()
    client, script, _seen = _client(
        clock,
        [
            httpx.Response(200, text='{"ok": 2.0}'),
            httpx.Response(404, text='{"missing": true}'),
        ],
    )
    try:
        posted = await client.post("https://rpc.example/rpc", {"id": 1})
        missing = await client.post("https://rpc.example/rpc", {"id": 2})
    finally:
        await client.aclose()

    assert posted.body == {"ok": Decimal("2.0")}
    assert posted.retry_after is None
    assert missing.status == 404
    assert missing.body is None
    assert script.posts[0][1] == {"id": 1}
