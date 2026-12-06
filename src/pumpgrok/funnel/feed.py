"""Live public feed: PumpPortal, Rugcheck, DexScreener, and keyless quotes. No API key."""

from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass, replace
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

from pumpgrok.funnel.config import FunnelConfig
from pumpgrok.funnel.http_json import HttpResult, PublicJson
from pumpgrok.funnel.lab import parse_market_changes
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.market_parse import build_facts, mark_from
from pumpgrok.funnel.measure import (
    BACKFILL_TIMEOUT_S,
    MIGRATION_SOURCE,
    log_missed,
    read_gap_migrations,
    record_gap,
)
from pumpgrok.funnel.migrations import MigrationBook, eval_offsets
from pumpgrok.funnel.models import Mark, TokenFacts
from pumpgrok.funnel.pda import derive_pool, parse_pool_accounts
from pumpgrok.funnel.portal_stream import PortalStream
from pumpgrok.funnel.retry import failure_reason, retry_fetch, retryable_status
from pumpgrok.funnel.sellability import SellQuote, parse_jupiter_quote
from pumpgrok.replay.clock import Clock

log = logging.getLogger("pumpgrok.funnel")

__all__ = ["LiveFeed", "LoadOutcome"]


@dataclass(frozen=True)
class LoadOutcome:
    """One report read. retryable means the evaluation slot must stay open."""

    facts: TokenFacts | None
    reason: str
    retryable: bool
    ghost: bool


_SOL = "So11111111111111111111111111111111111111112"


