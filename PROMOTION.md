# Promotion

Paper is the only mode this fork runs. Live trading stays off until the bar below is met in the paper blotter, and even then this tree does not enable a live adapter.

## Bar before live is considered

All of these have to be true on `var/paper_funnel.sqlite`, read with `pumpgrok paper report`:

- The paper session has run for at least 14 days.
- At least 100 positions have closed.
- Expectancy per closed position is positive after the configured fees and slippage.
- Realized max drawdown is under 15 percent of the configured paper equity (`paper_equity_usd` in `src/pumpgrok/config/paper_funnel.toml`, default 1000 USD, so the dollar cap is 150 USD).

The 15 percent figure matches the desk LiveGate floor in `src/pumpgrok/config/promotion_thresholds.toml`. The trade count here is 100, which is stricter than that file's 50. Positive expectancy is the funnel's own bar. None of these numbers promote the process by themselves. A human reads the report and decides.

## Live model, if that day comes

Michael's chosen model: the bot trades alone under a hard daily-loss cap and a kill switch. There is no human click on each fill.

That model is not built here. Constraints that stay in force:

- `pumpgrok run --mode live` and `pumpgrok paper --mode live session` exit 3. The paper session refuses live mode before it opens a socket.
- Any future signer is a separate process on a separate machine. The desk-signer service already in this tree stays behind the compose `live` profile and is not started by the paper funnel. This change adds no signing code.
- The wallet is capped at 200 USD, plus SOL for fees. The desk holds no seed and no private key.
- A daily-loss cap and a kill switch (`PUMPGROK_KILLSWITCH` or `var/desk/KILLSWITCH`) are mandatory. The kill switch flattens paper positions. A daily-loss halt stops new paper entries.

Until the bar above is met and a separate review says the signer may exist, the funnel is paper only.

## What the source notes contributed

The attached prompt files were not in the workspace. The concrete numbers below are the ones those notes state in the research digest. Return claims, invites, and referral links were ignored. The token-launcher archetype was not built.

itsbramo's seven roles map onto the existing seats. No eleventh seat was added.

| Swarm role | Desk seat | Rule in the funnel |
|---|---|---|
| SCOUT | bot-01-scout | public discovery feed |
| GUARD | bot-02-risk | mint and freeze revoked, LP lock, honeypot flag |
| BUNDLE | bot-03-whale facts, bot-02-risk veto | top-10, dev share, sniper and bundle caps |
| WHALE | bot-03-whale | smart-wallet list, off as a hard gate until addresses are set |
| HEAT | bot-08-signal | 5-minute volume, 3x hourly pace, buys above sells, runup cap |
| BRAIN | bot-00-chief | optional judge, off by default, does not size |
| EXIT GUARD | bot-06-exit and bot-05-rug | ladder, trail, hard stop, 15 second rug recheck |

SHILL, SNIPER, and JOURNAL remain desk seats the swarm notes do not name. SNIPER is the paper fill. JOURNAL is the blotter.

The upstream engine's useful stages that this funnel did not already have are creator memory (a logged creator and mint, with the later paper price) and an adversarial check that stays optional. The judge is that check. It does not call a model in this tree. Monitor, fact extraction, the risk limits, the exits, and the blotter were already the paper path.

Caller samples, smart-wallet hits, creator rows, and judge probabilities stay in the blotter so a later week can rescore them. They do not change this promotion bar. A judge probability never changes ticket size. Live mode stays refused.
