"""OKX public liquidation prints, used only as a stand-down cross-check.

`sz` on a liquidation print is a contract count, not a coin count. Coin size is
`sz * ctVal * ctMult`. Notional USD is that many coins times the bankruptcy
price when `ctValCcy` is the base asset, and the contract value itself when
`ctValCcy` is already USD. Checked against
`GET /api/v5/public/instruments` on 2026-12-08: BTC-USDT-SWAP ctVal 0.01 BTC,
ETH-USDT-SWAP 0.1 ETH, SOL-USDT-SWAP 1 SOL, POPCAT-USDT-SWAP 10 POPCAT,
ctMult 1 on each.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .decimals import ZERO, d
from .endpoints import OKX_INSTRUMENTS_URL, OKX_LIQUIDATION_URL

_USD = frozenset({"USDT", "USD", "USDC"})


@dataclass(frozen=True)
class ContractSpec:
    ct_val: Decimal
    ct_mult: Decimal
    ct_val_ccy: str


def okx_url(family: str) -> str:
    if not family.replace("-", "").isalnum():
        raise ValueError("liquidation family")
    query = f"?instType=SWAP&instFamily={family}&state=filled"
    return OKX_LIQUIDATION_URL + query


def instruments_url(inst_id: str) -> str:
    if not inst_id.replace("-", "").isalnum():
        raise ValueError("instrument id")
    return OKX_INSTRUMENTS_URL + f"?instType=SWAP&instId={inst_id}"


def parse_contract(payload: object) -> ContractSpec | None:
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    row = data[0]
    try:
        return ContractSpec(d(row["ctVal"]), d(row["ctMult"]), str(row["ctValCcy"]))
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def print_notional(bk_px: Decimal, sz: Decimal, spec: ContractSpec) -> Decimal:
    """USD notional of one print. Unpriced specs are not guessed here."""
    base = abs(sz) * spec.ct_val * spec.ct_mult
    if spec.ct_val_ccy.upper() in _USD:
        return base
    return base * abs(bk_px)


def inst_ids(payload: object) -> tuple[str, ...]:
    if not isinstance(payload, dict):
        return ()
    data = payload.get("data")
    if not isinstance(data, list):
        return ()
    found: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        inst = item.get("instId")
        if isinstance(inst, str) and inst and inst not in found:
            found.append(inst)
    return tuple(found)


def liquidation_notional(
    payload: object,
    now_ms: int,
    window_ms: int,
    specs: dict[str, ContractSpec],
) -> tuple[Decimal, int]:
    """Notional and priced print count. Prints with no contract spec are omitted."""
    if not isinstance(payload, dict):
        return ZERO, 0
    data = payload.get("data")
    if not isinstance(data, list):
        return ZERO, 0
    total = ZERO
    count = 0
    for item in data:
        if not isinstance(item, dict):
            continue
        details = item.get("details")
        if not isinstance(details, list):
            continue
        inst = item.get("instId")
        inst_id = inst if isinstance(inst, str) else ""
        part, part_n = _details(details, now_ms, window_ms, specs.get(inst_id))
        total += part
        count += part_n
    return total, count


def _details(
    details: list[object],
    now_ms: int,
    window_ms: int,
    spec: ContractSpec | None,
) -> tuple[Decimal, int]:
    if spec is None:
        return ZERO, 0
    total = ZERO
    count = 0
    for detail in details:
        if not isinstance(detail, dict):
            continue
        raw_ts = detail.get("ts", detail.get("time"))
        if raw_ts is None:
            continue
        ts = int(str(raw_ts))
        if ts > now_ms + 60_000 or now_ms - ts > window_ms:
            continue
        total += print_notional(d(detail["bkPx"]), d(detail["sz"]), spec)
        count += 1
    return total, count
