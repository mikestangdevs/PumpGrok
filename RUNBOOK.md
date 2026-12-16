# Paper session runbook

The unattended loop is `pumpgrok paper session`. It reads public PumpPortal, Rugcheck, and DexScreener data, applies the gates in `src/pumpgrok/config/paper_funnel.toml`, and writes `var/paper_funnel.sqlite`. It does not take a private key. Live mode exits 3.

Run it from the repository root so the relative ledger path lands in `var/`.

## One session

```bash
uv sync --frozen --group dev
uv run pumpgrok paper session --minutes 30
uv run pumpgrok paper report
```

`--minutes 0` (the default) runs until the process is stopped. A day filter is `uv run pumpgrok paper report --day YYYY-MM-DD`.

The report prints closed-position count, win rate, average win, average loss, expectancy (mean pnl per closed position after fees and slippage), max drawdown, daily realized pnl, open positions, gate rejection counts, and the HTTP status counts observed for each host.

## Kill switch

Either source stops new entries and flattens open paper positions on the next poll:

```bash
touch var/desk/KILLSWITCH
```

or start the process with `PUMPGROK_KILLSWITCH=1`. Remove the file and unset the variable to allow entries again. The daily-loss halt (50 USD or 5 percent of paper equity, whichever the config trips) stops new entries and leaves exits running. The total includes unrealized pnl. Once the halt trips, it stays tripped until the next UTC day even if pnl recovers. S0 writes that latch on `sleeve_books` under its own `config_version`. Each enabled sleeve uses the same latched limit on its own book and sets `sleeve_books.halted` for that day. A halted baseline day blocks new entries on every sleeve. Stops on positions that are already open keep running. The next UTC day clears the latch, and the halt is computed again from that day's pnl. To write today's flags without waiting for a poll, from the repo root:

```bash
.venv/bin/python -m pumpgrok.funnel.sleeve_halt --day YYYY-MM-DD
```

## systemd

`/etc/systemd/system/pumpgrok-paper.service`:

```
[Unit]
Description=PumpGrok paper funnel
After=network-online.target

[Service]
Type=simple
User=pumpgrok
WorkingDirectory=/opt/pumpgrok
Environment=PUMPGROK_PROFILE=paper
Environment=PATH=/opt/pumpgrok/.venv/bin:/usr/bin
ExecStart=/opt/pumpgrok/.venv/bin/pumpgrok paper session --config src/pumpgrok/config/paper_funnel.toml
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Install the checkout at `/opt/pumpgrok`, run `uv sync --frozen --group dev` there, then:

```bash
sudo systemctl enable --now pumpgrok-paper.service
sudo journalctl -u pumpgrok-paper.service -f
```

Read the report on the box:

```bash
cd /opt/pumpgrok && .venv/bin/pumpgrok paper report
```

Stop the service with `systemctl stop`. Flatten without stopping by `touch /opt/pumpgrok/var/desk/KILLSWITCH`.

## Docker

`docker-compose.yml` stays the pinned fixture-replay desk. It does not start this loop. Build an image from this checkout and run the session beside it:

```bash
docker build -t pumpgrok:local .
docker run -d --name pumpgrok-paper \
  --read-only --tmpfs /tmp:size=64m \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -e PUMPGROK_PROFILE=paper \
  -v pumpgrok-state:/app/var \
  -v "$PWD/src/pumpgrok/config/paper_funnel.toml:/app/paper_funnel.toml:ro" \
  pumpgrok:local paper session --config /app/paper_funnel.toml
docker logs -f pumpgrok-paper
docker exec pumpgrok-paper pumpgrok paper report --config /app/paper_funnel.toml
```

The blotter is on the named volume at `/app/var/paper_funnel.sqlite`. Restart the container after a threshold edit. The desk-signer service in compose stays on the `live` profile and is not part of this command.

## What the loop will not do

It will not subscribe to a PumpPortal trade stream, call a URL with a query string, or follow an HTTP redirect. A mint still on the bonding curve fails the LP gate even when a data source reports the curve liquidity as locked. Missing authority, holder, volume, or creator data is a rejection.

## External calls

There is no Telegram client. A future adapter calls `pumpgrok.funnel.signals.note_external_call(caller, mint)` after the session has installed the config source. Caller weights live in `src/pumpgrok/config/paper_funnel.toml` under `[signals]`. Kit0 is `0.1`, TrashBoat is `-0.1`, and Tradewiki Wiki, BAY BAY, and Kamello are `0`. Those numbers only order mints that already passed the gates. The ticket stays 25 USD.

Each call is a row in `signal_calls` (caller, mint, time, configured weight). The first paper price is the baseline. A later price fills the forward return. `pumpgrok paper report` prints the count and the mean forward return. The configured weight stays in place until that caller has 30 calls; the report then says `rescore_ready` and still does not edit the file.

The paper service does not fill `signal_calls`, `smart_wallet_hits`, or `judge_notes`. Those writers need a feed this process does not have, so the paths stay gated off:

- `signal_calls` is appended only from `note_external_call`. The only caller is the Telegram user-session helper. `PUMPGROK_TELEGRAM_API_ID`, `PUMPGROK_TELEGRAM_API_HASH`, and `PUMPGROK_TELEGRAM_SESSION` are not set, and `arm_telegram` does not poll chats even when they are. No key is added here.
- `smart_wallet_hits` is appended only from `note_smart_wallet`. Nothing in the paper loop calls it, and `[smart_wallets].addresses` is empty. There is no chain watcher.
- `judge_notes` is written when `judge.enabled` is true, or when the shadow sleeve gets a model score. `judge.enabled` is false. `judge.shadow` is false, so the session does not call the DeepSeek gateway or xAI. S3, the shadow sleeve, is disabled.

S2 (pullback) and S3 (shadow) are retired in `src/pumpgrok/config/paper_funnel.toml`. Both had zero closes. Their code stays in the tree and does not run while `enabled` is false. S4 and S5 stay off.

## Retire and config freeze

The same file is the service config (`ExecStart` and the docker `-v` mount above). After this edit it stays frozen for 14 days so the promotion clock can finish. The desk takes at most 3 rule or config changes per week. A book with 50 or more closes whose expectancy is below $0 after the top 3 winning trades are removed is a retire candidate. `pumpgrok paper report` prints that flag. It does not delete the book or enable live mode. See `PROMOTION.md`.
