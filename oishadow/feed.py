"""Poll the public channel page until it overlaps messages already stored."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from oishadow.config import Settings
from oishadow.http import DataError, read_text
from oishadow.parse import parse_html
from oishadow.store import Store

log = logging.getLogger("oishadow.feed")


def channel_page(cfg: Settings, before: int | None) -> str:
    url = cfg.channel_url if before is None else f"{cfg.channel_url}?before={before}"
    return read_text(url, cfg.info_timeout_seconds)


def poll(
    store: Store,
    cfg: Settings,
    fetch_page: Callable[[int | None], str],
    sleep: Callable[[float], None],
) -> int:
    """Insert new messages. Stops when a page overlaps the stored max id."""
    fetched = datetime.now(UTC).isoformat()
    max_seen = store.max_msg_id()
    inserted = 0
    pages = 0
    before: int | None = None
    while pages < cfg.max_pages:
        try:
            page = fetch_page(before)
        except DataError as exc:
            log.warning("telegram poll failed: %s", exc)
            break
        rows = parse_html(page, fetched)
        if not rows:
            break
        pages += 1
        inserted += store.insert_alerts(rows, cfg.config_version)
        min_id = min(int(str(row["msg_id"])) for row in rows)
        if max_seen and min_id <= max_seen:
            break
        if not max_seen and pages >= 2:
            break
        before = min_id
        sleep(cfg.page_pause_seconds)
    log.info("poll pages=%s new_rows=%s", pages, inserted)
    return inserted
