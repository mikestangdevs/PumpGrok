"""Measurement writers. They record observations and never change a fill or a gate.

Missed migrations are logged only. Nothing here calls MigrationBook.note.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any, cast

from pumpgrok.funnel.http_json import HttpResult, valid_pump_mint
from pumpgrok.funnel.ledger import Ledger
from pumpgrok.funnel.migrations import MigrationBook
from pumpgrok.funnel.models import Mark, Position, Trade
from pumpgrok.funnel.sellability import SellQuote
from pumpgrok.replay.clock import format_ts_utc

__all__ = [
    "BACKFILL_TIMEOUT_S",
    "MIGRATION_ACCOUNT",
    "MIGRATION_SOURCE",
    "SeenMigration",
    "ShadowNumbers",
    "exit_atoms",
    "log_missed",
    "quote_kwargs",
    "read_gap_migrations",
    "record_gap",
    "remember_mark",
    "remember_shadow",
    "shadow_numbers",
]

log = logging.getLogger("pumpgrok.funnel")

# Public pump.fun migration account. Read-only getSignaturesForAddress target.
MIGRATION_ACCOUNT = "39azUYFWPz3VHgKCf3VChUwbpURdCHRxjWVowf5jUJjg"
MIGRATION_SOURCE = "solana-rpc:getSignaturesForAddress:39azUYFWPz3VHgKCf3VChUwbpURdCHRxjWVowf5jUJjg"
PUMP_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
_WSOL = "So11111111111111111111111111111111111111112"
_SOL_DECIMALS = 9
BACKFILL_TIMEOUT_S = 8.0
_SIG_PAGES = 2
_SIG_PAGE = 100
_TX_CAP = 20

Rpc = Callable[[str, list[object]], Awaitable[HttpResult]]


@dataclass(frozen=True)
class SeenMigration:
    """A migrate transaction observed outside the trading book."""

    mint: str
    migrated_ms: int


@dataclass(frozen=True)
class ShadowNumbers:
    """Jupiter quote beside the flat paper fill. None means the quote was absent."""

    status: str | None
    out_amount: str | None
    implied_price: Decimal | None
    impact_bps: Decimal | None
    delta_price: Decimal | None
    delta_proceeds_usd: Decimal | None
    delta_bps: Decimal | None


def remember_mark(ledger: Ledger, pos: Position, mark: Mark | None, ts: str, now_ms: int) -> None:
    """One poll row. A failure here does not change the exit decision."""
    try:
        ledger.add_position_mark(
            position_id=pos.position_id,
            mint=pos.mint,
            ts=ts,
            poll_ms=now_ms,
            price=None if mark is None else mark.price_usd,
            latency_ms=None if mark is None else mark.latency_ms,
            pair_created_at=None if mark is None else mark.pair_created_at,
            price_change="" if mark is None else mark.price_change,
        )
    except Exception as exc:
        log.info("position mark skipped error=%s", type(exc).__name__)


def remember_shadow(
    ledger: Ledger,
    trade: Trade,
    quote: SellQuote | None,
    mark: Mark | None,
    *,
    flat_bps: int,
    decimals: int | None,
) -> None:
    """Store the shadow fill next to the trade. The trade is already decided."""
    numbers = shadow_numbers(
        quote,
        flat_price=trade.fill_price,
        tokens=trade.token_amount,
        flat_bps=flat_bps,
        mark=mark,
        decimals=decimals,
    )
    try:
        ledger.add_shadow_exit(
            position_id=trade.position_id,
            mint=trade.mint,
            epoch_ms=trade.epoch_ms,
            reason=trade.reason,
            flat_fill_price=trade.fill_price,
            flat_slippage_bps=flat_bps,
            flat_proceeds_usd=trade.size_usd,
            token_amount=trade.token_amount,
            quote_status=numbers.status,
            quote_out_amount=numbers.out_amount,
            quote_implied_price=numbers.implied_price,
            quote_impact_bps=numbers.impact_bps,
            delta_price=numbers.delta_price,
            delta_proceeds_usd=numbers.delta_proceeds_usd,
            delta_bps=numbers.delta_bps,
        )
    except Exception as exc:
        log.info("shadow exit skipped error=%s", type(exc).__name__)


def shadow_numbers(
    quote: SellQuote | None,
    *,
    flat_price: Decimal,
    tokens: Decimal,
    flat_bps: int,
    mark: Mark | None,
    decimals: int | None,
) -> ShadowNumbers:
    """Implied USD price from the quoted SOL out, and the gap versus the flat fill."""
    if quote is None:
        return ShadowNumbers(None, None, None, None, None, None, None)
    implied = _implied_usd(quote.out_amount, quote.in_amount, decimals, _sol_usd(mark))
    delta_price = None if implied is None else implied - flat_price
    delta_proceeds = None if delta_price is None else delta_price * tokens
    impact = quote.implied_slip_bps
    delta_bps = None if impact is None else impact - Decimal(flat_bps)
    return ShadowNumbers(
        quote.status,
        quote.out_amount,
        implied,
        impact,
        delta_price,
        delta_proceeds,
        delta_bps,
    )


def exit_atoms(tokens: Decimal, decimals: int | None) -> int | None:
    """Token atoms for a sell quote of the size actually being sold."""
    if decimals is None or isinstance(decimals, bool) or decimals < 0 or decimals > 18:
        return None
    if tokens <= 0:
        return None
    try:
        scaled = (tokens * (Decimal(10) ** decimals)).to_integral_value(rounding=ROUND_DOWN)
    except InvalidOperation:
        return None
    if scaled <= 0 or scaled > Decimal(10) ** 30:
        return None
    return int(scaled)


def quote_kwargs(fn: object, atoms: int | None) -> dict[str, int]:
    """Pass the exit size only when the feed accepts it. Otherwise keep the old call."""
    if atoms is None or not _accepts_amount(fn):
        return {}
    return {"amount_atoms": atoms}


def record_gap(ledger: Ledger, disconnected_ms: int, reconnected_ms: int, reason: str) -> int:
    """Write one completed disconnect/reconnect row. Returns the row id, or 0."""
    disconnected_at, reconnected_at, duration = gap_stamps(disconnected_ms, reconnected_ms)
    return ledger.add_ws_gap(
        disconnected_at=disconnected_at,
        disconnected_ms=disconnected_ms,
        reconnected_at=reconnected_at,
        reconnected_ms=reconnected_ms,
        duration_ms=duration,
        reason=_ascii(reason, 80),
    )


def log_missed(
    book: MigrationBook,
    ledger: Ledger,
    rows: list[SeenMigration],
    *,
    source: str,
    gap_id: int,
) -> int:
    """Insert mints the websocket book did not already have. Does not queue them."""
    inserted = 0
    for row in rows:
        if book.seen_ms(row.mint) is not None:
            continue
        try:
            wrote = ledger.add_missed_migration(
                mint=row.mint,
                migrated_ms=row.migrated_ms,
                source=source,
                gap_id=gap_id,
            )
        except Exception as exc:
            log.info("missed migration insert failed error=%s", type(exc).__name__)
            continue
        if wrote:
            inserted += 1
    return inserted


async def read_gap_migrations(rpc: Rpc, start_ms: int, end_ms: int) -> list[SeenMigration]:
    """Read migrate transactions in the gap from the public RPC. Raises on transport failure."""
    if end_ms < start_ms:
        return []
    found: list[SeenMigration] = []
    seen: set[str] = set()
    before: str | None = None
    for _page in range(_SIG_PAGES):
        if len(found) >= _TX_CAP:
            break
        body = await _rpc_body(rpc, "getSignaturesForAddress", _signature_params(before))
        rows = _parse_signatures(body)
        if not rows:
            break
        room = _TX_CAP - len(found)
        found.extend(
            await _page_migrations(
                rpc, rows, start_ms=start_ms, end_ms=end_ms, room=room, seen=seen
            )
        )
        oldest_sig, oldest_s = rows[-1]
        if oldest_s is not None and oldest_s * 1000 < start_ms:
            break
        before = oldest_sig
    return found


def _signature_params(before: str | None) -> list[object]:
    options: dict[str, object] = {"commitment": "confirmed", "limit": _SIG_PAGE}
    if before:
        options["before"] = before
    return [MIGRATION_ACCOUNT, options]


def _tx_params(signature: str) -> list[object]:
    options = {
        "encoding": "jsonParsed",
        "commitment": "confirmed",
        "maxSupportedTransactionVersion": 0,
    }
    return [signature, options]


async def _page_migrations(
    rpc: Rpc,
    rows: list[tuple[str, int | None]],
    *,
    start_ms: int,
    end_ms: int,
    room: int,
    seen: set[str],
) -> list[SeenMigration]:
    found: list[SeenMigration] = []
    for signature, block_s in rows:
        if len(found) >= room:
            break
        if block_s is None or not _in_gap(block_s, start_ms, end_ms):
            continue
        body = await _rpc_body(rpc, "getTransaction", _tx_params(signature))
        mint = _migrate_mint(body)
        if mint is None or mint in seen:
            continue
        seen.add(mint)
        found.append(SeenMigration(mint, block_s * 1000))
    return found


async def _rpc_body(rpc: Rpc, method: str, params: list[object]) -> object | None:
    result = await rpc(method, params)
    if result.status != 200:
        return None
    return result.body


def _parse_signatures(body: object) -> list[tuple[str, int | None]]:
    rows = _result_list(body)
    parsed: list[tuple[str, int | None]] = []
    for row in rows:
        item = row if isinstance(row, dict) else None
        if item is None or item.get("err") is not None:
            continue
        signature = item.get("signature")
        if not isinstance(signature, str) or not signature:
            continue
        block = item.get("blockTime")
        when = block if isinstance(block, int) and not isinstance(block, bool) else None
        parsed.append((signature, when))
    return parsed


def _migrate_mint(body: object) -> str | None:
    result = _result_dict(body)
    if result is None:
        return None
    meta = result.get("meta")
    if not isinstance(meta, dict) or not _is_migrate(meta.get("logMessages")):
        return None
    for key in ("preTokenBalances", "postTokenBalances"):
        mint = _first_mint(meta.get(key))
        if mint is not None:
            return mint
    return _mint_from_keys(result)


def _is_migrate(logs: object) -> bool:
    if not isinstance(logs, list):
        return False
    return any(isinstance(line, str) and "Instruction: Migrate" in line for line in logs)


def _first_mint(balances: object) -> str | None:
    if not isinstance(balances, list):
        return None
    for row in balances:
        if not isinstance(row, dict):
            continue
        mint = row.get("mint")
        if isinstance(mint, str) and mint != _WSOL and valid_pump_mint(mint):
            return mint
    return None


def _mint_from_keys(result: dict[str, object]) -> str | None:
    """Fallback: the pump migrate instruction's mint account, when the logs say migrate."""
    tx = result.get("transaction")
    if not isinstance(tx, dict):
        return None
    message = tx.get("message")
    if not isinstance(message, dict):
        return None
    keys = _account_keys(message.get("accountKeys"))
    instructions = message.get("instructions")
    if not isinstance(instructions, list):
        return None
    for instruction in instructions:
        mint = _instruction_mint(instruction, keys)
        if mint is not None:
            return mint
    return None


