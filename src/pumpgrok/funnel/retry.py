"""HTTP retries for public reads. A burned evaluation slot is worse than a short wait."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from pumpgrok.funnel.http_json import HttpResult

__all__ = ["failure_reason", "retry_fetch", "retryable_status"]

_BACKOFF_S = (1, 2, 4)
_MAX_TRIES = 3


def retryable_status(status: int) -> bool:
    """429, 5xx, and a timeout (status 0). 404 is a real answer."""
    return status in {0, 429} or status >= 500


def failure_reason(status: int) -> str:
    if status == 0:
        return "fetch_timeout"
    if status == 404:
        return "fetch_404"
    if status == 429:
        return "fetch_429"
    if status >= 500:
        return "fetch_5xx"
    return "fetch_failed"


async def retry_fetch(
    get: Callable[[], Awaitable[HttpResult]],
    sleep: Callable[[float], Awaitable[None]],
) -> HttpResult:
    """Up to three reads. Waits are 1s then 2s, or Retry-After when that is longer."""
    last = HttpResult(0, None)
    for index in range(_MAX_TRIES):
        if index:
            delay = float(_BACKOFF_S[index - 1])
            if last.retry_after is not None:
                delay = max(delay, last.retry_after)
            await sleep(delay)
        last = await get()
        if not retryable_status(last.status):
            return last
    return last
