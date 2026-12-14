"""Public HTTP. Redirects are refused. Only the info endpoint and the channel page."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import cast

INFO_URL = "https://api.hyperliquid.xyz/info"
CHANNEL_URL = "https://t.me/s/oi_detector"
INFO_TYPES = frozenset({"meta", "candleSnapshot", "fundingHistory"})
_MAX_BYTES = 20_000_000
_UA_INFO = "oishadow/0.1"
_UA_PAGE = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"


class Refused(Exception):
    """The URL or info type is outside the public paper allowlist."""


class DataError(Exception):
    """A public read failed or the body was not usable."""


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise Refused("redirects are refused")


def allowed_url(url: str) -> None:
    base = url.split("?", 1)[0]
    if base not in {INFO_URL, CHANNEL_URL}:
        raise Refused("url is not on the paper-data allowlist")


def read_body(url: str, data: bytes | None, timeout: float, headers: dict[str, str]) -> bytes:
    allowed_url(url)
    request = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data else "GET"
    )
    opener = urllib.request.build_opener(_RefuseRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            body = cast(bytes, response.read(_MAX_BYTES + 1))
    except Refused:
        raise
    except urllib.error.HTTPError as exc:
        raise DataError(f"http {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise DataError("network error") from exc
    if len(body) > _MAX_BYTES:
        raise DataError("response too large")
    return body


def read_json(url: str, payload: dict[str, object], timeout: float) -> object:
    raw = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json", "User-Agent": _UA_INFO}
    body = read_body(url, raw, timeout, headers)
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise DataError("response was not json") from exc


def read_text(url: str, timeout: float) -> str:
    body = read_body(url, None, timeout, {"User-Agent": _UA_PAGE})
    return body.decode("utf-8", errors="replace")


class Pacer:
    def __init__(self, gap_seconds: float) -> None:
        self.gap = gap_seconds
        self._last = 0.0

    def wait(self) -> None:
        if self._last:
            delay = self.gap - (time.monotonic() - self._last)
            if delay > 0:
                time.sleep(delay)
        self._last = time.monotonic()
