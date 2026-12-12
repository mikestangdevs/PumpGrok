"""Dollar-neutral momentum book: rank, rebalance, freeze, and retirement of 10x."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from hlpaper.decimals import d
from hlpaper.engine import boot, run_cycle
from hlpaper.ledger import Ledger
from hlpaper.macro import MacroEvent
from hlpaper.models import XSMOM_VARIANT, Candle
from hlpaper.report import render_report, render_status
from hlpaper.xsmom import select_sides, trailing_return
from tests.support import NOW, NOW_MS, FakeSource, candle_rows, meta_payload, settings


def test_short_history_is_used_until_it_is_too_thin() -> None:
    candles = _candles(40, "1.01")
    assert trailing_return(candles, NOW_MS, 168, 24) is not None
    assert trailing_return(candles, NOW_MS, 168, 80) is None


def test_ranks_are_disjoint_and_ordered() -> None:
    chosen = select_sides({"BTC": Decimal("3"), "ETH": Decimal("1"), "SOL": Decimal("-1")}, 1, 1)
    assert chosen == (("BTC",), ("SOL",))
    assert select_sides({"BTC": Decimal(1)}, 1, 1) is None


def test_rebalance_is_dollar_neutral_and_does_not_churn(tmp_path) -> None:
    source = _source()
    cfg = _cfg()
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    book = app.research["xsmom"]
    assert set(book.positions) == {"BTC", "HYPE"}
    assert book.positions["BTC"].side == 1
    assert book.positions["HYPE"].side == -1
    long_n = book.positions["BTC"].qty * book.positions["BTC"].entry
    short_n = book.positions["HYPE"].qty * book.positions["HYPE"].entry
    assert abs(long_n - short_n) / long_n < Decimal("0.02")
    opens = _opens(app.ledger)
    assert len(opens) == 2
    assert {row["liquidity"] for row in opens} == {"taker"}
    run_cycle(app, NOW + timedelta(minutes=30))
    assert len(_opens(app.ledger)) == 2


def test_freeze_and_macro_block_the_momentum_book(tmp_path) -> None:
    source = _source()
    source.okx = {
        "data": [
            {
                "instId": "BTC-USDT-SWAP",
                "details": [{"bkPx": "100", "sz": "20000000", "ts": str(NOW_MS)}],
            }
        ]
    }
    cfg = _cfg(freeze_enabled=True)
    ledger = Ledger(tmp_path / "liq.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    assert app.research["xsmom"].positions == {}
    event = MacroEvent("CPI", NOW, True, timedelta(minutes=60), timedelta(minutes=60))
    quiet = _source()
    cfg = _cfg(macro_events=(event,))
    ledger = Ledger(tmp_path / "macro.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, quiet, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    assert app.research["xsmom"].positions == {}
    reasons = {str(row["reason"]) for row in app.ledger.query("SELECT reason FROM variant_actions")}
    assert any("macro_freeze" in reason for reason in reasons)


def test_funding_accrues_and_a_regime_flip_does_not_exit(tmp_path) -> None:
    source = _source()
    cfg = _cfg()
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    app = boot(cfg, source, ledger, tmp_path / "KILL")
    run_cycle(app, NOW)
    ctxs = source.meta[1]
    source.meta[1] = [{**ctx, "funding": "0.0001"} for ctx in ctxs]
    source.by_coin["BTC"] = candle_rows(n=220, end="100", step="0.99")
    app.candles.clear()
    later = NOW + timedelta(hours=1)
    run_cycle(app, later)
    assert "BTC" in app.research["xsmom"].positions
    assert "BTC" not in app.books[3].positions
    paid = app.ledger.query(
        "SELECT payment FROM funding_payments WHERE variant = ?",
        (XSMOM_VARIANT,),
    )
    assert any(Decimal(str(row["payment"])) != 0 for row in paid)


def test_report_shows_cross_book_net_exposure(tmp_path) -> None:
    cfg = settings()
    ledger = Ledger(tmp_path / "book.sqlite", cfg.config_version, cfg.config_hash)
    _position(ledger, cfg, 3, "BTC", "long", "1", "100")
    _position(ledger, cfg, XSMOM_VARIANT, "ETH", "short", "2", "50")
    ledger.upsert_mark("BTC", "100", "2026-12-05T00:00:00Z", 1)
    ledger.upsert_mark("ETH", "50", "2026-12-05T00:00:00Z", 1)
    text = render_report(ledger, cfg)
    status = render_status(ledger, cfg, tmp_path / "KILL", "2026-12-05", NOW)
    for body in (text, status):
        assert "cross_book_net_exposure:" in body
        assert "net_usd: 0" in body
        assert "gross_long_usd: 100" in body
        assert "gross_short_usd: 100" in body


def _cfg(**overrides: object):
    base: dict[str, object] = {
        "universe": ("BTC", "ETH", "SOL", "HYPE"),
        "freeze_enabled": False,
        "whales_enabled": False,
        "range_block_fraction": Decimal(0),
        "quiet_volume_ratio": Decimal(0),
        "macro_events": (),
        "xsmom_top_k": 1,
        "xsmom_bottom_k": 1,
        "xsmom_min_bars": 24,
        "xsmom_lookback_days": 7,
        "xsmom_rebalance_hours": 4,
    }
    base.update(overrides)
    return settings(**base)


def _source() -> RankSource:
    return RankSource(
        {
            "BTC": candle_rows(n=220, end="100", step="1.01"),
            "ETH": candle_rows(n=220, end="100", step="1.001"),
            "SOL": candle_rows(n=220, end="100", step="0.999"),
            "HYPE": candle_rows(n=220, end="100", step="0.99"),
        }
    )


def _candles(n: int, step: str) -> list[Candle]:
    rows = candle_rows(n=n, end="100", step=step)
    return [
        Candle(int(row["t"]), d(row["o"]), d(row["h"]), d(row["l"]), d(row["c"]), d(row["v"]))
        for row in rows
    ]


def _opens(ledger: Ledger):
    return ledger.query(
        "SELECT liquidity FROM trades WHERE action = 'open' AND variant = ?",
        (XSMOM_VARIANT,),
    )


def _position(ledger, cfg, variant, coin, side, qty, px) -> None:
    ledger.insert_position(
        (
            variant,
            coin,
            side,
            qty,
            px,
            "1",
            "1",
            3,
            "10",
            "10",
            "0",
            "0",
            "2026-12-05T00:00:00Z",
            1,
            "",
            "open",
            "",
            "0",
            0,
            cfg.config_version,
            cfg.config_hash,
        )
    )


def _four_meta() -> list[object]:
    payload = meta_payload()
    meta = payload[0]
    assert isinstance(meta, dict)
    asset = meta["universe"][0]
    assert isinstance(asset, dict)
    ctxs = payload[1]
    assert isinstance(ctxs, list)
    ctx = ctxs[0]
    assert isinstance(ctx, dict)
    universe = []
    copied = []
    for name in ("BTC", "ETH", "SOL", "HYPE"):
        row = dict(asset)
        row["name"] = name
        universe.append(row)
        copied.append(dict(ctx))
    return [{"universe": universe, "marginTables": meta["marginTables"]}, copied]


class RankSource(FakeSource):
    def __init__(self, candles: dict[str, list[dict[str, str]]]) -> None:
        super().__init__()
        self.by_coin = candles
        self.meta = _four_meta()

    def info(self, payload: dict[str, object]) -> object:
        if str(payload["type"]) == "candleSnapshot":
            req = payload.get("req")
            if isinstance(req, dict) and req.get("interval") == "1h":
                coin = str(req.get("coin"))
                if coin in self.by_coin:
                    return self.by_coin[coin]
        return super().info(payload)