class LiveFeed:
    """Discovery and marks. The portal task is best-effort; HTTP still runs."""

    def __init__(self, cfg: FunnelConfig, clock: Clock, ledger: Ledger) -> None:
        self._cfg = cfg
        self._clock = clock
        self._ledger = ledger
        self._book = MigrationBook()
        self._http = PublicJson(clock, cfg.request_timeout_seconds, _intervals(cfg), self._rate)
        self._gaps: set[asyncio.Task[None]] = set()
        self._portal = PortalStream(cfg.pumpportal_ws, clock, self._book, self._on_gap)
        self._regime_at = -(300_000)
        self._btc: Decimal | None = None
        self._sol: Decimal | None = None

    async def start(self) -> None:
        self._portal.start()

    async def aclose(self) -> None:
        await self._portal.aclose()
        for task in list(self._gaps):
            task.cancel()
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

    def eval_slot(self, mint: str) -> int | None:
        offsets = eval_offsets(self._cfg.min_age_seconds, self._cfg.eval_followup_seconds)
        return self._book.slot_seconds(mint, offsets)

    def graduations_per_hour(self) -> int:
        now_ms = int(self._clock.now() * 1000)
        return self._book.count_since(now_ms, 3_600_000)

    def hold_migration(self, mint: str, until_ms: int) -> None:
        self._book.hold(mint, until_ms)

    def bump_migration_try(self, mint: str) -> int:
        return self._book.bump_try(mint)

    def finish_migration(self, mint: str) -> None:
        self._book.finish(mint)

    async def load_checked(self, mint: str) -> LoadOutcome:
        presence, burned, quote_sol = await self._chain(mint)
        if presence == "ghost":
            return LoadOutcome(None, "migrate_ghost", False, True)
        rug = await retry_fetch(
            lambda: self._http.get(_mint_url(self._cfg.rugcheck_report, mint)),
            self._clock.sleep,
        )
        if retryable_status(rug.status):
            return LoadOutcome(None, failure_reason(rug.status), True, False)
        if rug.status == 404:
            return LoadOutcome(None, "fetch_404", False, False)
        dex = await self._http.get(_mint_url(self._cfg.dexscreener_token, mint))
        if rug.body is None and dex.body is None:
            return LoadOutcome(None, failure_reason(rug.status), False, False)
        facts = build_facts(
            mint,
            rug.body,
            dex.body,
            dust_usd=self._cfg.lp_dust_usd,
            dust_share=self._cfg.lp_dust_share,
            cover_share=self._cfg.lp_cover_share,
        )
        return LoadOutcome(_with_chain(facts, burned, quote_sol), "", False, False)

    async def market_changes(self) -> tuple[Decimal | None, Decimal | None]:
        now_ms = int(self._clock.now() * 1000)
        if now_ms - self._regime_at < 300_000:
            return self._btc, self._sol
        query = urlencode(
            {"vs_currency": "usd", "ids": "bitcoin,solana", "price_change_percentage": "1h"}
        )
        result = await self._http.get(f"{self._cfg.coingecko_markets}?{query}")
        btc, sol = parse_market_changes(result.body if result.status == 200 else None)
        self._btc, self._sol = btc, sol
        self._regime_at = now_ms
        return btc, sol

    async def sell_quote(self, facts: TokenFacts, amount_atoms: int | None = None) -> SellQuote:
        """Keyless Jupiter sell. The entry path quotes one ticket. No API key is sent."""
        raw = amount_atoms if amount_atoms is not None and amount_atoms > 0 else None
        if raw is None:
            raw = _ticket_atoms(facts, self._cfg.ticket_usd)
        if raw is None:
            return SellQuote("error", None, None)
        query = urlencode(
            {
                "inputMint": facts.mint,
                "outputMint": _SOL,
                "amount": str(raw),
                "slippageBps": str(self._cfg.slippage_bps),
            }
        )
        result = await self._http.get(f"{self._cfg.jupiter_quote}?{query}")
        return parse_jupiter_quote(result.status, result.body)

    async def load(self, mint: str) -> TokenFacts | None:
        return (await self.load_checked(mint)).facts

    async def mark(self, mint: str, *, want_creator: bool) -> Mark | None:
        dex = await self._http.get(_mint_url(self._cfg.dexscreener_token, mint))
        rug = None
        if want_creator:
            rug = await self._http.get_json(_mint_url(self._cfg.rugcheck_report, mint))
        if dex.body is None and rug is None and dex.status != 200:
            return Mark(
                None,
                None,
                None,
                None,
                dex_status=dex.status,
                pair_present=None,
                latency_ms=dex.elapsed_ms,
            )
        marked = mark_from(
            dex.body,
            rug,
            mint,
            dust_usd=self._cfg.lp_dust_usd,
            dust_share=self._cfg.lp_dust_share,
            cover_share=self._cfg.lp_cover_share,
        )
        return replace(
            marked,
            dex_status=dex.status,
            pair_present=_pair_present(dex),
            latency_ms=dex.elapsed_ms,
        )

    def _on_gap(self, disconnected_ms: int, reconnected_ms: int, reason: str) -> None:
        """Record the gap and schedule a log-only backfill. Never touches the trading book."""
        try:
            gap_id = record_gap(self._ledger, disconnected_ms, reconnected_ms, reason)
        except Exception as exc:
            log.info("ws gap insert failed error=%s", type(exc).__name__)
            return
        self._schedule_backfill(disconnected_ms, reconnected_ms, gap_id)

    def _schedule_backfill(self, start_ms: int, end_ms: int, gap_id: int) -> None:
        try:
            task = asyncio.create_task(self._backfill_gap(start_ms, end_ms, gap_id))
        except RuntimeError as exc:
            log.info("migration backfill was not scheduled error=%s", type(exc).__name__)
            return
        self._gaps.add(task)
        task.add_done_callback(self._gaps.discard)

    async def _backfill_gap(self, start_ms: int, end_ms: int, gap_id: int) -> None:
        try:
            async with self._clock.timeout(BACKFILL_TIMEOUT_S):
                found = await read_gap_migrations(self._rpc, start_ms, end_ms)
        except Exception as exc:
            log.info("migration backfill failed error=%s", type(exc).__name__)
            return
        log_missed(self._book, self._ledger, found, source=MIGRATION_SOURCE, gap_id=gap_id)

    async def _chain(self, mint: str) -> tuple[str, bool | None, Decimal | None]:
        pool = derive_pool(mint)
        if pool is None:
            return "unknown", None, None
        info = await self._account(pool)
        if info is None:
            return "unknown", None, None
        if info == "missing":
            return "ghost", None, None
        if not isinstance(info, tuple):
            return "present", None, None
        lp_mint, quote_account = info
        supply = await self._rpc("getTokenSupply", [lp_mint])
        balance = await self._rpc("getTokenAccountBalance", [quote_account])
        return "present", _supply_burned(supply.body), _quote_sol(balance.body)

    async def _account(self, pool: str) -> str | tuple[str, str] | None:
        info = await self._rpc_account(pool)
        if info.status == 0:
            info = await self._rpc_account(pool)
        if info.status != 200:
            return None
        value = _rpc_value(info.body)
        if value is None:
            return "missing"
        parsed = _accounts(value)
        return parsed if parsed is not None else "present"

    async def _rpc_account(self, pool: str) -> HttpResult:
        return await self._rpc("getAccountInfo", [pool, {"encoding": "base64"}])

    async def _rpc(self, method: str, params: list[object]) -> HttpResult:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return await self._http.post(self._cfg.solana_rpc, payload)

    def _rate(self, host: str, status: int, limit: str, remaining: str, retry: str) -> None:
        self._ledger.add_rate(
            self._clock.utc_iso(),
            host=host,
            status=status,
            limit_header=limit,
            remaining=remaining,
            retry_after=retry,
        )
        if "rugcheck" not in host:
            return
        stamp = self._clock.utc_iso()
        if status == 429:
            self._ledger.add_note(stamp, f"alert rugcheck_429 remaining={remaining or '-'}")
        elif remaining.isdigit() and int(remaining) <= 2:
            self._ledger.add_note(stamp, f"alert rugcheck_remaining {remaining}")


