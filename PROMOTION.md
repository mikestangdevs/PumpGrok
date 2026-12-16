# Promotion

Paper is the only mode this fork runs. Live trading stays off until the bar below is met in the paper blotter, and even then this tree does not enable a live adapter.

## Bar before live is considered

All of these have to be true on `var/paper_funnel.sqlite`, read with `pumpgrok paper report`:

- The paper session has run for at least 14 days. The clock starts at the first ledger row whose `config_version` is listed in `count_versions` in `src/pumpgrok/config/paper_funnel.toml`. `2026-12-06-paper-measure` continues `2026-12-05-paper`, so that paper history keeps counting. A version that is not listed stays in the file and is not counted.
- At least 100 positions have closed.
- Expectancy per closed position is positive after the configured fees and slippage, and it stays positive after the best trade is removed. A positive number that exists only because of that trade is not a pass. The report flags that case.
- Realized max drawdown is under 15 percent of the configured paper equity (`paper_equity_usd` in `src/pumpgrok/config/paper_funnel.toml`, default 1000 USD, so the dollar cap is 150 USD).
- Expectancy per closed position, after fees and slippage, is greater than $0 once the book's top 3 winning trades are removed. A winning trade is a close with realized pnl above zero. Fewer than three winners removes every winner. `pumpgrok paper report` prints this as `expectancy without top 3 winning trades usd` and as `expectancy_without_top3_winners` on the go-live bar.

The 15 percent figure matches the desk LiveGate floor in `src/pumpgrok/config/promotion_thresholds.toml`. The trade count here is 100, which is stricter than that file's 50. Positive expectancy is the funnel's own bar. None of these numbers promote the process by themselves. A human reads the report and decides.

`python -m deskeval report` prints expectancy, a trial-deflated Sharpe, cost stress, drift, benchmarks, and journal reconciliation for review. Only the five bar conditions above gate promotion.

## Retire and config freeze

Docs only. The report prints the metric. It does not delete a book, edit the threshold file, or turn live mode on.

- A paper book with 50 or more closes whose expectancy per closed position, after fees and slippage, is below $0 once the top 3 winning trades are removed is a retire candidate. The report prints `retire candidate: yes` in that case. A human decides whether to retire it.
- After a config change, that config stays frozen for 14 days so the 14-day clock can complete. `config_version` `2026-12-16-halt-latch` is the current freeze. Do not edit `src/pumpgrok/config/paper_funnel.toml` again until that clock has had its 14 days.
- The desk takes at most 3 rule or config changes per week, across every book.

## Config versions

`config_version` in `src/pumpgrok/config/paper_funnel.toml` stamps every new ledger row. The current stamp is `2026-12-16-halt-latch`. The 14-day clock and the closed-trade stats count every version in `count_versions`, including `2026-12-10-fast-rug`. The measurement tag `2026-12-06-paper-measure` lists `2026-12-05-paper` beside itself, so the 14-day clock and the 100-close tally carry over. A version that is not listed does not count. The lab table still uses only the current `config_version`. The sleeves block's s0 line also uses only the current `config_version`, so a legacy close does not move that line's expectancy, drawdown, quant metrics, or the `beats_s0` check. The 14-day clock and the headline closed-trade stats still pool `count_versions`.

A logged gate or candidate rule is promoted into the config only when at least 30 evaluations were flagged and losers avoided exceed winners missed. A version may change at most 3 rules. The lab table prints `too_thin` below 30 and never edits the config.

## Live model, if that day comes

Michael's chosen model: the bot trades alone under a hard daily-loss cap and a kill switch. There is no human click on each fill.

That model is not built here. Constraints that stay in force:

- `pumpgrok run --mode live` and `pumpgrok paper --mode live session` exit 3. The paper session refuses live mode before it opens a socket.
- Any future signer is a separate process on a separate machine. The desk-signer service already in this tree stays behind the compose `live` profile and is not started by the paper funnel. This change adds no signing code.
- The wallet is capped at 200 USD, plus SOL for fees. The desk holds no seed and no private key.
- A daily-loss cap and a kill switch (`PUMPGROK_KILLSWITCH` or `var/desk/KILLSWITCH`) are mandatory. The kill switch flattens paper positions. A daily-loss halt stops new paper entries and stays on until the next UTC day.

Until the bar above is met and a separate review says the signer may exist, the funnel is paper only.

## What the source notes contributed

The swarm prompts, the judge note, the three-bot note, and the engine README were read as design input. Return claims, invites, and referral links were ignored. The token-launcher archetype was not built. Live mode stays refused.

itsbramo's seven roles map onto the existing seats. No eleventh seat was added.

| Swarm role | Desk seat | Rule in the funnel |
|---|---|---|
| SCOUT | bot-01-scout | PumpPortal migrate events, first look at min age, then about 20 and 40 minutes |
| GUARD | bot-02-risk | mint and freeze revoked, material pools locked, honeypot is 20 hourly buys and zero sells |
| BUNDLE | bot-03-whale facts, bot-02-risk veto | insider networks at most 20 percent, dev at most 5 percent, top 10 at most 30 percent |
| WHALE | bot-03-whale | listed wallets, off as a hard gate until addresses are set |
| HEAT | bot-08-signal | 5-minute volume at least 3x the hourly pace, sells over buys fails, last-hour runup over 300 percent fails |
| BRAIN | bot-00-chief | optional judge, off by default, does not size |
| EXIT GUARD | bot-06-exit and bot-05-rug | plus 50 percent sells 40 percent, plus 150 percent sells another 40 percent, last 20 percent trails 30 percent off its peak, 6 hours with no plus 20 percent is dead money |

SHILL, SNIPER, and JOURNAL remain desk seats the swarm notes do not name. SNIPER is the paper fill. JOURNAL is the blotter.

The ticket stays 25 USD in one fill. The 40/40/20 split is the exit ladder, not a set of entry tranches. Liquidity for a new entry is about 8000 USD two-sided plus a 70 SOL quote reserve. An open position also aborts on any creator sale, a creator still holding 25 percent, a top holder selling 5 percent of supply, 5-minute sells over 3x buys, liquidity down 30 percent, or an LP unlock. Missing entry fields fail closed.

The upstream engine's useful stages that this funnel did not already have are creator memory (a logged creator and mint, with the later paper price) and an adversarial check that stays optional. The judge is that check. It does not call a model in this tree. Monitor filters from that README (five buyers, curve under 40 percent, age over 2 minutes) are not the scout rules above.

Caller samples, smart-wallet hits, creator rows, and judge probabilities stay in the blotter so a later week can rescore them. They do not change this promotion bar. A judge probability never changes ticket size. Live mode stays refused.
