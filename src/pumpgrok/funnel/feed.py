"""Live public feed: PumpPortal, Rugcheck, and DexScreener. No API key."""

from __future__ import annotations

from urllib.parse import urlsplit

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.http_json import PublicJson
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import build_facts, mark_from
from pumpgrok.funnel.migrations import MigrationBook, eval_offsets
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
        self._book = MigrationBook()
        self._http = PublicJson(clock, cfg.request_timeout_seconds, _intervals(cfg), self._rate)
        self._portal = PortalStream(cfg.pumpportal_ws, clock, self._book)

    async def start(self) -> None:
        self._portal.start()

    async def aclose(self) -> None:
        await self._portal.aclose()
        await self._http.aclose()

    def status(self) -> str:
        return self._portal.status()

    async def poll_mints(self) -> list[str]:
        now_ms = int(self._clock.now() * 1000)
        offsets = eval_offsets(self._cfg.min_age_seconds, self._cfg.eval_followup_seconds)
        return self._book.due(now_ms, offsets, self._cfg.max_evaluations_per_poll)

    def ack_migration(self, mint: str) -> None:
        self._book.ack(mint)

    def migration_ms(self, mint: str) -> int | None:
        return self._book.seen_ms(mint)

    async def load(self, mint: str) -> TokenFacts | None:
        rug = await self._http.get_json(_mint_url(self._cfg.rugcheck_report, mint))
        dex = await self._http.get_json(_mint_url(self._cfg.dexscreener_token, mint))
        if rug is None and dex is None:
            return None
        return build_facts(
            mint,
            rug,
            dex,
            dust_usd=self._cfg.lp_dust_usd,
            dust_share=self._cfg.lp_dust_share,
            cover_share=self._cfg.lp_cover_share,
        )

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None:
        dex = await self._http.get_json(_mint_url(self._cfg.dexscreener_token, mint))
        rug = None
        if want_creator:
            rug = await self._http.get_json(_mint_url(self._cfg.rugcheck_report, mint))
        if dex is None and rug is None:
            return None
        return mark_from(
            dex,
            rug,
            mint,
            dust_usd=self._cfg.lp_dust_usd,
            dust_share=self._cfg.lp_dust_share,
            cover_share=self._cfg.lp_cover_share,
        )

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
