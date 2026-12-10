"""US macro entry freeze. High-impact releases gate. Noisy ones are logged.

Release clocks are America/New_York, so daylight-saving shifts are handled by
zoneinfo. Each tag has its own pre/post window, both ends included. An open
position is not touched here. Dates live in the YAML calendar; official feeds
can refresh that file, and a failed fetch leaves it unchanged.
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


@dataclass(frozen=True)
class _Clock:
    hour: int
    minute: int
    gates: bool
    before_minutes: int
    after_minutes: int


# High-impact prints gate. Claims, minutes, speeches, and NFP only log.
# FOMC's after-window covers the 14:00 statement and the 14:30 press conference.
# SPEECH has no default clock; each row carries its own ET time.
_CLOCK: dict[str, _Clock] = {
    "CPI": _Clock(8, 30, True, 60, 60),
    "PPI": _Clock(8, 30, True, 60, 60),
    "PCE": _Clock(8, 30, True, 60, 60),
    "RETAIL": _Clock(8, 30, True, 60, 60),
    "GDP": _Clock(8, 30, True, 60, 60),
    "FOMC": _Clock(14, 0, True, 60, 90),
    "NFP": _Clock(8, 30, False, 60, 60),
    "CLAIMS": _Clock(8, 30, False, 30, 30),
    "MINUTES": _Clock(14, 0, False, 30, 30),
    "SPEECH": _Clock(0, 0, False, 15, 30),
}


@dataclass(frozen=True)
class MacroEvent:
    tag: str
    instant: datetime
    gates: bool
    before: timedelta = WINDOW
    after: timedelta = WINDOW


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
            "before_m": int(event.before.total_seconds() // 60),
            "after_m": int(event.after.total_seconds() // 60),
        }
        for event in events
    ]


def apply_macro(view: Assessment, events: tuple[MacroEvent, ...], now: datetime) -> Assessment:
    """Flat the entry during a gating release. Log-only tags set event_tag."""
    active = active_events(events, now)
    if not active:
        return view
    tag = _join_tags(active)
    gating = [event.tag for event in active if event.gates]
    reasons = view.reasons
    entry = view.entry
    if gating:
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
        macro_gate="+".join(gating),
    )


def active_events(events: tuple[MacroEvent, ...], now: datetime) -> tuple[MacroEvent, ...]:
    moment = _aware(now)
    return tuple(event for event in events if _covers(event, moment))


def next_event(events: tuple[MacroEvent, ...], now: datetime) -> MacroEvent | None:
    """The release still inside its window, or the next one after that.

    A gating print wins a tie with a log-only print at the same instant, so a
    Thursday claims release does not hide CPI.
    """
    moment = _aware(now)
    live = [event for event in events if event.instant + event.after >= moment]
    if not live:
        return None
    return min(live, key=_next_key)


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
            gate = view.macro_gate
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
    hour, minute, gates, before, after = _row_clock(row, tag, clock)
    local = datetime(year, month, day, hour, minute, tzinfo=ET)
    return MacroEvent(
        tag=tag, instant=local.astimezone(UTC), gates=gates, before=before, after=after
    )


def _row_clock(
    row: dict[str, object], tag: str, clock: _Clock
) -> tuple[int, int, bool, timedelta, timedelta]:
    raw_time = row.get("time")
    if raw_time not in (None, ""):
        hour, minute = _hhmm(str(raw_time))
    elif tag == "SPEECH":
        raise ValueError("SPEECH requires time HH:MM America/New_York")
    else:
        hour, minute = clock.hour, clock.minute
    gates = clock.gates
    if "gate" in row:
        gates = bool(row["gate"])
    before_m = (
        clock.before_minutes if "before_minutes" not in row else int(str(row["before_minutes"]))
    )
    after_m = clock.after_minutes if "after_minutes" not in row else int(str(row["after_minutes"]))
    if before_m < 0 or after_m < 0:
        raise ValueError("macro window minutes must be >= 0")
    return hour, minute, gates, timedelta(minutes=before_m), timedelta(minutes=after_m)


def _hhmm(text: str) -> tuple[int, int]:
    parts = text.split(":")
    if len(parts) != 2 or len(parts[0]) != 2 or len(parts[1]) != 2:
        raise ValueError(f"macro time must be HH:MM, got {text}")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValueError(f"macro time must be HH:MM, got {text}")
    return hour, minute


def _join_tags(events: tuple[MacroEvent, ...]) -> str:
    tags: list[str] = []
    for event in events:
        if not tags or tags[-1] != event.tag:
            tags.append(event.tag)
    return "+".join(tags)


def _ymd(date: str) -> tuple[int, int, int]:
    parts = date.split("-")
    if len(parts) != 3 or len(parts[0]) != 4 or len(parts[1]) != 2 or len(parts[2]) != 2:
        raise ValueError(f"macro date must be YYYY-MM-DD, got {date}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def _covers(event: MacroEvent, moment: datetime) -> bool:
    return event.instant - event.before <= moment <= event.instant + event.after


def _aware(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("macro clock requires a timezone")
    return now.astimezone(UTC)


def _sort_key(event: MacroEvent) -> tuple[datetime, str]:
    return event.instant, event.tag


def _next_key(event: MacroEvent) -> tuple[datetime, int, str]:
    return event.instant, 0 if event.gates else 1, event.tag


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
