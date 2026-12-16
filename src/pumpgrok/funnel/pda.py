"""Pump AMM pool address, derived locally. No RPC and no key."""

from __future__ import annotations

import hashlib

__all__ = ["derive_pool", "parse_pool_accounts", "program_address"]

_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_P = 2**255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)
_PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
_AMM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
_WSOL = "So11111111111111111111111111111111111111112"


def derive_pool(mint: str) -> str | None:
    """Canonical pump AMM pool for a mint quoted in WSOL. None if the mint is not base58."""
    mint_bytes = _b58decode(mint)
    wsol = _b58decode(_WSOL)
    pump = _b58decode(_PUMP)
    amm = _b58decode(_AMM)
    if not all(item and len(item) == 32 for item in (mint_bytes, wsol, pump, amm)):
        return None
    assert mint_bytes is not None and wsol is not None and pump is not None and amm is not None
    authority, _bump = program_address([b"pool-authority", mint_bytes], pump)
    pool, _pool_bump = program_address(
        [b"pool", (0).to_bytes(2, "little"), authority, mint_bytes, wsol],
        amm,
    )
    return _b58encode(pool)


def program_address(seeds: list[bytes], program: bytes) -> tuple[bytes, int]:
    """findProgramAddress. The bump is the first hash that is not an ed25519 point."""
    for bump in range(255, -1, -1):
        digest = hashlib.sha256(
            b"".join([*seeds, bytes([bump]), program, b"ProgramDerivedAddress"])
        ).digest()
        if not _on_curve(digest):
            return digest, bump
    raise RuntimeError("pump pool address was not found")


def _on_curve(point: bytes) -> bool:
    if len(point) != 32:
        return False
    y_full = int.from_bytes(point, "little")
    parity = (y_full >> 255) & 1
    y = y_full & ((1 << 255) - 1)
    if y >= _P:
        return False
    y2 = y * y % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P
    x2 = u * pow(v, _P - 2, _P) % _P
    if x2 == 0:
        return parity == 0
    if pow(x2, (_P - 1) // 2, _P) != 1:
        return False
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _I % _P
    if (x * x - x2) % _P != 0:
        return False
    if (x & 1) != parity:
        x = _P - x
    return True


def _b58decode(text: str) -> bytes | None:
    if not text or any(char not in _ALPHABET for char in text):
        return None
    number = 0
    for char in text:
        number = number * 58 + _ALPHABET.index(char)
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\x00" * pad + body


def parse_pool_accounts(raw: bytes) -> tuple[str, str] | None:
    """LP mint and pool quote token account from a 301-byte pump AMM pool."""
    if len(raw) < 211:
        return None
    return _b58encode(raw[107:139]), _b58encode(raw[171:203])


def _b58encode(raw: bytes) -> str:
    number = int.from_bytes(raw, "big")
    chars = ""
    while number:
        number, rem = divmod(number, 58)
        chars = _ALPHABET[rem] + chars
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    return "1" * pad + (chars or "")
