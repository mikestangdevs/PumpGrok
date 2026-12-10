"""Official-feed parsers and the offline fallback. No network."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from hlpaper.macro_fetch import (
    claims_release_dates,
    parse_bea_releases,
    parse_bls_release_dates,
    parse_claims_exceptions,
    parse_fed_calendar_json,
    parse_fomc_decision_dates,
    parse_retail_advance_dates,
    refresh_calendar,
)

BLS = """
<table>
<tr><td>November 2026</td><td>Dec. 15, 2026</td><td>08:30 AM</td></tr>
<tr><td>December 2026</td><td>Jan. 14, 2027</td><td>08:30 AM</td></tr>
<tr><td>Footnote revised</td><td>Mar. 1, 2020</td><td>10:00 AM</td></tr>
</table>
"""

BEA = """
<h2>Year 2027</h2>
<div class="release-date">January 28</div>
<small>8:30 AM</small>
<td>GDP (Advance Estimate), 4th Quarter and Year 2026</td>
<div class="release-date">January 28</div>
<small>8:30 AM</small>
<td>Personal Income and Outlays, December 2026</td>
<div class="release-date">January 7</div>
<small>8:30 AM</small>
<td>U.S. International Trade in Goods and Services, November 2026</td>
"""

RETAIL = """
Advance Monthly Retail Trade Report
Data Month Release Date at 8:30 am
November 2026 December 16, 2026
December 2026 January 15, 2027
Monthly Retail Trade Report
October 2026 December 16, 2026
"""

FOMC = """
<h4>2027 FOMC Meetings</h4>
<div class="fomc-meeting__month"><strong>January</strong></div>
<div class="fomc-meeting__date">26-27</div>
<div class="fomc-meeting__month"><strong>October</strong></div>
<div class="fomc-meeting__date">26-27</div>
<p>Monetary Policy Strategy Meeting</p>
<div class="fomc-meeting__month"><strong>November</strong></div>
<div class="fomc-meeting__date">16-17*</div>
"""

FED = """
{"events": [
  {"month": "2026-12", "days": "11", "time": "2:00 p.m.", "type": "Speeches",
   "title": "Discussion - Governor Christopher J. Waller"},
  {"month": "2026-12", "days": "30", "time": "2:00 p.m.", "type": "FOMC",
   "title": "FOMC Minutes"},
  {"month": "2019-01", "days": "4", "time": "1:00 p.m.", "type": "Speeches",
   "title": "Old speech"}
]}
"""

CLAIMS = """
Publication Schedule
<table>
<tr><td>Wednesday, November 10, 2027</td><td>8:30 AM EST</td></tr>
<tr><td>Wednesday, November 24, 2027</td><td>8:30 AM EST</td></tr>
</table>
"""


def test_bls_keeps_eight_thirty_and_drops_other_clocks() -> None:
    assert parse_bls_release_dates(BLS) == ["2026-12-15", "2027-01-14"]


def test_bea_splits_gdp_and_pce() -> None:
    gdp, pce = parse_bea_releases(BEA)
    assert gdp == ["2027-01-28"]
    assert pce == ["2027-01-28"]


def test_retail_uses_the_advance_table_only() -> None:
    assert parse_retail_advance_dates(RETAIL) == ["2026-12-16", "2027-01-15"]


def test_fomc_parser_skips_the_strategy_meeting() -> None:
    assert parse_fomc_decision_dates(FOMC) == ["2027-01-27", "2027-11-17"]


def test_fed_json_reads_speeches_and_minutes_inside_the_window() -> None:
    speeches, minutes = parse_fed_calendar_json(FED)
    assert len(speeches) == 1
    assert speeches[0].date == "2026-12-11"
    assert speeches[0].time == "14:00"
    assert minutes[0].date == "2026-12-30"
    assert minutes[0].time == "14:00"


def test_claims_move_off_a_thursday_holiday() -> None:
    shifted = parse_claims_exceptions(CLAIMS)
    found = claims_release_dates(date(2027, 11, 1), date(2027, 11, 30), shifted)
    assert "2027-11-11" not in found
    assert "2027-11-25" not in found
    assert "2027-11-10" in found
    assert "2027-11-24" in found
    assert "2027-11-04" in found
    assert "2027-11-18" in found


def test_refresh_keeps_the_file_when_every_feed_fails(tmp_path: Path) -> None:
    path = tmp_path / "macro_calendar.yaml"
    path.write_text('events:\n  - tag: CPI\n    date: "2026-12-10"\n', encoding="utf-8")
    before = path.read_text(encoding="utf-8")

    def _fail(_url: str) -> str:
        raise OSError("down")

    result = refresh_calendar(path, _fail)
    assert result.wrote is False
    assert result.fallback is True
    assert path.read_text(encoding="utf-8") == before


def test_refresh_updates_a_parsed_tag_and_keeps_the_rest(tmp_path: Path) -> None:
    path = tmp_path / "macro_calendar.yaml"
    path.write_text(
        'events:\n  - tag: CPI\n    date: "2026-12-10"\n  - tag: NFP\n    date: "2027-01-08"\n',
        encoding="utf-8",
    )

    def _fetch(url: str) -> str:
        if url.endswith("ppi.htm"):
            return BLS
        raise OSError(url)

    result = refresh_calendar(path, _fetch)
    assert result.wrote is True
    assert "PPI" in result.updated_tags
    text = path.read_text(encoding="utf-8")
    assert "tag: CPI" in text
    assert 'date: "2026-12-10"' in text
    assert "tag: NFP" in text
    assert "tag: PPI" in text
    assert 'date: "2026-12-15"' in text
