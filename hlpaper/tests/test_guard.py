"""Paper-only guard: no order endpoint, no signing library, live mode exits 3."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from hlpaper.cli import main
from hlpaper.endpoints import INFO_TYPES
from hlpaper.errors import LiveRefused
from hlpaper.net import PublicClient

PACKAGE = Path(__file__).resolve().parents[1] / "hlpaper"
BANNED = (
    "hyperliquid.xyz/exchange",
    "eth_account",
    "eth_keys",
    "coincurve",
    "ecdsa",
    "nacl",
    "solders",
    "web3",
    "private_key",
    "secret_key",
    "mnemonic",
    "Keypair",
    "sign_transaction",
    "sign_message",
)
ALLOWED_INFO = {
    "metaAndAssetCtxs",
    "candleSnapshot",
    "l2Book",
    "fundingHistory",
    "clearinghouseState",
}


def test_package_source_has_no_live_surface() -> None:
    for path in sorted(PACKAGE.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for banned in BANNED:
            assert banned not in text, f"{path.name} contains {banned}"


def test_package_does_not_import_pumpgrok() -> None:
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert all(not name.startswith("pumpgrok") for name in names), path


def test_info_types_are_public_reads_only() -> None:
    assert INFO_TYPES == ALLOWED_INFO


def test_client_rejects_exchange_and_unknown_type() -> None:
    client = PublicClient(1.0, 0)
    with pytest.raises(LiveRefused):
        client.get_json("https://api.hyperliquid.xyz/exchange")
    with pytest.raises(LiveRefused):
        client.info({"type": "order"})


def test_live_mode_exits_nonzero() -> None:
    assert main(["run", "--mode", "live"]) == 3
    assert main(["run", "--mode", "LIVE"]) == 3
