"""Refresh the macro YAML from official public calendars.

MarketWatch is not a source. Each feed is parsed on its own. A feed that fails
to download or yields no rows leaves that tag untouched in the YAML file. If
every feed fails, the file is not rewritten.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, timedelta
from html import unescape
from pathlib import Path

import yaml

CPI_URL = "https://www.bls.gov/schedule/news_release/cpi.htm"
PPI_URL = "https://www.bls.gov/schedule/news_release/ppi.htm"
NFP_URL = "https://www.bls.gov/schedule/news_release/empsit.htm"
BEA_URLS = (
    "https://www.bea.gov/news/schedule",
    "https://www.bea.gov/news/schedule/next-year",
)
RETAIL_URL = "https://www.census.gov/retail/release_schedule.html"
FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
FED_JSON_URL = "https://www.federalreserve.gov/json/calendar.json"
CLAIMS_URL = "https://oui.doleta.gov/unemploy/claims_arch.asp"

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_BLS_DATE = re.compile(
    r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+(\d{1,2}),\s+(\d{4})",
    re.I,
)
_HEADER = """\
# High-impact US releases gate entries. Lower-impact ones are logged only.
# Clocks are America/New_York and applied in code from the tag, unless a row
# sets time. Windows: CPI PPI PCE RETAIL GDP 60/60, FOMC 60/90 (statement plus
# press conference), NFP 60/60 log, CLAIMS and MINUTES 30/30 log, SPEECH 15/30 log.
#
# Offline source of truth. scripts/refresh_macro_calendar.py rewrites a tag
# only when that official feed parses. A failed fetch leaves this file as-is.
# MarketWatch is not a source.
#
# CPI PPI NFP: BLS schedule pages (08:30 ET).
#   https://www.bls.gov/schedule/news_release/cpi.htm
#   https://www.bls.gov/schedule/news_release/ppi.htm
#   https://www.bls.gov/schedule/news_release/empsit.htm
# PCE and GDP: BEA Personal Income and Outlays, and GDP estimates (08:30 ET).
#   https://www.bea.gov/news/schedule
#   https://www.bea.gov/news/schedule/next-year
# Retail: Census advance monthly retail sales (08:30 ET).
#   https://www.census.gov/retail/release_schedule.html
# FOMC rate decision: second day, 14:00 ET.
#   https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
#   2027 dates are tentative until the Fed confirms each one.
#   October 26-27 2027 is a strategy meeting, not a statement day.
# FOMC minutes: 14:00 ET. 2026-12-30 is in
#   https://www.federalreserve.gov/json/calendar.json
#   Later minutes are decision day plus 21 days, the Fed's three-week rule,
#   until calendar.json lists that release.
# Claims: Thursday 08:30 ET, or the Wednesday DOL lists when Thursday is a holiday.
#   https://oui.doleta.gov/unemploy/claims_arch.asp
# Speeches: Board calendar JSON, log only. Time is America/New_York.
"""


@dataclass(frozen=True)
class CalendarRow:
    tag: str
    date: str
    time: str = ""
    note: str = ""


@dataclass(frozen=True)
class RefreshResult:
    wrote: bool
    fallback: bool
    updated_tags: tuple[str, ...]
    message: str


def urllib_fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "hlpaper-macro-refresh/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read().decode("utf-8-sig", errors="replace")
    except urllib.error.URLError as exc:
        raise OSError(str(exc)) from exc


def refresh_calendar(path: Path, fetch) -> RefreshResult:
    """Merge successful feeds into `path`. Never clears a tag on failure."""
    rows = read_rows(path)
    updated: list[str] = []
    for tag, loader in _loaders():
        try:
            fetched = loader(fetch)
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            continue
        if not fetched:
            continue
        before = {(row.tag, row.date, row.time, row.note) for row in rows}
        rows = _merge_tag(rows, tag, fetched)
        after = {(row.tag, row.date, row.time, row.note) for row in rows}
        for key in sorted(after.symmetric_difference(before)):
            if key[0] not in updated:
                updated.append(key[0])
    if not updated:
        return RefreshResult(False, True, (), "macro calendar unchanged; feeds unavailable")
    path.write_text(render_calendar(rows), encoding="utf-8")
    names = ", ".join(updated)
    return RefreshResult(True, False, tuple(updated), f"macro calendar updated: {names}")


def read_rows(path: Path) -> list[CalendarRow]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("macro calendar must be a mapping")
    events = raw.get("events") or []
    if not isinstance(events, list):
        raise ValueError("macro calendar events must be a list")
    rows: list[CalendarRow] = []
    for item in events:
        if not isinstance(item, dict):
            raise ValueError("macro event must be a mapping")
        rows.append(
            CalendarRow(
                tag=str(item.get("tag", "")),
                date=str(item.get("date", "")),
                time=str(item.get("time", "") or ""),
                note=str(item.get("note", "") or ""),
            )
        )
    return rows


def render_calendar(rows: list[CalendarRow]) -> str:
    ordered = sorted(rows, key=lambda row: (row.date, row.time, row.tag, row.note))
    lines = [_HEADER.rstrip("\n"), "events:"]
    for row in ordered:
        lines.append(f"  - tag: {row.tag}")
        lines.append(f'    date: "{row.date}"')
        if row.time:
            lines.append(f'    time: "{row.time}"')
        if row.note:
            lines.append(f"    note: {json.dumps(row.note)}")
    return "\n".join(lines) + "\n"


def parse_bls_release_dates(text: str) -> list[str]:
    """Release dates whose nearby text says 8:30, as YYYY-MM-DD."""
    found: list[str] = []
    for match in _BLS_DATE.finditer(text):
        window = text[max(0, match.start() - 48) : match.end() + 48]
        if not re.search(r"0?8:30", window):
            continue
        month = _MONTHS[match.group(1)[:3].lower()]
        found.append(date(int(match.group(3)), month, int(match.group(2))).isoformat())
    return sorted(set(found))


def parse_bea_releases(text: str) -> tuple[list[str], list[str]]:
    """GDP estimate dates and Personal Income and Outlays (PCE) dates."""
    year_match = re.search(r"Year\s+(20\d{2})", text)
    default_year = int(year_match.group(1)) if year_match else 0
    gdp: list[str] = []
    pce: list[str] = []
    html_row = re.compile(
        r'class="release-date">([A-Za-z]+)\s+(\d{1,2})</div>\s*'
        r"<small[^>]*>\s*\d{1,2}:\d{2}\s*[AP]M\s*</small>"
        r'.{0,1500}?class="release-title[^"]*"[^>]*>\s*([^<]+)',
        re.S,
    )
    if default_year and "release-title" in text:
        for match in html_row.finditer(text):
            iso = _iso(default_year, match.group(1), int(match.group(2)))
            title = " ".join(unescape(match.group(3)).split())
            _classify_bea(title, iso, gdp, pce)
        return sorted(set(gdp)), sorted(set(pce))
    plain = re.sub(r"<[^>]+>", "\n", text)
    plain = unescape(plain)
    pending_date = ""
    for raw_line in plain.splitlines():
        line = " ".join(raw_line.split())
        if not line:
            continue
        stamped = re.match(
            r"(January|February|March|April|May|June|July|August|September|"
            r"October|November|December)\s+(\d{1,2})(?:\s+\d{1,2}:\d{2}\s*[AP]M)?\s+(.+)",
            line,
        )
        if stamped and default_year:
            title = stamped.group(3)
            iso = _iso(default_year, stamped.group(1), int(stamped.group(2)))
            _classify_bea(title, iso, gdp, pce)
            pending_date = ""
            continue
        dated = re.match(
            r"(January|February|March|April|May|June|July|August|September|"
            r"October|November|December)\s+(\d{1,2})$",
            line,
        )
        if dated and default_year:
            pending_date = _iso(default_year, dated.group(1), int(dated.group(2)))
            continue
        if pending_date and not re.fullmatch(r"\d{1,2}:\d{2}\s*[AP]M", line):
            _classify_bea(line, pending_date, gdp, pce)
            pending_date = ""
    return sorted(set(gdp)), sorted(set(pce))


def parse_retail_advance_dates(text: str) -> list[str]:
    plain = re.sub(r"<[^>]+>", " ", text)
    plain = re.sub(r"\s+", " ", unescape(plain))
    start = plain.find("Advance Monthly Retail Trade Report")
    if start < 0:
        return []
    end = plain.find("Monthly Retail Trade Report", start + 10)
    chunk = plain[start : end if end > start else start + 5000]
    months = "|".join(_MONTH_NAMES)
    pair = re.compile(rf"(?:{months})\s+\d{{4}}\s+({months})\s+(\d{{1,2}}),\s+(\d{{4}})")
    found = [
        date(
            int(match.group(3)), _MONTHS[match.group(1)[:3].lower()], int(match.group(2))
        ).isoformat()
        for match in pair.finditer(chunk)
    ]
    return sorted(set(found))


def parse_fomc_decision_dates(text: str) -> list[str]:
    """Second day of each two-day meeting. Strategy meetings are skipped."""
    found: list[str] = []
    parts = re.split(r"(\d{4}) FOMC Meetings", text)
    # [preamble, year, body, year, body, ...]
    for index in range(1, len(parts), 2):
        year = int(parts[index])
        body = parts[index + 1] if index + 1 < len(parts) else ""
        starts = list(re.finditer(r"<strong>([A-Za-z]+)</strong>", body))
        for slot, match in enumerate(starts):
            month_name = match.group(1)
            if month_name not in _MONTHS and month_name.lower()[:3] not in _MONTHS:
                continue
            end = starts[slot + 1].start() if slot + 1 < len(starts) else match.end() + 1400
            window = body[match.end() : end]
            date_match = re.search(r"fomc-meeting__date[^>]*>\s*([^<]+)<", window)
            if date_match is None:
                continue
            if "Monetary Policy Strategy Meeting" in window or "notation vote" in window.lower():
                continue
            decision = _decision_day(year, month_name, date_match.group(1))
            if decision is not None:
                found.append(decision.isoformat())
    return sorted(set(found))


def parse_fed_calendar_json(
    text: str,
    *,
    start: date = date(2026, 12, 1),
    end: date = date(2027, 12, 31),
) -> tuple[list[CalendarRow], list[CalendarRow]]:
    """Speeches and FOMC minutes from the Board calendar JSON."""
    payload = json.loads(text.lstrip("\ufeff"))
    events = payload.get("events") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        raise ValueError("fed calendar json has no events")
    speeches: list[CalendarRow] = []
    minutes: list[CalendarRow] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        when = _fed_instant(event)
        if when is None:
            continue
        day, clock = when
        if day < start or day > end:
            continue
        title = unescape(re.sub(r"<[^>]+>", " ", str(event.get("title") or "")))
        title = " ".join(title.split())
        kind = str(event.get("type") or "")
        if kind == "Speeches":
            speeches.append(CalendarRow("SPEECH", day.isoformat(), clock, title))
        elif kind == "FOMC" and title.startswith("FOMC Minutes"):
            minutes.append(CalendarRow("MINUTES", day.isoformat(), clock))
    return speeches, minutes


def parse_claims_exceptions(text: str) -> set[date]:
    """Non-Thursday release dates listed by DOL."""
    found: set[date] = set()
    pattern = re.compile(
        r"(Monday|Tuesday|Wednesday|Thursday|Friday),\s+([A-Za-z]+)\s+(\d{1,2}),\s+(\d{4})"
    )
    for match in pattern.finditer(unescape(text)):
        month = _MONTHS.get(match.group(2)[:3].lower())
        if month is None:
            continue
        found.add(date(int(match.group(4)), month, int(match.group(3))))
    return found


def claims_release_dates(start: date, end: date, shifted: set[date]) -> list[str]:
    """Thursdays in range, moved to the DOL exception date when one is listed."""
    suppressed: set[date] = set()
    for item in shifted:
        if item.weekday() == 3:
            continue
        offset = (3 - item.weekday()) % 7
        suppressed.add(item + timedelta(days=offset))
    cursor = start
    while cursor.weekday() != 3:
        cursor += timedelta(days=1)
    found: set[date] = set()
    while cursor <= end:
        if cursor not in suppressed:
            found.add(cursor)
        cursor += timedelta(days=7)
    found.update(item for item in shifted if start <= item <= end and item.weekday() != 3)
    return sorted(item.isoformat() for item in found)


def minutes_from_decisions(decisions: list[str], known: list[CalendarRow]) -> list[CalendarRow]:
    """Fill minutes the Fed has not published yet: decision day plus 21 days, 14:00 ET."""
    have = {row.date for row in known}
    rows = list(known)
    for raw in decisions:
        decision = date.fromisoformat(raw)
        release = (decision + timedelta(days=21)).isoformat()
        if release in have:
            continue
        rows.append(CalendarRow("MINUTES", release, "14:00"))
        have.add(release)
    return rows


def _loaders():
    def dates(tag: str, values: list[str]) -> list[CalendarRow]:
        return [CalendarRow(tag, value) for value in sorted(set(values))]

    def cpi(fetch) -> list[CalendarRow]:
        return dates("CPI", _from_window(parse_bls_release_dates(fetch(CPI_URL))))

    def ppi(fetch) -> list[CalendarRow]:
        return dates("PPI", _from_window(parse_bls_release_dates(fetch(PPI_URL))))

    def nfp(fetch) -> list[CalendarRow]:
        return dates("NFP", _from_window(parse_bls_release_dates(fetch(NFP_URL))))

    def bea(fetch) -> list[CalendarRow]:
        gdp: list[str] = []
        pce: list[str] = []
        ok = False
        for url in BEA_URLS:
            try:
                more_gdp, more_pce = parse_bea_releases(fetch(url))
            except (OSError, ValueError, TypeError):
                continue
            if more_gdp or more_pce:
                ok = True
            gdp.extend(more_gdp)
            pce.extend(more_pce)
        if not ok:
            raise OSError("bea schedule unavailable")
        return dates("GDP", _from_window(gdp)) + dates("PCE", _from_window(pce))

    def retail(fetch) -> list[CalendarRow]:
        return dates("RETAIL", _from_window(parse_retail_advance_dates(fetch(RETAIL_URL))))

    def fomc(fetch) -> list[CalendarRow]:
        return dates("FOMC", _from_window(parse_fomc_decision_dates(fetch(FOMC_URL))))

    def fed(fetch) -> list[CalendarRow]:
        speeches, minutes = parse_fed_calendar_json(fetch(FED_JSON_URL))
        # Minutes beyond the JSON window stay in the YAML via _merge_tag.
        return speeches + minutes

    def claims(fetch) -> list[CalendarRow]:
        shifted = parse_claims_exceptions(fetch(CLAIMS_URL))
        values = claims_release_dates(date(2026, 12, 1), date(2027, 12, 31), shifted)
        return dates("CLAIMS", values)

    return (
        ("CPI", cpi),
        ("PPI", ppi),
        ("NFP", nfp),
        ("GDP", bea),
        ("RETAIL", retail),
        ("FOMC", fomc),
        ("SPEECH", fed),
        ("CLAIMS", claims),
    )


def _merge_tag(rows: list[CalendarRow], tag: str, fetched: list[CalendarRow]) -> list[CalendarRow]:
    """Replace fetched tags. Keep later YAML rows the feed has not reached yet.

    `fetched` may contain more than one tag (BEA returns GDP and PCE, the Fed
    JSON returns speeches and minutes). Each of those tags is merged on its own.
    """
    by_tag: dict[str, list[CalendarRow]] = {}
    for row in fetched:
        by_tag.setdefault(row.tag, []).append(row)
    if tag not in by_tag and len(by_tag) == 1:
        by_tag = {tag: fetched}
    merged = list(rows)
    for name, incoming in by_tag.items():
        max_date = max(row.date for row in incoming)
        merged = [row for row in merged if row.tag != name or row.date > max_date]
        merged.extend(incoming)
    return merged


def _classify_bea(title: str, iso: str, gdp: list[str], pce: list[str]) -> None:
    if title.startswith("Personal Income and Outlays"):
        pce.append(iso)
    elif title.startswith("GDP") or title.startswith("Gross Domestic Product"):
        gdp.append(iso)


def _from_window(values: list[str], start: str = "2026-12-01") -> list[str]:
    return sorted({value for value in values if value >= start})


def _iso(year: int, month_name: str, day: int) -> str:
    return date(year, _MONTHS[month_name[:3].lower()], day).isoformat()


def _decision_day(year: int, month_name: str, raw: str) -> date | None:
    text = raw.replace("*", "").strip()
    if not text or not text[0].isdigit():
        return None
    parts = text.split("-")
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    month = _MONTHS[month_name[:3].lower()]
    end = numbers[-1]
    if len(numbers) == 2 and numbers[1] < numbers[0]:
        month = 1 if month == 12 else month + 1
        if month == 1:
            year += 1
    return date(year, month, end)


def _fed_instant(event: dict[str, object]) -> tuple[date, str] | None:
    month = str(event.get("month") or "")
    if len(month) != 7 or month[4] != "-":
        return None
    year_s, month_s = month.split("-")
    days = str(event.get("days") or "")
    last = days.replace("*", "").split("-")[-1].strip()
    if not last.isdigit():
        return None
    clock = _fed_clock(str(event.get("time") or ""))
    if clock is None:
        return None
    return date(int(year_s), int(month_s), int(last)), clock


def _fed_clock(text: str) -> str | None:
    match = re.search(r"(\d{1,2}):(\d{2})\s*([ap])\.?m\.?", text.strip(), re.I)
    if match is None:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    if match.group(3).lower() == "p" and hour != 12:
        hour += 12
    if match.group(3).lower() == "a" and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def main(argv: list[str] | None = None) -> int:
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(__file__).resolve().parents[1]
    path = Path(args[0]) if args else root / "config" / "macro_calendar.yaml"
    result = refresh_calendar(path, urllib_fetch)
    sys.stdout.write(result.message + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
