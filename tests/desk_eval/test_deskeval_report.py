"""Fixture ledgers shaped like the three paper schemas, checked against hand totals."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from deskeval.cli import main
from deskeval.errors import LedgerError
from deskeval.ledgers import read_hlpaper, read_oishadow, read_pumpgrok
from deskeval.metrics import evaluate_desk
from deskeval.readonly import open_readonly

_S0 = (
    Decimal(10),
    Decimal(-2),
    Decimal(5),
    Decimal(-1),
    Decimal(8),
    Decimal(-4),
    Decimal(1),
    Decimal(3),
)


def test_pumpgrok_book_matches_hand_totals(tmp_path: Path) -> None:
    path = _pump_ledger(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    books = _books("pumpgrok", path)
    s0 = books["s0"]
    # 20/8 = 2.5. Drop winners 10, 8, 5 and the rest average -0.6. Drawdown under the
    # peak of 20 lands at 16, a gap of 4. Each close carries 1 of fees and 1 of slippage,
    # so 2x subtracts 2 (mean 0.5) and 3x subtracts 4 (mean -1.5).
    assert s0.closes == 8
    assert s0.expectancy == Decimal("2.5")
    assert s0.expectancy_without_top3 == Decimal("-0.6")
    assert s0.max_drawdown == Decimal(4)
    assert s0.expectancy_cost_2x == Decimal("0.5")
    assert s0.expectancy_cost_3x == Decimal("-1.5")
    assert s0.cost_stress_2x == "pass"
    assert s0.cost_stress_3x == "fail"
    assert s0.trials == 5
    assert s0.survives_trials == "no"
    assert s0.drift == "insufficient"
    assert s0.benchmark_note == "n/a"
    assert s0.reconciliation == "ok"
    returns = [float(pnl) / 100 for pnl in _S0]
    mean = sum(returns) / len(returns)
    variance = sum((item - mean) ** 2 for item in returns) / (len(returns) - 1)
    assert s0.sharpe_per_close == pytest.approx(mean / variance**0.5)
    assert books["s1"].expectancy == Decimal(1)
    assert books["s1"].expectancy_without_top3 == Decimal(-2)
    assert books["s1"].max_drawdown == Decimal(2)
    assert books["s1"].trials == 5
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_hlpaper_and_oishadow_match_hand_totals(tmp_path: Path) -> None:
    hl = _hl_ledger(tmp_path)
    oi = _oi_ledger(tmp_path)
    hl_before = hashlib.sha256(hl.read_bytes()).hexdigest()
    oi_before = hashlib.sha256(oi.read_bytes()).hexdigest()
    variant = _books("hlpaper", hl)["3x"]
    # (5 + -1) / 2 = 2. The only winner is 5, so the remainder is -1.
    # Equity 5 then 4, drawdown 1. Fee 0.5 a close: 2x mean 1.5, 3x mean 1.
    assert variant.expectancy == Decimal(2)
    assert variant.expectancy_without_top3 == Decimal(-1)
    assert variant.max_drawdown == Decimal(1)
    assert variant.expectancy_cost_2x == Decimal("1.5")
    assert variant.expectancy_cost_3x == Decimal(1)
    assert variant.cost_stress_2x == "pass"
    assert variant.cost_stress_3x == "pass"
    assert variant.trials == 2
    assert variant.benchmark == Decimal("0.1")
    assert variant.reconciliation == "ok"
    tiered = _books("oishadow", oi)["4h-tiered"]
    flat = _books("oishadow", oi)["4h-flat"]
    # Tiered pnls 5 and -1 on notional 1000 with 10 bps of fees (1 dollar).
    # 2x mean is 1. 3x mean is 0, which fails the strict > 0 check.
    assert tiered.expectancy == Decimal(2)
    assert tiered.expectancy_without_top3 == Decimal(-1)
    assert tiered.expectancy_cost_2x == Decimal(1)
    assert tiered.expectancy_cost_3x == Decimal(0)
    assert tiered.cost_stress_2x == "pass"
    assert tiered.cost_stress_3x == "fail"
    assert tiered.benchmark == Decimal("0.1")
    assert tiered.trials == 5
    assert tiered.reconciliation == "skipped (no open-positions table)"
    assert flat.expectancy == Decimal(1)
    assert flat.expectancy_cost_2x == Decimal("0.5")
    assert flat.expectancy_cost_3x == Decimal(0)
    day = _books("oishadow", oi)["24h-tiered"]
    assert day.expectancy == Decimal(0)
    assert day.benchmark is None
    assert day.benchmark_note == "skipped (no price data)"
    assert hashlib.sha256(hl.read_bytes()).hexdigest() == hl_before
    assert hashlib.sha256(oi.read_bytes()).hexdigest() == oi_before


def test_cli_prints_one_block_per_book_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _root(tmp_path)
    pump = _pump_ledger(root)
    missing = root / "missing.sqlite"
    code = main(["report", "--pumpgrok", str(pump), "--hlpaper", str(missing)])
    text = capsys.readouterr().out
    assert code == 0
    assert "mode: read-only" in text
    assert "book: pumpgrok/s0" in text
    assert "expectancy: 2.5" in text
    assert "expectancy_without_top3: -0.6" in text
    assert "max_drawdown: 4" in text
    assert "cost_stress_2x: pass" in text
    assert "cost_stress_3x: fail" in text
    assert "survives_trials: no" in text
    assert "drift: insufficient" in text
    assert "hlpaper: skipped (missing ledger)" in text
    code = main(["report", "--pumpgrok", str(pump), "--json"])
    payload = capsys.readouterr().out
    assert code == 0
    assert '"expectancy": "2.5"' in payload
    assert '"survives_trials": "no"' in payload
    assert '"paper_only": true' in payload


def test_missing_ledger_is_skipped_and_a_bad_file_is_an_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "nope.sqlite"
    assert main(["report", "--oishadow", str(missing)]) == 0
    assert "skipped (missing ledger)" in capsys.readouterr().out
    bad = tmp_path / "notes.sqlite"
    bad.write_text("not a database", encoding="utf-8")
    assert main(["report", "--pumpgrok", str(bad)]) == 1


def test_swapped_ledger_is_rejected(tmp_path: Path) -> None:
    path = _pump_ledger(tmp_path)
    with pytest.raises(LedgerError, match="hlpaper"):
        conn = open_readonly(path)
        try:
            read_hlpaper(conn, path)
        finally:
            conn.close()


def test_open_readonly_uses_mode_ro_and_rejects_a_writable_handle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "book.sqlite"
    sqlite3.connect(path).close()
    seen: list[str] = []
    real = sqlite3.connect

    def spy(target: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        seen.append(str(target))
        return real(target, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("deskeval.readonly.sqlite3.connect", spy)
    conn = open_readonly(path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO deskeval_write_probe (id) VALUES (1)")
    finally:
        conn.close()
    assert seen and "mode=ro" in seen[0]

    def writable(target: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        del target, args, kwargs
        return real(path)

    monkeypatch.setattr("deskeval.readonly.sqlite3.connect", writable)
    with pytest.raises(PermissionError, match="refusing to open a ledger writable"):
        open_readonly(path)
    check = sqlite3.connect(path)
    names = [str(row[0]) for row in check.execute("SELECT name FROM sqlite_master")]
    check.close()
    assert "deskeval_write_probe" not in names


def test_journal_mismatches_and_price_ticks(tmp_path: Path) -> None:
    path = tmp_path / "pump.sqlite"
    conn = sqlite3.connect(path)
    conn.executescript(_PUMP_SQL)
    _pump_trade(conn, "flat", "buy", "10", "v")
    _pump_trade(conn, "flat", "sell", "10", "v")
    _pump_position(conn, "flat", "open", "0", "v", "2026-03-01T00:00:00Z")
    _pump_trade(conn, "miss", "buy", "5", "v")
    conn.commit()
    conn.close()
    books = _books("pumpgrok", path)
    mismatches = books["v"].mismatches
    assert "open position flat is flat in the journal" in mismatches
    assert "journal open miss missing from open positions" in mismatches

    hl = tmp_path / "hl.sqlite"
    conn = sqlite3.connect(hl)
    conn.executescript(_HL_SQL)
    _hl_position(conn, 3, "BTC", "closed", "4", "2026-01-10T00:00:00Z", "0.2")
    _hl_position(conn, 3, "BTC", "closed", "2", "2026-01-10T02:00:00Z", "0.2")
    _hl_trade(conn, 3, "BTC", "close", "0", "2026-01-10T00:00:00Z")
    _hl_trade(conn, 3, "BTC", "close", "0", "2026-01-10T02:00:00Z")
    _hl_trade(conn, 3, "BTC", "open", "0", "2026-01-09T00:00:00Z")
    _hl_trade(conn, 3, "BTC", "open", "0", "2026-01-09T02:00:00Z")
    start, end = _ms("2026-01-10T00:00:00Z"), _ms("2026-01-10T02:00:00Z")
    conn.execute(
        "INSERT INTO price_ticks (coin, ts_ms, mark) VALUES ('BTC', ?, '50'), ('BTC', ?, '75')",
        (start, end),
    )
    conn.commit()
    conn.close()
    book = _books("hlpaper", hl)["3x"]
    assert book.benchmark == Decimal("0.5")
    assert book.reconciliation == "ok"


def _books(desk: str, path: Path) -> dict[str, object]:
    conn = open_readonly(path)
    try:
        if desk == "pumpgrok":
            data = read_pumpgrok(conn, path)
        elif desk == "hlpaper":
            data = read_hlpaper(conn, path)
        else:
            data = read_oishadow(conn, path)
    finally:
        conn.close()
    return {book.book: book for book in evaluate_desk(data)}


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "desk"
    root.mkdir(exist_ok=True)
    return root


def _pump_ledger(tmp_path: Path) -> Path:
    root = tmp_path if (tmp_path / "src").exists() or tmp_path.name == "desk" else _root(tmp_path)
    toml = root / "src" / "pumpgrok" / "config"
    toml.mkdir(parents=True)
    (toml / "paper_funnel.toml").write_text(
        "\n".join(
            [
                "[funnel]",
                'config_version = "2026-01-01"',
                "count_versions = [",
                '  "2026-01-01",',
                '  "2025-12-01-old",',
                "]",
                "",
                "[sleeves.s1]",
                'config_version = "s1v"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    path = root / "var" / "paper.sqlite"
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript(_PUMP_SQL)
    for index, pnl in enumerate(_S0, start=1):
        stamp = f"2026-01-{index:02d}T00:00:00Z"
        pid = f"s0-{index}"
        _pump_position(conn, pid, "closed", str(pnl), "2026-01-01", stamp)
        _pump_trade(conn, pid, "buy", "10", "2026-01-01")
        _pump_trade(conn, pid, "sell", "10", "2026-01-01")
    _pump_position(conn, "s1-a", "closed", "4", "s1v", "2026-02-01T00:00:00Z")
    _pump_position(conn, "s1-b", "closed", "-2", "s1v", "2026-02-02T00:00:00Z")
    _pump_trade(conn, "s1-a", "buy", "10", "s1v", fee="0", slip="0")
    _pump_trade(conn, "s1-a", "sell", "10", "s1v", fee="0", slip="0")
    _pump_trade(conn, "s1-b", "buy", "10", "s1v", fee="0", slip="0")
    _pump_trade(conn, "s1-b", "sell", "10", "s1v", fee="0", slip="0")
    conn.commit()
    conn.close()
    return path


def _hl_ledger(tmp_path: Path) -> Path:
    root = _root(tmp_path)
    config = root / "hlpaper" / "config"
    config.mkdir(parents=True)
    (config / "default.yaml").write_text('config_version: "2026-12-11.1"\n', encoding="utf-8")
    path = root / "hlpaper" / "var" / "book.sqlite"
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript(_HL_SQL)
    _hl_position(conn, 3, "BTC", "closed", "5", "2026-01-10T00:00:00Z", "0.25")
    _hl_position(conn, 3, "ETH", "closed", "-1", "2026-01-10T02:00:00Z", "0.25")
    _hl_trade(conn, 3, "BTC", "open", "0", "2026-01-09T00:00:00Z")
    _hl_trade(conn, 3, "BTC", "close", "0.25", "2026-01-10T00:00:00Z")
    _hl_trade(conn, 3, "ETH", "open", "0", "2026-01-09T02:00:00Z")
    _hl_trade(conn, 3, "ETH", "close", "0.25", "2026-01-10T02:00:00Z")
    _hl_trade(conn, 3, "SOL", "open", "0", "2026-01-11T00:00:00Z")
    _hl_position(conn, 3, "SOL", "open", "0", "", "0")
    start, end = _ms("2026-01-10T00:00:00Z"), _ms("2026-01-10T02:00:00Z")
    conn.execute(
        """
        INSERT INTO tape_candles (coin, interval, t, c)
        VALUES ('BTC', '1h', ?, '100'), ('BTC', '1h', ?, '110')
        """,
        (start, end),
    )
    conn.commit()
    conn.close()
    return path


def _oi_ledger(tmp_path: Path) -> Path:
    root = _root(tmp_path)
    config = root / "oishadow" / "config"
    config.mkdir(parents=True)
    (config / "default.yaml").write_text('config_version: "2026-12-14.2"\n', encoding="utf-8")
    path = root / "oishadow" / "var" / "book.sqlite"
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript(_OI_SQL)
    first, second = _ms("2026-03-01T00:00:00Z"), _ms("2026-03-01T04:00:00Z")
    _oi_trade(conn, 1, "4h", "ETH", "5", "2.5", first)
    _oi_trade(conn, 2, "4h", "ETH", "-1", "-0.5", second)
    _oi_trade(conn, 3, "24h", "SOL", "0", "0", 1000)
    conn.execute(
        "INSERT INTO candles (coin, t_ms, o) VALUES ('ETH', ?, 100), ('ETH', ?, 110)",
        (first, second),
    )
    conn.commit()
    conn.close()
    return path


_PUMP_SQL = """
CREATE TABLE positions (
  position_id TEXT PRIMARY KEY,
  status TEXT NOT NULL,
  closed_ts TEXT NOT NULL,
  realized_pnl_usd TEXT NOT NULL,
  cost_usd_original TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
CREATE TABLE trades (
  id INTEGER PRIMARY KEY,
  position_id TEXT NOT NULL,
  side TEXT NOT NULL,
  token_amount TEXT NOT NULL,
  fee_usd TEXT NOT NULL,
  slippage_usd TEXT NOT NULL,
  config_version TEXT NOT NULL DEFAULT ''
);
"""

_HL_SQL = """
CREATE TABLE positions (
  id INTEGER PRIMARY KEY,
  variant INTEGER NOT NULL,
  coin TEXT NOT NULL,
  qty TEXT NOT NULL,
  entry_px TEXT NOT NULL,
  fees TEXT NOT NULL,
  closed_ts TEXT NOT NULL,
  status TEXT NOT NULL,
  realized_pnl TEXT NOT NULL,
  config_version TEXT NOT NULL
);
CREATE TABLE trades (
  id INTEGER PRIMARY KEY,
  variant INTEGER NOT NULL,
  coin TEXT NOT NULL,
  action TEXT NOT NULL,
  fee TEXT NOT NULL,
  ts TEXT NOT NULL,
  config_version TEXT NOT NULL
);
CREATE TABLE tape_candles (
  coin TEXT NOT NULL,
  interval TEXT NOT NULL,
  t INTEGER NOT NULL,
  c TEXT NOT NULL
);
CREATE TABLE price_ticks (
  id INTEGER PRIMARY KEY,
  coin TEXT NOT NULL,
  ts_ms INTEGER NOT NULL,
  mark TEXT NOT NULL
);
"""

_OI_SQL = """
CREATE TABLE trades (
  msg_id INTEGER NOT NULL,
  hold TEXT NOT NULL,
  hl_coin TEXT NOT NULL,
  exit_ms INTEGER NOT NULL,
  tier_notional REAL NOT NULL,
  tier_pnl REAL,
  flat_notional REAL NOT NULL,
  flat_pnl REAL,
  fee_bps REAL,
  skip_reason TEXT,
  status TEXT NOT NULL,
  config_version TEXT NOT NULL,
  PRIMARY KEY (msg_id, hold)
);
CREATE TABLE candles (
  coin TEXT NOT NULL,
  t_ms INTEGER NOT NULL,
  o REAL NOT NULL,
  PRIMARY KEY (coin, t_ms)
);
"""


def _pump_position(
    conn: sqlite3.Connection, pid: str, status: str, pnl: str, version: str, stamp: str
) -> None:
    conn.execute(
        """
        INSERT INTO positions (
          position_id, status, closed_ts, realized_pnl_usd, cost_usd_original, config_version
        ) VALUES (?, ?, ?, ?, '100', ?)
        """,
        (pid, status, stamp, pnl, version),
    )


def _pump_trade(
    conn: sqlite3.Connection,
    pid: str,
    side: str,
    tokens: str,
    version: str,
    *,
    fee: str = "0.5",
    slip: str = "0.5",
) -> None:
    conn.execute(
        """
        INSERT INTO trades (
          position_id, side, token_amount, fee_usd, slippage_usd, config_version
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (pid, side, tokens, fee, slip, version),
    )


def _hl_position(
    conn: sqlite3.Connection,
    variant: int,
    coin: str,
    status: str,
    pnl: str,
    stamp: str,
    fee: str,
) -> None:
    conn.execute(
        """
        INSERT INTO positions (
          variant, coin, qty, entry_px, fees, closed_ts, status, realized_pnl, config_version
        ) VALUES (?, ?, '1', '100', ?, ?, ?, ?, '2026-12-11.1')
        """,
        (variant, coin, fee, stamp, status, pnl),
    )


def _hl_trade(
    conn: sqlite3.Connection, variant: int, coin: str, action: str, fee: str, stamp: str
) -> None:
    conn.execute(
        """
        INSERT INTO trades (variant, coin, action, fee, ts, config_version)
        VALUES (?, ?, ?, ?, ?, '2026-12-11.1')
        """,
        (variant, coin, action, fee, stamp),
    )


def _oi_trade(
    conn: sqlite3.Connection,
    msg_id: int,
    hold: str,
    coin: str,
    tier_pnl: str,
    flat_pnl: str,
    exit_ms: int,
) -> None:
    tier_notional = 1000
    flat_notional = 500
    conn.execute(
        """
        INSERT INTO trades (
          msg_id, hold, hl_coin, exit_ms, tier_notional, tier_pnl, flat_notional, flat_pnl,
          fee_bps, skip_reason, status, config_version
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 10, '', 'settled', '2026-12-14.2')
        """,
        (msg_id, hold, coin, exit_ms, tier_notional, tier_pnl, flat_notional, flat_pnl),
    )


def _ms(text: str) -> int:
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    return int(parsed.timestamp() * 1000)
