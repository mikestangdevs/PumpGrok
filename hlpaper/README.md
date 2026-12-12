# hlpaper

Paper-only research bot for Hyperliquid perpetual markets. It lives in this
repository as its own project: its own `pyproject.toml`, tests, config, and
SQLite ledger. It does not import `pumpgrok` and it does not share that
process's state.

The only mode that runs is paper. `hlpaper run --mode live` exits 3.
There is no key, no wallet, and no order path. Market data is data.

## What it reads

Public, keyless HTTP only:

- `POST https://api.hyperliquid.xyz/info` with types `metaAndAssetCtxs`,
  `candleSnapshot`, `l2Book`, `fundingHistory`, and `clearinghouseState`
- `GET https://stats-data.hyperliquid.xyz/Mainnet/leaderboard` (the info
  type `leaderboard` is not accepted by the API; this stats file is the
  public leaderboard)
- `GET https://www.okx.com/api/v5/public/liquidation-orders` as an optional
  liquidation-wave cross-check

A test walks this package and fails if the source references the Hyperliquid
exchange endpoint or a signing library. The HTTP client refuses any other URL
and refuses redirects.

## Fee

Taker fee default is `0.00045` (0.045 percent).

Source, checked 2026-12-05: Hyperliquid docs, Fees, tier 0 base taker for
validator-operated perps.

https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees

No volume tier, staking discount, or referral discount is applied. Signal-book
fills take liquidity. `maker_3x` rests at the touch and pays `fees.maker_rate`
(0.00015) only when a later price trades through that limit. Stops still pay
the taker rate. The ledger stamps the config version on every row.

## Universe

Requested names, checked against `metaAndAssetCtxs` on 2026-12-05. All twelve
were listed. The process re-reads meta every cycle and skips any name that
disappears, with a log line. Tape backfill and whale features follow this
list.

| Name | Tier-0 max leverage | 3x | 10x (retired) |
| --- | --- | --- | --- |
| BTC | 40 | yes | yes |
| ETH | 25 | yes | yes |
| SOL | 20 | yes | yes |
| HYPE | 10 | yes | yes |
| XRP | 20 | yes | yes |
| kPEPE | 10 | yes | yes |
| kBONK | 10 | yes | yes |
| WIF | 5 | yes | skipped |
| POPCAT | 3 | yes | skipped |
| PENGU | 5 | yes | skipped |
| FARTCOIN | 10 | yes | yes |
| PUMP | 10 | yes | yes |

HYPE is margin table 52: 10x from 0 notional, 5x from 20,000,000. XRP is
margin table 53: 20x from 0, 10x from 40,000,000. At paper size the 3x book
clears tier 0. The 5x and 10x books are not started. 5x duplicated 3x under
risk-based sizing, and 10x is replaced by the dollar-neutral `xsmom` book.
Open 5x or 10x rows stay in the ledger and keep being managed until they close.
`hlpaper report` labels those sections retired.

Margin table ids below 50 are a single tier whose max leverage is the id
(WIF 5, PENGU 5, POPCAT 3 on that date). Ids 50 and above come from
`marginTables` in the same meta response. A variant whose leverage is above
the tier for that notional is skipped for that name. The skip is logged.
Leverage is not silently lowered.

## Strategy

This is a starting idea. It is config-driven and unproven. Defaults live in
`config/default.yaml` (`config_version: 2026-12-11.1`). Bump
`config_version` when the numbers change. If the file bytes change under the
same version, the process logs a warning.

Each cycle, on closed 1h candles. The forming hour is not a trend input, so a
one-minute print cannot flip the regime. The 4h check uses closed 4h bars the
same way. Decisions store `trend_1h`, `trend_4h`, and `agree_4h`.

- Regime: long when EMA20 is above EMA50 and the last closed bar's close is
  above EMA20. Short is the mirror. Otherwise flat.
- 7-day range: no new long in the top 10 percent of the range, no new short
  in the bottom 10 percent.
- QUIET: no new entries when the last 24h base volume is below half the
  median of the prior daily volumes.
- Crowding: block longs when hourly funding is at least `0.0001` (0.01
  percent per hour) and open interest is building. Block shorts on the
  negative rate. With no prior open-interest sample, extreme funding alone
  blocks. Falling open interest does not block.
