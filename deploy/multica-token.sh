#!/bin/sh
# Stores the Multica access token for the aggregator on this machine and starts the aggregator with it.
# Usage, on the aggregator's machine: sh ~/pi-dashboard/multica-token.sh [--pi] [--keep]
#
# The token is typed at a hidden prompt, so it never reaches the shell history or the process list, and is kept in
# ~/.config/pi-dashboard/multica.env (mode 600) only; --keep uses the stored one (the installer's updates). The
# script waits until the aggregator serves the agents; with --pi (the dashboard runs on this machine too) it then
# points the dashboard at it.
set -eu
pi=0 keep=0
for arg in "$@"; do
  case $arg in --pi) pi=1 ;; --keep) keep=1 ;; *) echo "usage: multica-token.sh [--pi] [--keep]" >&2; exit 2 ;; esac
done
if [ "$keep" = 0 ] || [ ! -s ~/.config/pi-dashboard/multica.env ]; then
  trap 'stty echo 2>/dev/null || true' EXIT INT TERM  # Ctrl-C at the prompt must not leave the echo off
  printf "Multica token (mul_...): "
  stty -echo 2>/dev/null || true
  read -r token || true
  stty echo 2>/dev/null || true
  echo
  [ -n "$token" ] || { echo "no token given; nothing changed" >&2; exit 1; }
  install -d -m 700 ~/.config/pi-dashboard
  (umask 077; printf 'MULTICA_TOKEN=%s\n' "$token" > ~/.config/pi-dashboard/multica.env)
  unset token
fi
systemctl --user daemon-reload
systemctl --user enable pi-dashboard-aggregator >/dev/null
systemctl --user restart pi-dashboard-aggregator
port=$(sed -n 's/^AGG_LISTEN=.*:\([0-9]*\)$/\1/p' ~/pi-dashboard/aggregator.env)
echo "waiting for the agents..."
python3 - "${port:-8080}" <<'EOF' || { journalctl --user-unit pi-dashboard-aggregator -n 5 -o cat; exit 1; }
import json, sys, time, urllib.request
for _ in range(45):
    try:
        doc = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/dashboard.json", timeout=5))
        agents = next((p["agents"] for p in doc["pages"] if "agents" in p), [])
        if agents and any(a["status"] != "unknown" for a in agents):
            sys.exit(print(f"the aggregator serves {len(agents)} agents"))
    except OSError:
        pass
    time.sleep(2)
sys.exit("no agents after 90 s; the aggregator's log:")
EOF
if [ "$pi" = 1 ]; then
  sed -i "s|^DASH_URL=.*|DASH_URL=http://127.0.0.1:${port:-8080}/dashboard.json|" ~/pi-dashboard/dashboard.env
  systemctl --user restart pi-dashboard
  echo "the dashboard now shows live data"
fi
