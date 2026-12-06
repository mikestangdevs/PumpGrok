"""PumpPortal public data stream. Subscribe to migrations only.

New-token subscriptions are not sent. Bonding-curve creates cannot pass the
LP gate. The URL is not allowed to carry a query, so a wallet-bearing API
key cannot be attached here.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

from websockets.asyncio.client import ClientConnection, connect

from pumpgrok.funnel.http_json import valid_pump_mint
from pumpgrok.funnel.migrations import MigrationBook
from pumpgrok.replay.clock import Clock

__all__ = ["SUBSCRIBE_METHODS", "PortalStream"]

log = logging.getLogger("pumpgrok.funnel")

SUBSCRIBE_METHODS = ("subscribeMigration",)


class PortalStream:
    """Background reader. Failures stay in this task and never stop the HTTP poll."""

    def __init__(
        self,
        url: str,
        clock: Clock,
        book: MigrationBook,
        on_reconnect: Callable[[int, int, str], None] | None = None,
    ) -> None:
        self._url = url
        self._clock = clock
        self._book = book
        self._on_reconnect = on_reconnect
        self._stop = False
        self._task: asyncio.Task[None] | None = None
        self._down_ms: int | None = None
        self._down_reason = ""
        self.connected = False
        self.last_error = ""

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def aclose(self) -> None:
        self._stop = True
        task = self._task
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return

    def status(self) -> str:
        if self.connected:
            return "pumpportal_connected"
        if self.last_error:
            return f"pumpportal_down:{self.last_error}"
        return "pumpportal_connecting"

    async def _run(self) -> None:
        while not self._stop:
            try:
                await self._once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.connected = False
                self.last_error = type(exc).__name__
                self._mark_down(self.last_error)
                log.info("pumpportal reconnect error=%s", self.last_error)
                await self._clock.sleep(15)

    async def _once(self) -> None:
        async with connect(
            self._url,
            proxy=None,
            open_timeout=10,
            max_size=1_000_000,
            user_agent_header="PumpGrokPaper/0.1",
        ) as ws:
            for method in SUBSCRIBE_METHODS:
                await ws.send(json.dumps({"method": method}))
            self.connected = True
            self.last_error = ""
            self._mark_up()
            log.info("pumpportal subscribed to migrations")
            while not self._stop:
                await self._recv(ws)
        self.connected = False

    async def _recv(self, ws: ClientConnection) -> None:
        try:
            async with self._clock.timeout(5):
                raw = await ws.recv()
        except TimeoutError:
            return
        self._ingest(raw)

    def _ingest(self, raw: object) -> None:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if not isinstance(raw, str):
            return
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(payload, dict):
            return
        mint = payload.get("mint")
        if not isinstance(mint, str) or not valid_pump_mint(mint):
            return
        tx_type = str(payload.get("txType", "")).lower()
        if tx_type != "migrate":
            return
        if self._book.note(mint, int(self._clock.now() * 1000)):
            log.info("migration queued mint=%s", mint)

    def _mark_down(self, reason: str) -> None:
        if self._stop or self._down_ms is not None:
            return
        self._down_ms = int(self._clock.now() * 1000)
        self._down_reason = reason[:80] or "disconnect"

    def _mark_up(self) -> None:
        down = self._down_ms
        reason = self._down_reason
        self._down_ms = None
        self._down_reason = ""
        if down is None or self._on_reconnect is None:
            return
        try:
            self._on_reconnect(down, int(self._clock.now() * 1000), reason or "reconnect")
        except Exception as exc:
            log.info("pumpportal gap callback failed error=%s", type(exc).__name__)
