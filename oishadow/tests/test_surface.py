from __future__ import annotations

from pathlib import Path

_BANNED = (
    "/exchange",
    "wallet_private",
    "private_key",
    "sign_transaction",
    "place_order",
    "seed_phrase",
)


def test_package_source_has_no_order_path() -> None:
    root = Path(__file__).resolve().parents[1]
    files = list(root.glob("*.py"))
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        for word in _BANNED:
            assert word not in text, f"{path.name} contains {word}"
