"""Sell quote and Token-2022 flags. This runs only after the code gates pass."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from pumpgrok.funnel.numbers import parse_decimal

__all__ = [
    "SellQuote",
    "TokenFlags",
    "decide_sellability",
    "parse_jupiter_quote",
    "read_token_flags",
]

_IMPACT_CAP = Decimal("0.10")


@dataclass(frozen=True)
class TokenFlags:
    """The four Token-2022 fields that block a sell. Other extensions are logged only."""

    transfer_fee: bool = False
    transfer_hook: bool = False
    permanent_delegate: bool = False
    default_frozen: bool = False
    raw: str = ""


@dataclass(frozen=True)
class SellQuote:
    """A keyless Jupiter sell quote. impact is a ratio, so 0.10 is 10 percent."""

    status: str
    impact: Decimal | None
    implied_slip_bps: Decimal | None
    out_amount: str | None = None
    in_amount: str | None = None


def read_token_flags(extensions: object, transfer_fee: object) -> TokenFlags:
    """Rugcheck token_extensions plus the top-level transferFee object."""
    ext = extensions if isinstance(extensions, dict) else {}
    fee_row = transfer_fee if isinstance(transfer_fee, dict) else {}
    pct = parse_decimal(fee_row.get("pct"))
    fee_cfg = ext.get("transferFeeConfig")
    fee = fee_cfg not in (None, False) or (pct is not None and pct > 0)
    hook = ext.get("transferHook") not in (None, False) or ext.get("transferHookConfig") not in (
        None,
        False,
    )
    delegate = ext.get("permanentDelegate") not in (None, False)
    state = ext.get("defaultAccountState")
    frozen = state not in (None, "", "initialized", "Initialized")
    names = [
        name
        for name, on in (
            ("fee", fee),
            ("hook", hook),
            ("delegate", delegate),
            ("frozen", frozen),
        )
        if on
    ]
    return TokenFlags(fee, hook, delegate, frozen, ",".join(names))


def parse_jupiter_quote(status: int, body: object) -> SellQuote:
    """200 with a route is a quote. 4xx is no route. A transport failure is blind."""
    if status <= 0 or status >= 500:
        return SellQuote("error", None, None)
    if status != 200 or not isinstance(body, dict):
        return SellQuote("no_route", None, None)
    route = body.get("routePlan")
    out_amount = body.get("outAmount")
    if not isinstance(route, list) or not route or out_amount in (None, "", "0", 0):
        return SellQuote("no_route", None, None)
    impact = parse_decimal(body.get("priceImpactPct"))
    slip = None if impact is None else impact * Decimal(10_000)
    return SellQuote(
        "ok",
        impact,
        slip,
        out_amount=_amount(body.get("outAmount")),
        in_amount=_amount(body.get("inAmount")),
    )


def _amount(value: object) -> str | None:
    if isinstance(value, str) and value.isdigit() and value != "0":
        return value
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    return None


def decide_sellability(
    quote: SellQuote, flags: TokenFlags, *, impact_max: Decimal = _IMPACT_CAP
) -> tuple[bool, str]:
    """First failing reason. A usable quote under impact_max passes."""
    reason = ""
    if flags.transfer_fee:
        reason = "token2022_fee"
    elif flags.transfer_hook:
        reason = "token2022_hook"
    elif flags.permanent_delegate:
        reason = "token2022_delegate"
    elif flags.default_frozen:
        reason = "token2022_frozen"
    elif quote.status == "error" or (quote.status == "ok" and quote.impact is None):
        reason = "blind_sell_quote"
    elif quote.status == "no_route":
        reason = "no_sell_route"
    elif quote.impact is not None and quote.impact > impact_max:
        reason = "sell_impact"
    return reason == "", reason
