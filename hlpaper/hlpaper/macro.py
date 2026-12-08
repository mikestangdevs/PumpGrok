"""CPI and FOMC entry freeze. NFP is logged and does not gate.

Release clocks are America/New_York, so daylight-saving shifts are handled by
zoneinfo. The window is the release instant minus 60 minutes through the
release instant plus 60 minutes, both ends included. An open position is not
touched here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from .models import Assessment

WINDOW = timedelta(minutes=60)
COVERAGE = timedelta(days=30)
ET = ZoneInfo("America/New_York")
CT = ZoneInfo("America/Chicago")

# tag -> (hour, minute, gates entries)
_CLOCK: dict[str, tuple[int, int, bool]] = {
    "CPI": (8, 30, True),
    "FOMC": (14, 0, True),
    "NFP": (8, 30, False),
}


@dataclass(frozen=True)
class MacroEvent:
    tag: str
    instant: datetime
    gates: bool


def load_calendar(path: Path) -> tuple[MacroEvent, ...]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("macro calendar must be a mapping")
    rows = raw.get("events", [])
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise ValueError("macro calendar events must be a list")
    events = tuple(sorted((_one(row) for row in rows), key=_sort_key))
    seen: set[tuple[str, datetime]] = set()
    for event in events:
        key = (event.tag, event.instant)
        if key in seen:
            raise ValueError(f"duplicate macro event {event.tag} {event.instant}")
        seen.add(key)
    return events


def digest_rows(events: tuple[MacroEvent, ...]) -> list[dict[str, object]]:
    """Stable rows mixed into the trading config hash."""
    return [
        {
            "tag": event.tag,
            "utc": event.instant.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "gate": event.gates,
        }
        for event in events
    ]


def apply_macro(view: Assessment, events: tuple[MacroEvent, ...], now: datetime) -> Assessment:
    """Flat the entry during a CPI or FOMC window. NFP only sets event_tag."""
    active = active_events(events, now)
    if not active:
        return view
    tag = "+".join(event.tag for event in active)
    reasons = view.reasons
    entry = view.entry
    if any(event.gates for event in active):
        reasons = reasons + ("macro_freeze",)
        entry = "flat"
    return Assessment(
        trend=view.trend,
        entry=entry,
        quiet=view.quiet,
        crowded=view.crowded,
        extended=view.extended,
        atr=view.atr,
        range_pos=view.range_pos,
        reasons=reasons,
        event_tag=tag,
    )


def active_events(events: tuple[MacroEvent, ...], now: datetime) -> tuple[MacroEvent, ...]:
    moment = _aware(now)
    return tuple(event for event in events if _covers(event, moment))


def next_event(events: tuple[MacroEvent, ...], now: datetime) -> MacroEvent | None:
    """The release still inside its window, or the next one after that."""
    moment = _aware(now)
    live = [event for event in events if event.instant + WINDOW >= moment]
    if not live:
        return None
    return min(live, key=_sort_key)


def coverage_short(events: tuple[MacroEvent, ...], now: datetime) -> bool:
    """True when no release remains 30 days or more ahead."""
    moment = _aware(now)
    future = [event.instant for event in events if event.instant >= moment]
    if not future:
        return True
    return max(future) - moment < COVERAGE


def status_lines(events: tuple[MacroEvent, ...], now: datetime) -> list[str]:
    nxt = next_event(events, now)
    if nxt is None:
        lines = ["macro_next: none"]
    else:
        kind = "gate" if nxt.gates else "log"
        lines = [f"macro_next: {nxt.tag} {_utc(nxt.instant)} / {_ct(nxt.instant)} CT {kind}"]
    if coverage_short(events, now):
        lines.append("macro_calendar: warning fewer than 30 days of future events remain")
    return lines


def skip_reason(view: Assessment) -> str:
    """Variant skip text. The macro token carries the gating event tag."""
    if not view.reasons:
        return "filter:flat"
    parts: list[str] = []
    for reason in view.reasons:
        if reason == "macro_freeze":
            gate = "+".join(tag for tag in view.event_tag.split("+") if tag and tag != "NFP")
            parts.append("macro_freeze:" + gate if gate else "macro_freeze")
        else:
            parts.append(reason)
    return "filter:" + ",".join(parts)


def _one(row: object) -> MacroEvent:
    if not isinstance(row, dict):
        raise ValueError("macro event must be a mapping")
    tag = str(row.get("tag", ""))
    clock = _CLOCK.get(tag)
    if clock is None:
        raise ValueError(f"unknown macro tag {tag}")
    date = str(row.get("date", ""))
    year, month, day = _ymd(date)
    hour, minute, gates = clock
    local = datetime(year, month, day, hour, minute, tzinfo=ET)
    return MacroEvent(tag=tag, instant=local.astimezone(UTC), gates=gates)


def _ymd(date: str) -> tuple[int, int, int]:
    parts = date.split("-")
    if len(parts) != 3 or len(parts[0]) != 4 or len(parts[1]) != 2 or len(parts[2]) != 2:
        raise ValueError(f"macro date must be YYYY-MM-DD, got {date}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def _covers(event: MacroEvent, moment: datetime) -> bool:
    return event.instant - WINDOW <= moment <= event.instant + WINDOW


def _aware(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("macro clock requires a timezone")
    return now.astimezone(UTC)


def _sort_key(event: MacroEvent) -> tuple[datetime, str]:
    return event.instant, event.tag


def _utc(instant: datetime) -> str:
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ct(instant: datetime) -> str:
    local = instant.astimezone(CT)
    offset = local.utcoffset() or timedelta(0)
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, rem = divmod(total, 3600)
    return local.strftime("%Y-%m-%dT%H:%M:%S") + f"{sign}{hours:02d}:{rem // 60:02d}"
