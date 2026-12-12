# Promotion bar

This bar is a research gate for one config version of one leverage variant.
Passing it does not enable live trading. `hlpaper` has no live order path.
`hlpaper run --mode live` exits 3.

Hyperliquid's terms likely exclude US persons. A live step, if one is ever
proposed, needs a separate eligibility and legal review. That review is not
this file, and this process cannot perform it.

Each active book has its own equity and its own section: 3x, wide, 4h, xsmom,
and maker_3x. The old 5x book matched 3x under risk-based sizing, and the 10x
book is retired in favor of xsmom. Their rows stay in the ledger. A pass on
one variant is not a pass on the others. The 14-day and 100-trade checks use
only rows stamped with the current config_version.

## Checks

All four have to be true for the current `config_version`, on that variant:

1. Ledger span of at least 14 days. Span is the time from the first equity
   snapshot on this version to the last. It is not a count of winning days.
2. At least 100 closed trades on this version.
3. Positive expectancy per closed trade after fees and funding. Expectancy
   is the mean close PnL. Close PnL already nets the entry fee, the exit
   fee, and funding carried in isolated margin.
4. Max drawdown under 15 percent of starting paper equity (10,000 USD, so
   the dollar peak-to-trough drop must stay under 1,500). Drawdown is the
   largest drop from a peak equity to a later equity, marked with unrealized
   PnL included.

The report also prints expectancy with the best close removed, and with the
best three closes removed. Those two numbers are diagnostic. They are not
extra gates. A sample that is only positive because of one trade will show
up there.

`n/a` means there are not enough closes to compute the figure.

## What a pass is

A pass means the paper sample cleared the four checks above. The report
still prints `live_trading: off` on that section and at the bottom of the
report. Nothing in the config, the ledger, or the service unit flips a
live switch.

Whale forward-return buckets are not part of the bar. A bucket with fewer
than 30 samples is marked `too_thin` and is not evidence.
