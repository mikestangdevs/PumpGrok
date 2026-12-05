#!/bin/sh
# Print process state, uptime, today's paper trades, PnL, positions, and halt.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
UNIT=hlpaper.service
PIDFILE="$ROOT/var/hlpaper.pid"
LOG="$ROOT/var/hlpaper.log"
KILL="$ROOT/var/KILL"

echo "hlpaper status"
if command -v systemctl >/dev/null 2>&1 && systemctl --user is-active --quiet "$UNIT" 2>/dev/null; then
  echo "process: up"
  echo "uptime_since: $(systemctl --user show -p ActiveEnterTimestamp --value "$UNIT")"
elif [ -f "$PIDFILE" ]; then
  pid=$(cat "$PIDFILE")
  if [ -d "/proc/$pid" ]; then
    echo "process: up"
    echo "pid: $pid"
    echo "uptime: $(ps -o etime= -p "$pid" | tr -d ' ')"
  else
    echo "process: down"
  fi
else
  echo "process: down"
fi

if [ -f "$KILL" ]; then
  echo "kill_file: present"
else
  echo "kill_file: absent"
fi

if [ -f "$LOG" ]; then
  echo "last_log: $(date -u -r "$LOG" +%Y-%m-%dT%H:%M:%SZ)"
else
  echo "last_log: none"
fi

PY="${HLPAPER_PYTHON:-}"
if [ -z "$PY" ] && [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
fi
if [ -z "$PY" ]; then
  PY="python3"
fi
cd "$ROOT"
"$PY" -m hlpaper \
  --config "$ROOT/config/default.yaml" \
  --ledger "$ROOT/var/hlpaper.sqlite" \
  --kill-file "$KILL" \
  status
