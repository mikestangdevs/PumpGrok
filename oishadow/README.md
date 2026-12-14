# oishadow

Paper-only shadow log for the public Telegram channel t.me/s/oi_detector.
It records hypothetical Hyperliquid perp shorts. It does not place orders,
hold a key, or sign. Market data is the public Hyperliquid `info` endpoint
(`meta`, `candleSnapshot`, `fundingHistory`) and the public t.me HTML page.

`config_version` is `2026-12-14.2`.

This book is separate from hlpaper and from PumpGrok. It does not import
either package, and it does not read or write their databases.

## Run

From the repository root, with Python 3.12:

    python -m oishadow status
    python -m oishadow report
    python -m oishadow run --mode paper

`run` polls every 5 minutes (`poll_seconds`), opens one hypothetical short
per qualifying alert per hold (4h and 24h), and settles them from 15-minute
candle opens. Restarting is safe. Trades are unique on `(msg_id, hold)`.
`--mode` other than `paper` exits 3 and does not open a socket.

The sqlite file defaults to `oishadow/var/oishadow.sqlite`. `var/` is gitignored.

Replay a historical alerts export through the same trade logic:

    python -m oishadow replay --csv uploads/oi_alerts_2026-12-14.csv

Replay writes `oishadow/var/oishadow-replay.sqlite` unless `--db` is set.
Pass `--db` to `report` and `status` to read that file.

## Buckets

Only symbols that map to a listed Hyperliquid perp. Names such as `1000PEPE`
map to `kPEPE`.

- `fade_green`: direction green and (`alert_count >= 3` or `stars == 10`).
  Hypothetical short.
- `cont_red`: direction red and `alert_count >= 3`. Hypothetical short.
  Red is continuation down, the same sign the forward-return study used
  for red.

Entry is the open of the next 15-minute candle after the alert, including
when the alert lands on a boundary. Exit is the open one hold later. Gross
bps are the short's price return. Funding is the sum of public hourly
funding rates over the hold. A positive rate is a credit to the short. The
round-trip taker fee comes from `taker_fee_rate` (default `0.00045` per
side). Max adverse excursion is the worst 15-minute high above the entry
during the hold. `first_per_coin_day` marks the earliest qualifying
alert per coin per UTC day.

## Sizing

The 4h hold and the 24h hold are independent sub-books. Every qualifying
alert opens one hypothetical short in each hold, so a fill in one hold does
not consume the other hold's cap, and an exit releases open notional only
in that hold.

Each sub-book starts at `book_equity_usd` (10000). Each has its own
open-notional cap, `open_notional_cap_usd` (6000). The report's
`book_equity_<hold>` line is that 10000 plus realized tiered PnL for the hold.

Tiers, from `config/default.yaml`:

- `fade_green` with `alert_count >= 3` and `stars == 10`:
  `tier_fade_green_both_usd` (2000).
- `fade_green` with only one of those: `tier_fade_green_single_usd` (1000).
- `cont_red`: `tier_cont_red_usd` (500).

A new entry that would put that hold's open notional above the cap is stored
with `skip_reason=cap`, `tier_notional` 0, and `tier_pnl` 0. Open notional
is the sum of accepted tiers whose exit is still in the future. An exit at
the same timestamp as a new entry releases first.

Every qualifying alert also keeps an uncapped flat log at `flat_notional_usd`
(1000), including cap skips. `flat_pnl` uses that notional. There is no
single default notional.

The report's `study_sign` columns flip the green short back to the study's
long-on-green sign so the raw price move can be compared with the
2026-12-14 forward-return note. Those published medians are also net of the
same-time cross-coin median. This book does not subtract that median.

## Tests

    python -m pytest oishadow/tests -q

## Deploy

The unit file is a template. Nothing in this repository starts it.
No third-party packages are required. Python 3.12 is enough.

Fresh checkout on the host at `~/crypto-bot/oishadow-run/src-repo`:

    cd ~/crypto-bot/oishadow-run/src-repo
    python3 -m venv .venv
    .venv/bin/python -m oishadow status

The paper book is sqlite at:

    ~/crypto-bot/oishadow-run/src-repo/oishadow/var/oishadow.sqlite

`var/` is gitignored. The 4h and 24h holds are separate sub-books inside that file.

Install the user unit. `WorkingDirectory` and `ExecStart` in
`oishadow/deploy/oishadow.service` already point at
`%h/crypto-bot/oishadow-run/src-repo` and its `.venv`.

    cd ~/crypto-bot/oishadow-run/src-repo
    cp oishadow/deploy/oishadow.service ~/.config/systemd/user/oishadow.service
    systemctl --user daemon-reload
    systemctl --user enable --now oishadow.service
    systemctl --user status oishadow.service
    ~/crypto-bot/oishadow-run/src-repo/.venv/bin/python -m oishadow status

Do not point this process at hlpaper's sqlite or at `var/paper_funnel.sqlite`.
