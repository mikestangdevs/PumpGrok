"""Whale features stay off the decision path."""

from __future__ import annotations

from decimal import Decimal

from hlpaper.models import Assessment
from hlpaper.whales import (
    WhaleBook,
    WhalePos,
    candidate_addresses,
    features_for,
    positions_from_rows,
    replace_address,
)


def test_candidates_put_the_seed_first_and_skip_giants() -> None:
    rows = [
        {"ethAddress": "0xgiant", "accountValue": "3000000000"},
        {"ethAddress": "0xtrader", "accountValue": "5000000"},
        {"ethAddress": "0xsmall", "accountValue": "10"},
    ]
    ordered = candidate_addresses(
        rows,
        ["0xseed"],
        min_account=Decimal(1000000),
        max_account=Decimal(2000000000),
        scan_cap=10,
    )
    assert ordered == ["0xseed", "0xtrader"]


def test_features_are_signed_nets_and_do_not_enter_assessment() -> None:
    book = WhaleBook()
    rows = positions_from_rows(
        [
            {
                "coin": "BTC",
                "szi": "-2",
                "positionValue": "3000000",
                "liquidationPx": "50000",
            }
        ],
        Decimal(250000),
    )
    replace_address(book, "0xabc", rows)
    feature = features_for(book, ("BTC",), {"BTC": Decimal(100)})[0]
    assert feature.net_notional == Decimal(-3000000)
    assert feature.n_accounts == 1
    assert feature.cluster_px == Decimal(50000)
    assert "whale" not in Assessment.__dataclass_fields__
    assert isinstance(rows[0], WhalePos)