- Liquidation freeze: see below. It blocks new entries only.
- Macro freeze: no new entries around CPI, PPI, PCE, retail sales, GDP, and
  FOMC rate decisions. Data prints use 60 minutes before through 60 minutes
  after. FOMC uses 60 minutes before through 90 minutes after so the window
  covers the 14:00 statement and the 14:30 press conference. NFP, initial
  claims, FOMC minutes, and Fed speeches are logged and do not block. Dates
  are in `config/macro_calendar.yaml`. Open positions keep their stops.

An open position is closed when the mark crosses its stop, when the mark
crosses its liquidation price, when isolated margin is inside maintenance,
or when the regime flips to the opposite side. A flat regime holds. QUIET,
crowding, and the range filter do not force an exit.

## Paper books

`leverage_variants` is 3. The retired 10x book is not in that list. Each variant has its own cash,
positions, halt, and report section. They start at 10,000 paper USD each.
Risk per trade is 1 percent of that variant's equity. Size is
`risk_usd / stop_distance`, with the stop at 1.5 times the 14-bar Wilder ATR.
The quantity is rounded down to `szDecimals`. Leverage changes margin and the
liquidation price. It does not change the quantity, so a 5x book repeated 3x
and is not run. A book that still has an open 5x or 10x position keeps managing
it and does not take a new trade. `hlpaper report` labels that section retired.

The liquidation price must be at least 2 times as far from the fill as the
stop is. A variant that cannot meet that, or whose leverage is above the
asset tier, skips that trade. The other variants still evaluate it.

Maintenance and liquidation follow the Hyperliquid docs checked 2026-12-05:

- `maintenance_margin_rate = 1 / (2 * tier max leverage)`
- deduction is 0 on the first tier, then
  `deduction(n) = deduction(n-1) + lower_bound(n) * (rate(n) - rate(n-1))`
- isolated `liq_price = price - side * margin_available / size / (1 - l * side)`
  with `l` equal to the maintenance rate, `side` +1 long and -1 short, and
  `margin_available = isolated_margin - maintenance_margin_required`

https://hyperliquid.gitbook.io/hyperliquid-docs/trading/margin-tiers
https://hyperliquid.gitbook.io/hyperliquid-docs/trading/liquidations

Paper notionals sit far below the published tier bounds (tens of millions of
USD). The liquidation price is computed once from the fill and the initial
isolated margin. It is not recomputed from later marks, so the displayed
price does not drift. The 2x stop-distance skip uses that same entry price.

## Research books

`wide`, `4h`, `xsmom`, and `maker_3x` sit beside the 3x book. They do not change
that book's filters. `wide`, `4h`, and `maker_3x` use 3x margin and 1 percent
risk. Each has its own report section and its own 10,000 paper USD.

`xsmom` is dollar-neutral cross-sectional momentum. On each closed rebalance
bar (default 4h) it ranks the twelve-coin universe by trailing closed-bar
return (default 7 days; a shorter tape is used when it still has `min_bars`).
It buys the top K and shorts the bottom K in equal notional. Macro blackouts
and the liquidation freeze skip that rebalance. Fills walk the L2 book at the
taker rate, and funding still accrues hourly. `hlpaper report` and `status`
print the combined cross-book net dollar exposure so stacked books are visible.

`maker_3x` is the same 3x signal with two changes. It does not replace an open
position with a new signal on the same side (`allow_same_side_replace: false`).
Entries rest at the touch (bid for a long, ask for a short) and count a maker
fill only when a later observed price trades strictly through the limit. After
`timeout_cycles` (default 3) the order cancels or crosses the book as a taker,
per `timeout_action`. Stops and other exits stay taker walks. The report counts
maker entries, taker entries, and the fee saved versus the taker rate.

`wide` places the initial stop at 2.75 ATR and trails it at 2.75 ATR.

`4h` takes the same 1h EMA20/50 entry, and only when the closed 4h EMA20/50
trend points the same way. A flat or unready 4h trend skips that book. It
trails at 1.5 ATR.

Signal books trail, and the trail only tightens. `xsmom` holds until the next rebalance or a liquidation. Baseline books and `4h` use
1.5 ATR. The trail arms after 1 ATR of favorable movement, so a fresh trade
is not ratcheted by the first tick. `wide` arms on the same 1 ATR rule and
keeps the wider 2.75 ATR distance.