def _instruction_mint(instruction: object, keys: list[str]) -> str | None:
    if not isinstance(instruction, dict) or _program_id(instruction, keys) != PUMP_PROGRAM:
        return None
    accounts = instruction.get("accounts")
    if not isinstance(accounts, list) or len(accounts) < 3:
        return None
    index = accounts[2]
    if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(keys):
        mint = keys[index]
        if valid_pump_mint(mint):
            return mint
    if isinstance(index, str) and valid_pump_mint(index):
        return index
    return None


def _program_id(instruction: dict[str, object], keys: list[str]) -> str:
    program = instruction.get("programId")
    if isinstance(program, str):
        return program
    index = instruction.get("programIdIndex")
    if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(keys):
        return keys[index]
    return ""


def _account_keys(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    keys: list[str] = []
    for item in raw:
        if isinstance(item, str):
            keys.append(item)
        elif isinstance(item, dict):
            pubkey = item.get("pubkey")
            if isinstance(pubkey, str):
                keys.append(pubkey)
    return keys


def _result_list(body: object) -> list[object]:
    result = _envelope(body)
    if isinstance(result, list):
        return result
    return []


def _result_dict(body: object) -> dict[str, object] | None:
    result = _envelope(body)
    if isinstance(result, dict):
        return result
    return None


def _envelope(body: object) -> object:
    if isinstance(body, dict) and "result" in body:
        return body.get("result")
    return body


def _in_gap(block_s: int, start_ms: int, end_ms: int) -> bool:
    ms = block_s * 1000
    return ms + 999 >= start_ms and ms <= end_ms


def _sol_usd(mark: Mark | None) -> Decimal | None:
    if mark is None or mark.price_usd is None or mark.price_native is None:
        return None
    if mark.price_usd <= 0 or mark.price_native <= 0:
        return None
    return mark.price_usd / mark.price_native


def _implied_usd(
    out_amount: str | None,
    in_amount: str | None,
    decimals: int | None,
    sol_usd: Decimal | None,
) -> Decimal | None:
    if (
        out_amount is None
        or in_amount is None
        or decimals is None
        or sol_usd is None
        or decimals < 0
    ):
        return None
    try:
        out_sol = Decimal(out_amount) / (Decimal(10) ** _SOL_DECIMALS)
        in_tokens = Decimal(in_amount) / (Decimal(10) ** decimals)
    except InvalidOperation:
        return None
    if in_tokens <= 0 or out_sol < 0:
        return None
    return (out_sol / in_tokens) * sol_usd


def _accepts_amount(fn: object) -> bool:
    try:
        signature = inspect.signature(cast(Callable[..., Any], fn))
    except (TypeError, ValueError):
        return False
    if "amount_atoms" in signature.parameters:
        return True
    return any(item.kind is inspect.Parameter.VAR_KEYWORD for item in signature.parameters.values())


def _ascii(text: str, limit: int) -> str:
    cleaned = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in text)
    cleaned = " ".join(cleaned.split())
    return (cleaned or "disconnect")[:limit]


def gap_stamps(disconnected_ms: int, reconnected_ms: int) -> tuple[str, str, int]:
    """ISO stamps and a non-negative duration for one completed gap."""
    duration = max(0, reconnected_ms - disconnected_ms)
    return (
        format_ts_utc(disconnected_ms / 1000),
        format_ts_utc(reconnected_ms / 1000),
        duration,
    )
