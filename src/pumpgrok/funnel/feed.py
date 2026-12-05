"""Live public feed: PumpPortal, Rugcheck, and DexScreener. No API key."""

from __future__ import annotations

from urllib.parse import urlsplit

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.http_json import MintQueues, PublicJson
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import build_facts, mark_from
from pumpgrok.funnel.models import Mark, TokenFacts
from pumpgrok.funnel.portal_stream import PortalStream
from pumpgrok.replay.clock import Clock

__all__ = ["LiveFeed"]


class LiveFeed:
    """Discovery and marks. The portal task is best-effort; HTTP still runs."""

    def __init__(self, cfg: FunnelConfig, clock: Clock, ledger: Ledger) -> None:
        self._cfg = cfg
        self._clock = clock
        self._ledger = ledger
        self._queues = MintQueues()
        self._http = PublicJson(clock, cfg.request_timeout_seconds, _intervals(cfg), self._rate)
        self._portal = PortalStream(cfg.pumpportal_ws, clock, self._queues)
        self._last_scout_ms = -(cfg.scout_interval_seconds * 1000)

    async def start(self) -> None:
        self._portal.start()

    async def aclose(self) -> None:
        await self._portal.aclose()
        await self._http.aclose()

    def status(self) -> str:
        return self._portal.status()

    async def poll_mints(self) -> list[str]:
        now_ms = int(self._clock.now() * 1000)
        if now_ms - self._last_scout_ms < self._cfg.scout_interval_seconds * 1000:
            return []
        self._last_scout_ms = now_ms
        await self._discover()
        return self._queues.take(self._cfg.scout_max_mints)

    async def load(self, mint: str) -> TokenFacts | None:
        rug = await self._http.get_json(_mint_url(self._cfg.rugcheck_report, mint))
        dex = await self._http.get_json(_mint_url(self._cfg.dexscreener_token, mint))
        if rug is None and dex is None:
            return None
        return build_facts(mint, rug, dex)

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None:
        dex = await self._http.get_json(_mint_url(self._cfg.dexscreener_token, mint))
        rug = None
        if want_creator:
            rug = await self._http.get_json(_mint_url(self._cfg.rugcheck_report, mint))
        if dex is None and rug is None:
            return None
        return mark_from(dex, rug, mint)

    async def _discover(self) -> None:
        fresh = await self._http.get_json(self._cfg.rugcheck_new_tokens)
        self._queues.add_fresh(_rug_mints(fresh))
        listed = await self._http.get_json(self._cfg.dexscreener_profiles)
        boosted = await self._http.get_json(self._cfg.dexscreener_boosts)
        self._queues.add_listed(_dex_mints(listed))
        self._queues.add_listed(_dex_mints(boosted))

    def _rate(self, host: str, status: int, limit: str, remaining: str, retry: str) -> None:
        self._ledger.add_rate(
            self._clock.utc_iso(),
            host=host,
            status=status,
            limit_header=limit,
            remaining=remaining,
            retry_after=retry,
        )


def _intervals(cfg: FunnelConfig) -> dict[str, float]:
    rug = urlsplit(cfg.rugcheck_report).hostname or ""
    dex = urlsplit(cfg.dexscreener_token).hostname or ""
    return {rug: cfg.rugcheck_min_interval_seconds, dex: cfg.dexscreener_min_interval_seconds}


def _mint_url(template: str, mint: str) -> str:
    return template.replace("{mint}", mint)


def _rug_mints(payload: object) -> list[str]:
    if not isinstance(payload, list):
        return []
    found: list[str] = []
    for item in payload:
        if isinstance(item, dict):
            mint = item.get("mint")
            if isinstance(mint, str):
                found.append(mint)
    return found


def _dex_mints(payload: object) -> list[str]:
    if not isinstance(payload, list):
        return []
    found: list[str] = []
    for item in payload:
        if not isinstance(item, dict) or item.get("chainId") != "solana":
            continue
        mint = item.get("tokenAddress")
        if isinstance(mint, str):
            found.append(mint)
    return found
