"""Smart-wallet book. An unlisted wallet is logged and adds no weight."""

from __future__ import annotations

from decimal import Decimal

from pumpgrok.funnel.smart_wallets import (
    SmartWalletBook,
    current_wallet_book,
    install_wallet_book,
    note_smart_wallet,
)

_LISTED = "Wallet1111111111111111111111111111111111111"
_OTHER = "Wallet2222222222222222222222222222222222222"
_MINT = "Mint111111111111111111111111111111111111111"


def test_listed_wallets_add_weight_until_one_sells_or_the_cap_binds() -> None:
    book = SmartWalletBook((_LISTED, _OTHER), per_wallet=Decimal("0.4"), cap=Decimal("0.5"))
    book.submit("  ", _MINT, selling=False)
    book.submit(_LISTED, _MINT, selling=False)
    book.submit(_OTHER, _MINT, selling=False)
    book.submit("not-listed", _MINT, selling=False)
    assert book.inside(_MINT) == 2
    assert book.selling(_MINT) == 0
    assert book.weight(_MINT) == Decimal("0.5")

    book.submit(_LISTED, _MINT, selling=True)
    assert book.inside(_MINT) == 1
    assert book.selling(_MINT) == 1
    assert book.weight(_MINT) == Decimal(0)
    hits = book.take_hits()
    assert [hit.wallet for hit in hits] == [_LISTED, _OTHER, "not-listed", _LISTED]
    assert book.take_hits() == ()


def test_note_smart_wallet_uses_the_installed_book() -> None:
    book = SmartWalletBook((_LISTED,), per_wallet=Decimal("0.1"), cap=Decimal("0.2"))
    install_wallet_book(book)
    try:
        note_smart_wallet(f"  {_LISTED}\n", _MINT, selling=False)
        assert current_wallet_book() is book
        assert book.inside(_MINT) == 1
        assert book.weight("absent") == Decimal(0)
    finally:
        install_wallet_book(SmartWalletBook((), per_wallet=Decimal(0), cap=Decimal(0)))
