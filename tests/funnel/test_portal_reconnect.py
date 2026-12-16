"""PumpPortal stream. The socket is replaced. Failures stay inside the task."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import asynccontextmanager

import pytest

from pumpgrok.funnel.migrations import MigrationBook
from pumpgrok.funnel.portal_stream import PortalStream

_MINT = "95s8VkhKGH5QWiPZswDuhTXWvmZZNoRZvzVjtgUrfAe5"


class _Clock:
    def __init__(self) -> None:
        self.now_s = 1_700_000_000.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.now_s

    def monotonic(self) -> float:
        return self.now_s

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    @asynccontextmanager
    async def timeout(self, seconds: float) -> Iterator[None]:
        del seconds
        yield


class _Socket:
    def __init__(self, messages: list[object], stop: PortalStream) -> None:
        self.sent: list[str] = []
        self._messages = list(messages)
        self._stop = stop

    async def send(self, raw: str) -> None:
        self.sent.append(raw)

    async def recv(self) -> object:
        if not self._messages:
            self._stop._stop = True
            raise TimeoutError
        return self._messages.pop(0)


class _Connect:
    def __init__(self, socket: _Socket) -> None:
        self.socket = socket

    async def __aenter__(self) -> _Socket:
        return self.socket

    async def __aexit__(self, *_exc: object) -> bool:
        return False


def test_ingest_ignores_bytes_that_are_not_a_migration() -> None:
    book = MigrationBook()
    stream = PortalStream("wss://pumpportal.fun/api/data", _Clock(), book)
    stream._ingest(b'{"txType": "migrate"}')
    stream._ingest(12)
    stream._ingest("{")
    stream._ingest("[1]")
    stream._ingest(json.dumps({"txType": "migrate", "mint": "short"}))
    stream._ingest(json.dumps({"txType": "create", "mint": _MINT}))
    assert book.seen_ms(_MINT) is None
    assert stream.status() == "pumpportal_connecting"


@pytest.mark.asyncio
async def test_aclose_without_a_task_is_a_no_op() -> None:
    stream = PortalStream("wss://pumpportal.fun/api/data", _Clock(), MigrationBook())
    await stream.aclose()
    assert stream.status() == "pumpportal_connecting"


@pytest.mark.asyncio
async def test_a_down_socket_is_reported_and_a_later_migration_is_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock()
    book = MigrationBook()
    gaps: list[tuple[int, int, str]] = []

    def _gap(down: int, up: int, reason: str) -> None:
        gaps.append((down, up, reason))

    stream = PortalStream("wss://pumpportal.fun/api/data", clock, book, _gap)
    calls = {"n": 0}

    def _connect(*_args: object, **_kwargs: object) -> _Connect:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("refused")
        return _Connect(
            _Socket(
                [
                    json.dumps({"mint": _MINT, "txType": "migrate"}).encode(),
                    json.dumps({"mint": _MINT, "txType": "migrate"}),
                ],
                stream,
            )
        )

    monkeypatch.setattr("pumpgrok.funnel.portal_stream.connect", _connect)
    await stream._run()
    assert stream.connected is False
    assert stream.last_error == ""
    assert stream.status() == "pumpportal_connecting"
    assert clock.slept == [15]
    assert book.seen_ms(_MINT) == int(clock.now_s * 1000)
    assert gaps and gaps[0][2] == "ConnectionError"


@pytest.mark.asyncio
async def test_a_failing_gap_callback_does_not_stop_the_reader() -> None:
    clock = _Clock()
    stream = PortalStream(
        "wss://pumpportal.fun/api/data",
        clock,
        MigrationBook(),
        lambda *_args: (_ for _ in ()).throw(RuntimeError("gap")),
    )
    stream._mark_down("disconnect")
    stream._mark_down("again")
    stream._mark_up()
    assert stream._down_ms is None
    stream._stop = True
    stream._mark_down("stopped")
    assert stream._down_ms is None
