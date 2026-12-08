"""HTTP for the three public allowlisted URLs. Redirects are refused."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from .endpoints import ALLOWED_URLS, INFO_TYPES, INFO_URL
from .errors import DataError, LiveRefused

_MAX_BYTES = 80_000_000


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise LiveRefused("redirects are refused")


def _allowed(url: str) -> None:
    base = url.split("?", 1)[0]
    if base not in ALLOWED_URLS:
        raise LiveRefused("url is not on the paper-data allowlist")


def _read(url: str, data: bytes | None, timeout: float, headers: dict[str, str]) -> object:
    _allowed(url)
    request = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data else "GET"
    )
    opener = urllib.request.build_opener(_RefuseRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:  # noqa: S310
            body = response.read(_MAX_BYTES + 1)
    except LiveRefused:
        raise
    except urllib.error.HTTPError as exc:
        raise DataError(f"http {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise DataError("network error") from exc
    if len(body) > _MAX_BYTES:
        raise DataError("response too large")
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise DataError("response was not json") from exc


class PublicClient:
    """Keyless client. It posts only allowlisted info types and GETs two public files."""

    def __init__(self, timeout: float, gap_seconds: float) -> None:
        self.timeout = timeout
        self.gap = gap_seconds
        self._last = 0.0

    def _pace(self) -> None:
        wait = self.gap - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()

    def info(self, payload: dict[str, object]) -> object:
        kind = payload.get("type")
        if kind not in INFO_TYPES:
            raise LiveRefused("info type is not on the paper-data allowlist")
        self._pace()
        raw = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json", "User-Agent": "hlpaper/0.1"}
        return _read(INFO_URL, raw, self.timeout, headers)

    def get_json(self, url: str) -> object:
        self._pace()
        headers = {"User-Agent": "hlpaper/0.1"}
        return _read(url, None, self.timeout, headers)
