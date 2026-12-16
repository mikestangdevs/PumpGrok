# PumpGrok paper status

Paper mode only. `live_trading` is off. The funnel does not hold a wallet, a
private key, or a live order path. `pumpgrok run --mode live` still exits 3.

The shared blotter is `var/paper_funnel.sqlite`. S0 is the control sleeve and
is not retuned. New tracks are extra `config_version` values on that same
file, each with its own daily halt and $1,000 paper bankroll. Schema changes
are additive (`ALTER TABLE`, `CREATE TABLE IF NOT EXISTS`, and a wider open
index on `(mint, config_version)`). Existing rows stay.

## Sleeves

| Sleeve | config_version | State | What it does |
|---|---|---|---|
| S0 | `2026-12-16-halt-latch` | control | Unchanged entry gates and exit ladder. Counted history stays `2026-12-05-paper`, `2026-12-06-paper-measure`, `2026-12-10-fast-rug`, and this version. The day halt latches until the next UTC day. |
| S1 | `2026-12-12-s1-exits-v2` | on | Same gates as S0. 10-minute flat stop under +15% peak, breakeven after the first scale-out, one third at 2x, one third at 3x, 40% trail on the last third. Same latched day halt. |
| S2 | `2026-12-12-s2-pullback-entry` | retired | Disabled. Zero closes. Pullback code remains and does not run. |
| S3 | `2026-12-12-s3-ct-shadow` | retired | Disabled. Zero closes. It never wrote `judge_notes`. |
| S4 | `2026-12-12-s4-ct-gated` | off | Still off. S3 produced no judge sample. The Grok `x_search` is not sent. |
| S5 | `2026-12-12-s5-smart-wallet` | off | Tiebreak from the best positive `signal_calls` forward return. It does not change the S0 rank while it is off. |

The five reserved entry gates on S0 are unchanged: top-10 holders, Rugcheck
danger, the liquidity floor, the 70 SOL quote reserve, and 5-minute volume.

## Promotion bar

`pumpgrok paper report` prints PSR, DSR, 5% CVaR, Sortino, and a head-to-head
bar for every sleeve: at least 14 days, 100 closes, expectancy above zero
with and without the top 3, realized max drawdown under $150 on the $1,000
book, and a better expectancy than S0 in the same close window.

The headline go-live bar adds a fifth check: expectancy per close, after fees
and slippage, must be above $0 after the top 3 winning trades are removed.
The report prints that number and `retire candidate` when a book of 50 or
more closes is below $0 on the same figure. Config stays frozen for 14 days
after a change, and the desk takes at most 3 rule or config changes per week.
See `PROMOTION.md`.

Quant helpers live in `src/pumpgrok/quant/formulas.py` (MIT, adapted from
DipperPol/quant-formulas-trading). Black-Scholes and Almgren-Chriss are not
included. numpy and scipy are not required.

## Replay

```bash
uv run python scripts/replay_s1_exits.py --ledger var/paper_funnel.sqlite
```

Replays S0 `plan_exit` and the S1 ladder over `position_marks` only. A
position with no `position_marks` price is counted as
`skipped_no_position_marks` and is not filled from `forward_marks`. The
print shows `S0_actual`, `S0_replayed`, and `S1_replayed`, plus
`end_of_marks` when the mark path ended while S1 was still open. The
default scope is the current `config_version`. `--include-legacy` adds
`count_versions`. It does not rewrite the baseline rows.

## Signal tables that stay empty

`judge_notes`, `smart_wallet_hits`, and `signal_calls` have no writer the
paper service can run. They are gated off. This tree does not add a key or
call a paid API.

- `signal_calls` waits on `note_external_call`. That comes from a Telegram
  user session. The api id, api hash, and session string are not set, and the
  helper does not poll chats.
- `smart_wallet_hits` waits on `note_smart_wallet`. Nothing in the loop calls
  it, and the address list is empty.
- `judge_notes` waits on `judge.enabled` or a shadow model reply. Both are
  off. `judge.shadow` is false, so the session does not call a model host.

`judge.enabled` stays false.
