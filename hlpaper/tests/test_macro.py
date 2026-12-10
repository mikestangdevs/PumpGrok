"""CPI/FOMC window, DST conversion, NFP logging, and the calendar warning."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from hlpaper.config import load_settings
from hlpaper.ledger import Ledger
from hlpaper.macro import MacroEvent, apply_macro, load_calendar, skip_reason, status_lines
from hlpaper.models import Assessment
from hlpaper.report import render_status
from tests.support import NOW, ROOT, settings

INSTANT = datetime(2026, 12, 9, 19, 0, tzinfo=UTC)


def _view() -> Assessment:
    return Assessment(
        trend="long",
        entry="long",
        quiet=False,
        crowded="",
        extended="",
        atr=Decimal(1),
        range_pos=Decimal("0.4"),
        reasons=(),
    )


def _write(path: Path, rows: list[tuple[str, str]]) -> None:
    lines = ["events:"]
    for tag, date in rows:
        lines.append(f"  - tag: {tag}")
        lines.append(f'    date: "{date}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_window_includes_both_ends(tmp_path: Path) -> None:
    _write(tmp_path / "cal.yaml", [("FOMC", "2026-12-09")])
    event = load_calendar(tmp_path / "cal.yaml")[0]
    assert event.instant == INSTANT
    assert event.before == timedelta(minutes=60)
    assert event.after == timedelta(minutes=90)
    start = INSTANT - event.before
    end = INSTANT + event.after
    assert apply_macro(_view(), (event,), start).entry == "flat"
    assert apply_macro(_view(), (event,), end).entry == "flat"
    assert apply_macro(_view(), (event,), start - timedelta(seconds=1)).entry == "long"
    assert apply_macro(_view(), (event,), end + timedelta(seconds=1)).entry == "long"
    held = apply_macro(_view(), (event,), INSTANT)
    assert held.reasons == ("macro_freeze",)
    assert held.event_tag == "FOMC"


def test_dst_conversion_for_winter_and_summer(tmp_path: Path) -> None:
    _write(
        tmp_path / "cal.yaml",
        [("CPI", "2026-12-10"), ("CPI", "2027-07-14"), ("FOMC", "2027-06-09")],
    )
    loaded = load_calendar(tmp_path / "cal.yaml")
    events = {event.tag + event.instant.strftime("%m%d"): event for event in loaded}
    assert events["CPI1210"].instant == datetime(2026, 12, 10, 13, 30, tzinfo=UTC)
    assert events["CPI0714"].instant == datetime(2027, 7, 14, 12, 30, tzinfo=UTC)
    assert events["FOMC0609"].instant == datetime(2027, 6, 9, 18, 0, tzinfo=UTC)


def test_nfp_sets_a_tag_and_does_not_gate(tmp_path: Path) -> None:
    _write(tmp_path / "cal.yaml", [("NFP", "2027-01-08")])
    event = load_calendar(tmp_path / "cal.yaml")[0]
    assert event.gates is False
    assert event.instant == datetime(2027, 1, 8, 13, 30, tzinfo=UTC)
    out = apply_macro(_view(), (event,), event.instant)
    assert out.entry == "long"
    assert out.event_tag == "NFP"
    assert out.reasons == ()


def test_status_warns_when_the_calendar_is_empty_or_short(tmp_path: Path) -> None:
    cfg = settings(macro_events=())
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    empty = render_status(ledger, cfg, Path("no-kill"), "2026-12-05", now=NOW)
    assert "macro_next: none" in empty
    assert "macro_calendar: warning fewer than 30 days of future events remain" in empty
    soon = MacroEvent("CPI", NOW + timedelta(days=29), True)
    short = render_status(
        ledger, settings(macro_events=(soon,)), Path("no-kill"), "2026-12-05", now=NOW
    )
    assert "macro_calendar: warning" in short
    far = MacroEvent("FOMC", NOW + timedelta(days=30), True)
    covered = render_status(
        ledger, settings(macro_events=(far,)), Path("no-kill"), "2026-12-05", now=NOW
    )
    assert "macro_calendar: warning" not in covered
    assert "macro_next: FOMC" in covered
    lines = status_lines((soon, far), NOW)
    assert len(lines) == 1
    assert lines[0].startswith("macro_next: CPI")


def test_log_only_claims_do_not_hide_a_cpi_gate(tmp_path: Path) -> None:
    _write(tmp_path / "cal.yaml", [("CLAIMS", "2026-12-10"), ("CPI", "2026-12-10")])
    events = load_calendar(tmp_path / "cal.yaml")
    instant = datetime(2026, 12, 10, 13, 30, tzinfo=UTC)
    out = apply_macro(_view(), events, instant)
    assert out.entry == "flat"
    assert out.macro_gate == "CPI"
    assert out.event_tag == "CLAIMS+CPI"
    assert skip_reason(out) == "filter:macro_freeze:CPI"
    nxt = status_lines(events, instant - timedelta(hours=3))
    assert nxt[0].startswith("macro_next: CPI")


def test_speech_requires_a_clock(tmp_path: Path) -> None:
    path = tmp_path / "cal.yaml"
    path.write_text('events:\n  - tag: SPEECH\n    date: "2026-12-11"\n', encoding="utf-8")
    try:
        load_calendar(path)
    except ValueError as exc:
        assert "time" in str(exc)
    else:
        raise AssertionError("speech without a clock was accepted")


def test_shipped_calendar_matches_official_clocks() -> None:
    events = load_calendar(ROOT / "config" / "macro_calendar.yaml")
    by_tag_date = {
        (event.tag, event.instant.astimezone(UTC).strftime("%Y-%m-%d")): event for event in events
    }
    assert by_tag_date[("FOMC", "2026-12-09")].instant == datetime(2026, 12, 9, 19, 0, tzinfo=UTC)
    assert by_tag_date[("CPI", "2026-12-10")].instant == datetime(2026, 12, 10, 13, 30, tzinfo=UTC)
    assert by_tag_date[("CPI", "2027-01-13")].gates is True
    assert by_tag_date[("CPI", "2027-02-11")].gates is True
    assert by_tag_date[("CPI", "2027-03-10")].gates is True
    assert by_tag_date[("NFP", "2027-01-08")].gates is False
    assert by_tag_date[("NFP", "2027-02-05")].gates is False
    assert by_tag_date[("NFP", "2027-03-05")].gates is False
    assert ("FOMC", "2027-01-27") in by_tag_date
    assert ("FOMC", "2027-11-17") in by_tag_date
    assert ("FOMC", "2027-10-27") not in by_tag_date
    assert by_tag_date[("FOMC", "2026-12-09")].after == timedelta(minutes=90)
    assert by_tag_date[("CPI", "2026-12-10")].after == timedelta(minutes=60)
    assert by_tag_date[("PPI", "2026-12-15")].instant == datetime(2026, 12, 15, 13, 30, tzinfo=UTC)
    assert by_tag_date[("PPI", "2026-12-15")].gates is True
    assert by_tag_date[("RETAIL", "2026-12-16")].gates is True
    assert by_tag_date[("PCE", "2026-12-23")].instant == datetime(2026, 12, 23, 13, 30, tzinfo=UTC)
    assert by_tag_date[("GDP", "2026-12-23")].gates is True
    assert by_tag_date[("GDP", "2027-01-28")].gates is True
    assert by_tag_date[("MINUTES", "2026-12-30")].gates is False
    assert by_tag_date[("MINUTES", "2026-12-30")].instant == datetime(
        2026, 12, 30, 19, 0, tzinfo=UTC
    )
    assert by_tag_date[("CLAIMS", "2026-12-17")].gates is False
    speeches = [event for event in events if event.tag == "SPEECH"]
    assert [event.instant for event in speeches] == [
        datetime(2026, 12, 11, 19, 0, tzinfo=UTC),
        datetime(2026, 12, 11, 19, 15, tzinfo=UTC),
    ]
    assert all(event.gates is False for event in speeches)
    cpi_instant = datetime(2026, 12, 10, 13, 30, tzinfo=UTC)
    later = [event for event in events if event.gates and event.instant > cpi_instant]
    assert later[0].tag == "PPI"
    assert ("CLAIMS", "2027-11-11") not in by_tag_date
    assert ("CLAIMS", "2027-11-10") in by_tag_date
    cfg = load_settings(ROOT / "config" / "default.yaml")
    text = "\n".join(status_lines(cfg.macro_events, NOW))
    assert "macro_next: FOMC 2026-12-09T19:00:00Z / 2026-12-09T13:00:00-06:00 CT gate" in text
    assert "warning" not in text