def _intervals(cfg: FunnelConfig) -> dict[str, float]:
    rug = urlsplit(cfg.rugcheck_report).hostname or ""
    dex = urlsplit(cfg.dexscreener_token).hostname or ""
    jup = urlsplit(cfg.jupiter_quote).hostname or ""
    gecko = urlsplit(cfg.coingecko_markets).hostname or ""
    rpc = urlsplit(cfg.solana_rpc).hostname or ""
    return {
        rug: cfg.rugcheck_min_interval_seconds,
        dex: cfg.dexscreener_min_interval_seconds,
        jup: 0.5,
        gecko: 2.0,
        rpc: 0.2,
    }


def _with_chain(facts: TokenFacts, burned: bool | None, quote_sol: Decimal | None) -> TokenFacts:
    locked = facts.lp_locked_pct
    issue = facts.lp_issue
    if burned is True and issue == "blind":
        locked = Decimal(100)
        issue = ""
    return replace(
        facts,
        lp_locked_pct=locked,
        lp_issue=issue,
        onchain_lp_burned=burned,
        onchain_quote_sol=quote_sol,
    )


def _rpc_value(body: object) -> object | None:
    if not isinstance(body, dict):
        return None
    result = body.get("result")
    if not isinstance(result, dict):
        return None
    return result.get("value")


def _accounts(value: object) -> tuple[str, str] | None:
    if not isinstance(value, dict):
        return None
    data = value.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], str):
        return None
    try:
        raw = base64.b64decode(data[0])
    except ValueError:
        return None
    return parse_pool_accounts(raw)


def _supply_burned(body: object) -> bool | None:
    value = _rpc_value(body)
    if not isinstance(value, dict):
        return None
    amount = value.get("amount")
    if not isinstance(amount, str):
        return None
    return amount == "0"


def _quote_sol(body: object) -> Decimal | None:
    value = _rpc_value(body)
    if not isinstance(value, dict):
        return None
    amount = value.get("amount")
    decimals = value.get("decimals")
    if not isinstance(amount, str) or isinstance(decimals, bool) or not isinstance(decimals, int):
        return None
    return Decimal(amount) / (Decimal(10) ** decimals)


def _pair_present(obs: HttpResult) -> bool | None:
    if obs.status != 200:
        return None
    if isinstance(obs.body, list):
        return len(obs.body) > 0
    if isinstance(obs.body, dict):
        pairs = obs.body.get("pairs")
        return isinstance(pairs, list) and len(pairs) > 0
    return False


def _ticket_atoms(facts: TokenFacts, ticket_usd: Decimal) -> int | None:
    if facts.price_usd is None or facts.price_usd <= 0 or facts.decimals is None:
        return None
    raw = ticket_usd / facts.price_usd * (Decimal(10) ** facts.decimals)
    atoms = int(raw)
    if atoms <= 0:
        return None
    return atoms


def _mint_url(template: str, mint: str) -> str:
    return template.replace("{mint}", mint)
