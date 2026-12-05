"""PumpPortal public data stream. Subscribe to new tokens and migrations only.

Trade subscriptions are not sent. The URL is not allowed to carry a query,
so a wallet-bearing API key cannot be attached here.
"""

from __future__ import annotations

import asyncio
import json
import logging

from websockets.asyncio.client import ClientConnection, connect

from pumpgrok.funnel.http_json import MintQueues, valid_pump_mint
from pumpgrok.replay.clock import Clock

__all__ = ["PortalStream"]

log = logging.getLogger("pumpgrok.funnel")


class PortalStream:
    """Background reader. Failures stay in this task and never stop the HTTP poll."""

    def __init__(self, url: str, clock: Clock, queues: MintQueues) -> None:
        self._url = url
        self._clock = clock
        self._queues = queues
        self._stop = False
        self._task: asyncio.Task[None] | None = None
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
            await ws.send(json.dumps({"method": "subscribeNewToken"}))
            await ws.send(json.dumps({"method": "subscribeMigration"}))
            self.connected = True
            self.last_error = ""
            log.info("pumpportal subscribed to new tokens and migrations")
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
        if tx_type == "migrate":
            self._queues.add_listed([mint])
        else:
            self._queues.add_fresh([mint])
