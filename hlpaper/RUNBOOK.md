# hlpaper runbook

Install path on the always-on box, user `hypermike`:

`~/crypto-bot/hlpaper-run/src-repo/hlpaper`

That directory is the project root (the folder that contains
`pyproject.toml`), under `~/crypto-bot` beside `~/crypto-bot/paper-run`.
Nothing in this repository starts the service. The steps below are what to
run on that box.

## Install

```
mkdir -p ~/crypto-bot
# copy or clone this project so the files land in ~/crypto-bot/hlpaper-run/src-repo/hlpaper
cd ~/crypto-bot/hlpaper-run/src-repo/hlpaper
python3 -m venv .venv
.venv/bin/pip install -e .
mkdir -p var
.venv/bin/python -m hlpaper doctor
```

`doctor` prints the config version, the taker rate, and `live_trading: off`.
It does not open a socket.

Paper state lives in `var/` (ledger, log, pid, kill file, leaderboard cache).
Do not commit that directory.

## systemd --user

```
mkdir -p ~/.config/systemd/user
cp ~/crypto-bot/hlpaper-run/src-repo/hlpaper/deploy/hlpaper.service ~/.config/systemd/user/hlpaper.service
systemctl --user daemon-reload
systemctl --user enable --now hlpaper.service
systemctl --user status hlpaper.service
```

The unit runs:

`python -m hlpaper --config config/default.yaml run --mode paper`

Working directory is `~/crypto-bot/hlpaper-run/src-repo/hlpaper`. The unit has no key material.
`Restart=always` matches the pumpgrok-paper unit. The same flags are accepted
before or after the subcommand, so `run --config config/default.yaml` does
not crash-loop.

Linger, if the process should stay up without a login session:

```
sudo loginctl enable-linger hypermike
```

## Stop, start, status

```
systemctl --user stop hlpaper.service
systemctl --user start hlpaper.service
systemctl --user status hlpaper.service
~/crypto-bot/hlpaper-run/src-repo/hlpaper/deploy/status.sh
```

`status.sh` prints process up or down, uptime, whether the kill file is
present, the last log timestamp, today's trade rows, realized and unrealized
paper PnL, open positions, and halt state. Unrealized PnL uses the last mark
stored in the ledger.

Logs:

```
tail -f ~/crypto-bot/hlpaper-run/src-repo/hlpaper/var/hlpaper.log
journalctl --user -u hlpaper.service -f
```

A healthy cycle logs one `filter` line per resolved coin (trend, quiet,
crowding, range, freeze, funding, open interest) and one `variant` line per
book (open, or skip plus the reason). `whale_feature` lines are a shadow
sample. They are not orders.

## Kill switch

```
touch ~/crypto-bot/hlpaper-run/src-repo/hlpaper/var/KILL
```

On the next cycle the process sets halt `kill`, walks the book to flatten
open paper positions, and does not open new ones. It stays running so
`status.sh` still answers. Removing the file clears the kill halt on the
next cycle, unless a daily-loss halt is also in force.

```
rm ~/crypto-bot/hlpaper-run/src-repo/hlpaper/var/KILL
```

`systemctl --user stop hlpaper.service` stops the process without flattening.
Use the kill file first when open paper positions should be closed in the
ledger.

## Report

```
cd ~/crypto-bot/hlpaper-run/src-repo/hlpaper
.venv/bin/python -m hlpaper report
```

The promotion section can pass on paper statistics. `live_trading` in that
report stays `off`. See `PROMOTION.md`.

## Config changes

Edit `config/default.yaml` and bump `config_version`. Restart the unit.
Open positions keep the version they were opened under. New rows use the
new version. The report's promotion math uses the version in the file you
just loaded.
