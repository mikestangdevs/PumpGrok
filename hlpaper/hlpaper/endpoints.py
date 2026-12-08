"""Fixed public URLs. The order endpoint is not on this list."""

from __future__ import annotations

INFO_URL = "https://api.hyperliquid.xyz/info"
LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
OKX_LIQUIDATION_URL = "https://www.okx.com/api/v5/public/liquidation-orders"
OKX_INSTRUMENTS_URL = "https://www.okx.com/api/v5/public/instruments"

ALLOWED_URLS = frozenset({INFO_URL, LEADERBOARD_URL, OKX_LIQUIDATION_URL, OKX_INSTRUMENTS_URL})

# Public info request types this process is allowed to send.
INFO_TYPES = frozenset(
    {
        "metaAndAssetCtxs",
        "candleSnapshot",
        "l2Book",
        "fundingHistory",
        "clearinghouseState",
    }
)