Other risk defaults: at most 2 open positions per variant, at most 1 of them
on a side, and one position per coin per variant. A second same-side entry
is `side_cap` even when a slot is numerically free. A position held 48 hours
that is flat or underwater exits as `stale`. With-trend winners are kept. If
a new signal needs a slot, the oldest flat-trend position is closed as
`replace`. If every slot is the opposite side and the oldest position is past
48 hours, that position is closed as `rotate`. A daily loss halt at 5 percent
of that variant's equity at the UTC day open blocks new entries. Stops,
funding, and liquidation still run. The next UTC day clears a daily halt.

## Fills and funding

Entries, stops, regime exits, liquidations, and the kill switch fill by
walking `l2Book` at that moment. The fill price is the size-weighted book
price. Mark price is used for unrealized PnL, for stop and liquidation
triggers, and for funding notional. It is not a fill.

Entries stop at 30 bps of slippage from the touch and require 80 percent of
the sized quantity inside that band. Exits walk the shown book even past
that band. If the shown size is short, the remainder is priced at the worst
shown level and the log records it. An empty book does not invent a price;
the position stays open and the next cycle tries again.

If a liquidation or a gapped exit would take more than the isolated margin,
the paper loss is clamped to that margin plus the entry fee already paid.
That matches an isolated backstop: the rest of the variant's cash is left
alone.

Funding is hourly. Payment is `side * qty * oracle * hourly_rate` (mark if
oracle is missing). A positive rate means longs pay. The settled rate from
`fundingHistory` is used when that hour is present; otherwise the predicted
`funding` field on the asset context is used and the log says so. The payment
comes out of isolated margin. A margin breach can still exit the position.
The stored liquidation price stays the entry calculation.

Each variant walks the same book snapshot as its own account. They do not
consume each other's depth.

## Liquidation-wave cross-check

OKX's public liquidation-orders endpoint is included. It is keyless. Print
size `sz` is a contract count. Coin size is `sz * ctVal * ctMult` from the
public instruments endpoint, cached per instrument. The default freeze is
50 million USD of BTC-USDT, ETH-USDT, and SOL-USDT swap prints inside 15
minutes, then 30 minutes with no new entries. On 2026-12-08 those contract
values were 0.01 BTC, 0.1 ETH, and 1 SOL. Treating `sz` as coins made BTC
notionals about 100 times too large.

This is a cross-venue stress proxy, not Hyperliquid's own liquidation feed.
If every family request fails, the process logs that and does not treat the
gap as a wave. A wave only blocks new entries.

## Whale watch

Shadow only. It does not size, filter, or copy any account. The assessment
object has no whale field.

The leaderboard file is polled at most once an hour. Accounts above 2 billion
USD account value are left out of the scan so protocol-scale rows do not
dominate the net. The rest of the scan is capped, and each cycle posts at
most 4 `clearinghouseState` reads (weight 2 each), with a gap between
requests.

`config/seed_whales.json` is a 2026-12-05 snapshot of public addresses that
had open perps. It is used to front-load the slow poll, and it is the only
address list if the stats host and the cache are both down. Positions always
come from `clearinghouseState`, not from the snapshot counts.

Per coin the log records whale net long/short notional, the change since the
previous sample, and the 0.5 percent liquidation-price bin with the most
notional. The report groups forward 4h returns by net-long, net-short, and
flat. A bucket with fewer than 30 samples is marked `too_thin`.

## Levels

A 2026-12-05 study of Hyperliquid candles found no edge in mechanical EMA
9/20/200 taps, ETH-style 50/100 round levels, or round-plus-EMA confluence
versus random-line and 25-mod-50 controls. Hit rates sat near 50 percent, and
none of the headline cells stayed positive after the 0.09 percent round-trip
taker fee once multiple testing was accounted for. 1m history from the API is
only about 3.5 days, and that window was a sell-off. Levels are logged context.
They are not entry triggers.

Two optional risk checks exist and default off. `place_stop_beyond` moves an
ATR stop past the nearest level instead of onto it, and resizes the trade so
risk stays 1 percent. `block_into_level` skips an entry that is already within
`into_level_atr` of a level in front of the trade. Either flag changes orders,
The loader refuses either flag while `config_version` is `2026-12-05.1`.
This file is `2026-12-11.1`. Both flags stay off.

