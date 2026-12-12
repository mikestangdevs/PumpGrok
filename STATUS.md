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
| S0 | `2026-12-10-fast-rug` | control | Unchanged entry gates and exit ladder. Counted history stays `2026-12-05-paper`, `2026-12-06-paper-measure`, and this version. |
| S1 | `2026-12-12-s1-exits-v2` | on | Same gates as S0. 10-minute flat stop under +15% peak, breakeven after the first scale-out, one third at 2x, one third at 3x, 40% trail on the last third. |
| S2 | `2026-12-12-s2-pullback-entry` | on | Same gates, then a 60-minute watch for a 25-40% dip off the post-migration high with liquidity flat or higher. Fills use the S1 ladder. Watches live in `pullback_watches`. |
| S3 | `2026-12-12-s3-ct-shadow` | on, log only | Telegram caller notes and a shadow judge. No effect on entries or size. Features land in `ct_features` and `judge_notes`. |
| S4 | `2026-12-12-s4-ct-gated` | off | S2 entry plus S1 exits, gated by caller breadth, judge `take`, and a budget check for Grok `x_search`. The search is not sent. |
| S5 | `2026-12-12-s5-smart-wallet` | off | Tiebreak from the best positive `signal_calls` forward return. It does not change the S0 rank while it is off. |

The five reserved entry gates on S0 are unchanged: top-10 holders, Rugcheck
danger, the liquidity floor, the 70 SOL quote reserve, and 5-minute volume.

## Promotion bar

`pumpgrok paper report` prints PSR, DSR, 5% CVaR, Sortino, and a head-to-head
bar for every sleeve: at least 14 days, 100 closes, expectancy above zero
with and without the top 3, realized max drawdown under $150 on the $1,000
book, and a better expectancy than S0 in the same close window.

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

## What Michael needs before Telegram or Grok x_search

Do not commit these. The process logs that they are missing and keeps running.

- `PUMPGROK_TELEGRAM_API_ID`
- `PUMPGROK_TELEGRAM_API_HASH`
- `PUMPGROK_TELEGRAM_SESSION` (Telethon string session, not a key file in git)
- `PUMPGROK_TELEGRAM_CHATS` optional `Name=chat` pairs for Kit0, TrashBoat,
  Tradewiki Wiki, BAY BAY, and Kamello
- `PUMPGROK_GROK__API_KEY` for the shadow judge's xAI fallback and for a
  future S4 `x_search`. The key is a header, never part of a URL.
- Judge text prefers `http://10.20.10.19:8000/v1` (`dgx02.hyperbase.us`),
  overridable with `judge.deepseek_base_url` in `paper_funnel.toml`.

`judge.enabled` stays false. Shadow mode only writes calibration rows.
