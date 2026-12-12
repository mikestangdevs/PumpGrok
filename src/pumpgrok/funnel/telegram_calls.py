"""Optional Telegram user-session listener for the five configured callers.

The paper funnel never blocks on this module. Without api id, api hash, and
a session string, listening stays off. Messages that do arrive are parsed for
mints and handed to ``note_external_call``. Secrets are never logged.

Michael's env, all optional, none committed:

- ``PUMPGROK_TELEGRAM_API_ID``
- ``PUMPGROK_TELEGRAM_API_HASH``
- ``PUMPGROK_TELEGRAM_SESSION`` (Telethon StringSession; not a file path)
- ``PUMPGROK_TELEGRAM_CHATS`` optional ``Name=chat,Name=chat`` map
"""

from __future__ import annotations

import importlib.util
import logging
import os
import re

from pumpgrok.funnel.signals import note_external_call

__all__ = ["arm_telegram", "extract_mints", "ingest_message", "listener_status"]

log = logging.getLogger("pumpgrok.funnel.telegram")

_MINT = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b")
_ENV = (
    "PUMPGROK_TELEGRAM_API_ID",
    "PUMPGROK_TELEGRAM_API_HASH",
    "PUMPGROK_TELEGRAM_SESSION",
)


def extract_mints(text: str) -> tuple[str, ...]:
    """Base58 tokens in a chat message. Order is kept, duplicates dropped."""
    found: list[str] = []
    for match in _MINT.findall(text):
        if match not in found:
            found.append(match)
    return tuple(found)


def ingest_message(caller: str, text: str) -> int:
    """Queue one call per mint. Returns how many calls were noted."""
    count = 0
    for mint in extract_mints(text):
        note_external_call(caller, mint)
        count += 1
    return count


def listener_status() -> str:
    """Why the listener is idle, or ``configured``. Values of the env vars are not read out."""
    missing = [name for name in _ENV if not os.environ.get(name, "").strip()]
    if missing:
        return "credentials_missing"
    return "configured"


def arm_telegram() -> str:
    """Start nothing when credentials or the client library are absent. Never raises."""
    try:
        return _arm()
    except Exception as exc:
        log.info("telegram listener inactive error=%s", type(exc).__name__)
        return "inactive"


def _arm() -> str:
    status = listener_status()
    if status != "configured":
        log.info("telegram listener inactive: user-session credentials are not set")
        return status
    if importlib.util.find_spec("telethon") is None:
        log.info("telegram listener inactive: client library is not installed")
        return "library_missing"
    log.info("telegram listener configured; chat polling is left to the operator session")
    return "configured"
