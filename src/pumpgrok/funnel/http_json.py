"""Mint queues and the public HTTP client. No wallet key is attached."""

from __future__ import annotations

import json
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit

import httpx

from pumpgrok.replay.clock import Clock

__all__ = ["HttpResult", "MintQueues", "PublicJson", "valid_pump_mint"]

log = logging.getLogger("pumpgrok.funnel")

_ALPHABET = frozenset("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
_QUEUE_CAP = 400


def valid_pump_mint(mint: str) -> bool:
    """A Solana mint is base58 and 32 to 44 characters. The pump suffix is not required."""
    if not 32 <= len(mint) <= 44:
        return False
    return all(char in _ALPHABET for char in mint)


@dataclass(frozen=True)
class HttpResult:
    """status 0 means the request did not complete. body is set only for HTTP 200."""

    status: int
    body: object | None
    retry_after: float | None = None
    elapsed_ms: int | None = None


class MintQueues:
    """Listed (graduated or already on a market) mints are taken ahead of fresh creates."""

    def __init__(self) -> None:
        self._listed: deque[str] = deque()
        self._fresh: deque[str] = deque()
        self._queued: set[str] = set()

    def add_listed(self, mints: list[str]) -> None:
        self._add(self._listed, mints)

    def add_fresh(self, mints: list[str]) -> None:
        self._add(self._fresh, mints)

    def take(self, limit: int) -> list[str]:
        """Prefer listed names, and keep one slot for a fresh mint when both exist."""
        if limit <= 0:
            return []
        fresh_slots = 1 if self._fresh and self._listed and limit >= 2 else 0
        out = self._pop(self._listed, limit - fresh_slots)
        out.extend(self._pop(self._fresh, limit - len(out)))
        if len(out) < limit:
            out.extend(self._pop(self._listed, limit - len(out)))
        return out

    def _add(self, bucket: deque[str], mints: list[str]) -> None:
        for mint in mints:
            if mint in self._queued or not valid_pump_mint(mint):
                continue
            bucket.append(mint)
            self._queued.add(mint)
        self._trim(bucket)

    def _pop(self, bucket: deque[str], count: int) -> list[str]:
        out: list[str] = []
        while bucket and len(out) < count:
            mint = bucket.popleft()
            self._queued.discard(mint)
            out.append(mint)
        return out

    def _trim(self, bucket: deque[str]) -> None:
        while len(bucket) > _QUEUE_CAP:
            self._queued.discard(bucket.popleft())


class PublicJson:
    """GET JSON from an allowlisted URL. Redirects are not followed."""

    def __init__(
        self,
        clock: Clock,
        timeout: float,
        intervals: dict[str, float],
        on_status: Callable[[str, int, str, str, str], None],
    ) -> None:
        self._clock = clock
        self._intervals = intervals
        self._on_status = on_status
        self._last: dict[str, float] = {}
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            headers={"User-Agent": "PumpGrokPaper/0.1", "Accept": "application/json"},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_json(self, url: str) -> object | None:
        result = await self.get(url)
        return result.body

    async def get(self, url: str) -> HttpResult:
        host = urlsplit(url).hostname or ""
        await self._pace(host)
        status = 0
        limit = ""
        remaining = ""
        retry = ""
        body: object | None = None
        started = self._clock.monotonic()
        try:
            response = await self._client.get(url)
            status = response.status_code
            limit = response.headers.get("x-rate-limit-limit", "")
            remaining = response.headers.get("x-rate-limit-remaining", "")
            retry = response.headers.get("retry-after", "")
            if status == 200:
                body = json.loads(response.text, parse_float=Decimal)
        except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
            log.info("public get failed host=%s error=%s", host, type(exc).__name__)
            body = None
            retry = ""
        elapsed_ms = _elapsed_ms(self._clock.monotonic() - started)
        self._on_status(host, status, limit, remaining, retry)
        return HttpResult(
            status, body if status == 200 else None, _retry_seconds(retry), elapsed_ms
        )

    async def post(self, url: str, payload: object) -> HttpResult:
        host = urlsplit(url).hostname or ""
        await self._pace(host)
        status = 0
        body: object | None = None
        started = self._clock.monotonic()
        try:
            response = await self._client.post(url, json=payload)
            status = response.status_code
            if status == 200:
                body = json.loads(response.text, parse_float=Decimal)
        except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
            log.info("public post failed host=%s error=%s", host, type(exc).__name__)
            body = None
        elapsed_ms = _elapsed_ms(self._clock.monotonic() - started)
        self._on_status(host, status, "", "", "")
        return HttpResult(status, body if status == 200 else None, None, elapsed_ms)

    async def _pace(self, host: str) -> None:
        gap = self._intervals.get(host, 0.0)
        last = self._last.get(host)
        if last is not None and gap > 0:
            delay = gap - (self._clock.monotonic() - last)
            if delay > 0:
                await self._clock.sleep(delay)
        self._last[host] = self._clock.monotonic()


def _elapsed_ms(seconds: float) -> int:
    if seconds <= 0:
        return 0
    return int(seconds * 1000)


def _retry_seconds(text: str) -> float | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        return float(stripped)
    except ValueError:
        return None
