"""OKX contract value. sz is contracts, not coins.

ctVal values were read from the public instruments endpoint on 2026-12-08:
BTC-USDT-SWAP 0.01 BTC, ETH-USDT-SWAP 0.1 ETH, SOL-USDT-SWAP 1 SOL,
POPCAT-USDT-SWAP 10 POPCAT. ctMult was 1 and ctValCcy was the base coin.
"""

from __future__ import annotations

from decimal import Decimal

from hlpaper.liquidations import ContractSpec, liquidation_notional, print_notional

NOW = 1_700_000_000_000
WINDOW = 15 * 60_000

SPECS = {
    "BTC-USDT-SWAP": ContractSpec(Decimal("0.01"), Decimal(1), "BTC"),
    "ETH-USDT-SWAP": ContractSpec(Decimal("0.1"), Decimal(1), "ETH"),
    "SOL-USDT-SWAP": ContractSpec(Decimal("1"), Decimal(1), "SOL"),
    "POPCAT-USDT-SWAP": ContractSpec(Decimal("10"), Decimal(1), "POPCAT"),
}


def _payload(inst: str, px: str, sz: str) -> dict[str, object]:
    return {
        "data": [
            {
                "instId": inst,
                "details": [{"bkPx": px, "sz": sz, "ts": str(NOW)}],
            }
        ]
    }


def test_btc_eth_sol_and_popcat_use_contract_value() -> None:
    btc, _ = liquidation_notional(_payload("BTC-USDT-SWAP", "100000", "1"), NOW, WINDOW, SPECS)
    eth, _ = liquidation_notional(_payload("ETH-USDT-SWAP", "3000", "4"), NOW, WINDOW, SPECS)
    sol, _ = liquidation_notional(_payload("SOL-USDT-SWAP", "150", "2"), NOW, WINDOW, SPECS)
    pop, _ = liquidation_notional(_payload("POPCAT-USDT-SWAP", "0.5", "3"), NOW, WINDOW, SPECS)
    assert btc == Decimal("1000")
    assert eth == Decimal("1200")
    assert sol == Decimal("300")
    assert pop == Decimal("15")
    raw_btc = Decimal("100000") * Decimal(1)
    assert btc * 100 == raw_btc


def test_missing_spec_is_not_treated_as_coins() -> None:
    notional, count = liquidation_notional(
        _payload("BTC-USDT-SWAP", "100000", "1"), NOW, WINDOW, {}
    )
    assert notional == 0
    assert count == 0


def test_usd_contract_value_is_not_priced_twice() -> None:
    spec = ContractSpec(Decimal("10"), Decimal("2"), "USDT")
    assert print_notional(Decimal("100"), Decimal("3"), spec) == Decimal("60")
