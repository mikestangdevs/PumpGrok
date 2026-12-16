"""HTTP retry reasons. A 404 is an answer; a long Retry-After waits."""

from __future__ import annotations

import pytest

from pumpgrok.funnel.http_json import HttpResult
from pumpgrok.funnel.retry import failure_reason, retry_fetch


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (0, "fetch_timeout"),
        (404, "fetch_404"),
        (429, "fetch_429"),
        (503, "fetch_5xx"),
        (400, "fetch_failed"),
    ],
)
def test_failure_reason_names_the_status(status: int, reason: str) -> None:
    assert failure_reason(status) == reason


@pytest.mark.asyncio
async def test_retry_waits_for_the_longer_retry_after() -> None:
    slept: list[float] = []
    calls = {"n": 0}

    async def get() -> HttpResult:
        calls["n"] += 1
        if calls["n"] == 1:
            return HttpResult(500, None, 9.0)
        return HttpResult(200, {"ok": True})

    async def sleep(delay: float) -> None:
        slept.append(delay)

    result = await retry_fetch(get, sleep)
    assert result.status == 200
    assert result.body == {"ok": True}
    assert slept == [9.0]
    assert calls["n"] == 2