Timeframes from `candleSnapshot`: 1m, 5m, 15m, 30m, 1h, 4h, 1d, 1w. The 1h
series is the one the regime filter already fetches. The others are cached.
1m refreshes every minute. 4h, 1d, and 1w refresh on their own bar scale.
Each cycle requests at most `levels.candle_budget` new snapshots (default 8)
so the info weight stays inside the public rate limit.

On every timeframe the log stores EMA 9, 20, and 200, distance to each in
percent and in ATR, slope over 3 bars, stack order (bull 9>20>200, bear
9<20<200, otherwise mixed), and tap / reclaim / reject events.

Key levels are swing highs and lows, the prior completed day and week high,
low, and close, high-volume nodes from candle volume, round-number grids,
liquidation clusters from the whale watch, and l2 book size walls.

Round grids scale with price magnitude. The fine step is one twentieth of the
decade and the coarse step is one tenth. A price in the thousands, such as
ETH, uses 50 and 100, so 1500, 1550, and 2550 are levels.

A tap is tagged after `lookahead_bars` (default 6) on that timeframe. Pump
means price moved away by `bounce_atr` before a close broke the level by
`break_atr`. Dump means the break came first. The lab prints bounce and
break rates by asset, timeframe, and level type, and marks `too_thin` when
n is under 30.

The hold estimate is explicit: `estimated_hold: 4h`. Holds of `scalp_max_hold`
(60m) or less weight 1m, 5m, and 15m. Longer holds weight 1h, 4h, 1d, and 1w.
Each feature row also stores the side of EMA200, the distance in ATR to the
nearest 50-grid and 100-grid, how many prior bars touched those prices, how
many higher-timeframe EMAs sit within 0.3 percent of the 100-grid, the
matching 25-mod-50 control level, and the round-trip fee divided by that
timeframe's ATR. Closed and open trades store intended hold, actual hold, and
MAE/MFE in ATR units.

The process keeps its own tape because the venue only serves about the latest
5000 candles per interval. 1m candles are kept 120 days, 5m candles 365 days,
top-of-book snapshots 14 days, and funding, open interest, and liquidation
notionals 120 days. Liquidation notionals are written on every cycle, including
while a freeze is already active. A full 1m or 5m backfill is one request per
cycle until the table holds the recent history.

## Ledger and report

SQLite at `var/hlpaper.sqlite` (gitignored). Every table has
`config_version`. `hlpaper report` prints, per variant:

- realized and unrealized paper PnL
- expectancy per closed trade after fees and funding
- the same expectancy with the best trade removed, and with the best three removed
- max drawdown in USD (peak equity to a later trough)
- win rate
- open positions
- halt state
- the promotion checks below

Unrealized PnL marks to the venue mark. Expectancy uses close PnL, which
already nets entry fee, exit fee, and funding.

## Promotion bar

See `PROMOTION.md`. Meeting the bar does not turn anything live. There is no
config flag that enables live trading.

Hyperliquid's terms likely exclude US persons. Any real-money step would be a
different program and needs its own eligibility and legal review.

## Commands

From this directory:

```
python -m hlpaper doctor
python -m hlpaper run --mode paper
python -m hlpaper run --mode paper --duration 960
python -m hlpaper report
python -m hlpaper status
python -m pytest -q
python scripts/refresh_macro_calendar.py
python scripts/train_metalabel.py --ledger var/hlpaper.sqlite
```

`train_metalabel.py` builds a leak-free tabular dataset from the ledger (and an
optional 1h candle CSV), labels it with the stop, trail, and max-hold barriers,
and runs a purged, embargoed walk-forward fit. LightGBM is the optional `ml`
extra. Without it the same script uses a pure-Python logistic fit. It does not
place orders.

`refresh_macro_calendar.py` rewrites `config/macro_calendar.yaml` from BLS,
BEA, Census, the Fed calendar, and the DOL claims schedule. A feed that fails
leaves that tag as it stands. If every feed fails, the file is not rewritten.
Install and the user service are in `RUNBOOK.md`.

## Tests

```
python -m pytest -q
```

The suite covers the no-live guard, the margin and liquidation formulas, book
VWAP fills, fee and funding PnL, the daily halt, leverage skips, the 2x
liquidation-distance skip, kill-file flatten, restart from the ledger, report
math, and the thin whale sample.
